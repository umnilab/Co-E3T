"""Recover dated native bus timetables from cleaned GPS stop-event evidence.

Recovered clocks are service targets, not imposed vehicle positions. Every
source-supported clock is retained; inferred stop clocks are explicitly marked.
The native simulator owns road travel, boarding, lateness, energy and charging.
"""
from __future__ import annotations

from collections import Counter, defaultdict
import copy
import heapq
import math
import statistics

from .helpers.transit_observed import validate_schedule
from .helpers.transit_routes import road_components

RECOVERY_VERSION = "gps_stop_timetable_v1"
MAX_ENDPOINT_EXTRAPOLATION_SECONDS = 1800


def _source_run(line, run):
    """Validate clocks before using a source run as timing evidence."""
    candidate = {"stops": line["stops"], "schedule": [copy.deepcopy(run)]}
    validate_schedule(candidate)
    value = candidate["schedule"][0]
    ids = value.get("stop_ids", line["stops"])
    value["stop_ids"] = list(ids)
    value["arrival_seconds"] = list(value.get("arrival_seconds", value["departure_seconds"]))
    value["indices"] = [line["stops"].index(identifier) for identifier in ids]
    return value


def _timing_profile(line, runs, stops):
    """Pool per-pattern running and dwell times, retaining sample counts.

    An elapsed interval spanning skipped stops is distributed over the crossed
    legs by straight-line stop spacing. This estimates timing weights only;
    buses never drive those straight lines. Missing intermediate dwell is part
    of that elapsed interval and cannot be independently identified.
    """
    first = min(run["indices"][0] for run in runs)
    last = max(run["indices"][-1] for run in runs)
    count = len(line["stops"])
    distances = [max(1.0, math.dist((stops[a]["x"], stops[a]["y"]),
                                  (stops[b]["x"], stops[b]["y"])))
                 for a, b in zip(line["stops"], line["stops"][1:])]
    running, dwell = [[] for _ in range(count - 1)], [[] for _ in range(count)]
    for run in runs:
        for position, index in enumerate(run["indices"]):
            dwell[index].append(run["departure_seconds"][position] - run["arrival_seconds"][position])
        for position, (left, right) in enumerate(zip(run["indices"], run["indices"][1:])):
            elapsed = run["arrival_seconds"][position + 1] - run["departure_seconds"][position]
            distance = sum(distances[left:right])
            for index in range(left, right):
                running[index].append(elapsed * distances[index] / distance)
    if any(not running[index] for index in range(first, last)):
        raise ValueError("pattern_leg_without_timing_evidence")
    return {"first": first, "last": last,
            "running": [statistics.median(values) if values else None for values in running],
            "dwell": [statistics.median(values) if values else 0.0 for values in dwell],
            "running_samples": [len(values) for values in running],
            "dwell_samples": [len(values) for values in dwell]}


def recover_run(line, run, profile, duration_seconds, max_endpoint_seconds):
    """Preserve source anchors, interpolate internal gaps, bound extrapolation."""
    first, last = profile["first"], profile["last"]
    arrival, departure, evidence = {}, {}, {}
    source_kind = run.get("source_kind", "gps")
    source_evidence = run.get("stop_evidence", [])
    for position, index in enumerate(run["indices"]):
        arrival[index], departure[index] = run["arrival_seconds"][position], run["departure_seconds"][position]
        evidence[index] = {"basis": "cleaned_gps_stop_event" if source_kind == "gps" else "published_timetable",
                           "confidence": "source_supported"}
        if position < len(source_evidence):
            evidence[index]["source_event_method"] = source_evidence[position].get("method")
    for left, right in zip(run["indices"], run["indices"][1:]):
        if right == left + 1:
            continue
        elapsed = arrival[right] - departure[left]
        weight = sum(profile["running"][left:right]) + sum(profile["dwell"][left + 1:right])
        clock = departure[left]
        for index in range(left + 1, right):
            clock += elapsed * profile["running"][index - 1] / weight if weight else elapsed / (right - left)
            arrival[index] = clock
            clock += elapsed * profile["dwell"][index] / weight if weight else 0
            departure[index] = clock
            evidence[index] = {"basis": "within_run_interpolation", "confidence": "inferred"}
    observed_first, observed_last = run["indices"][0], run["indices"][-1]
    for index in range(observed_first - 1, first - 1, -1):
        departure[index] = arrival[index + 1] - profile["running"][index]
        arrival[index] = departure[index] - profile["dwell"][index]
        evidence[index] = {"basis": "pattern_median_extrapolation", "confidence": "inferred"}
    for index in range(observed_last + 1, last + 1):
        arrival[index] = departure[index - 1] + profile["running"][index - 1]
        departure[index] = arrival[index] + profile["dwell"][index]
        evidence[index] = {"basis": "pattern_median_extrapolation", "confidence": "inferred"}
    before = arrival[observed_first] - arrival[first]
    after = departure[last] - departure[observed_last]
    if max(before, after) > max_endpoint_seconds:
        raise ValueError("endpoint_extrapolation_exceeds_limit")
    if arrival[first] < 0 or departure[last] >= duration_seconds:
        raise ValueError("recovered_timetable_outside_window")
    ids = line["stops"][first:last + 1]
    result = {"trip_id": run["trip_id"], "source_run_id": run["trip_id"],
              "service_date": run.get("service_date"), "source_service_date": run.get("source_service_date", run.get("service_date")),
              "source_vehicle_id": run.get("source_vehicle_id"),
              "source_kind": "recovered_gps" if source_kind == "gps" else "published_timetable",
              "recovery_source_kind": source_kind, "stop_ids": ids,
              "arrival_seconds": [arrival[index] for index in range(first, last + 1)],
              "departure_seconds": [departure[index] for index in range(first, last + 1)],
              "stop_evidence": [{"stop_id": line["stops"][index], **evidence[index]} for index in range(first, last + 1)],
              "endpoint_extrapolation_seconds": {"before": before, "after": after}}
    validate_schedule({"stops": ids, "schedule": [result]})
    return result


def _minimum_fleet(runs):
    """Allocate modeled line slots for overlapping target service intervals.

    This does not reconstruct vehicle blocks or guarantee that real native buses
    can return to the origin before their next run. Such delays remain measured.
    """
    available, count = [], 0
    for run in sorted(runs, key=lambda row: (row["arrival_seconds"][0], row["trip_id"])):
        start = run["arrival_seconds"][0]
        if available and available[0] <= start:
            heapq.heapreplace(available, run["departure_seconds"][-1])
        else:
            heapq.heappush(available, run["departure_seconds"][-1])
        count = max(count, len(available))
    return max(1, count)


def _reachable(source, target, roads, components, cache):
    if source == target or components.get(source) == components.get(target):
        return True
    key = (source, target)
    if key not in cache:
        seen, pending = {source}, [source]
        while pending and target not in seen:
            for following in roads[pending.pop()].get("next", []):
                if following in roads and following not in seen:
                    seen.add(following)
                    pending.append(following)
        cache[key] = target in seen
    return cache[key]


def recover_schedule_bundle(observed_bundle, road_index, *, max_endpoint_seconds=MAX_ENDPOINT_EXTRAPOLATION_SECONDS):
    """Convert a mapped replay source to native timetables without trajectories."""
    if isinstance(max_endpoint_seconds, bool) or not isinstance(max_endpoint_seconds, (int, float)) or not math.isfinite(max_endpoint_seconds) or not 0 <= max_endpoint_seconds <= 3600:
        raise ValueError("Endpoint extrapolation limit must be finite and between 0 and 3600 seconds")
    if observed_bundle.get("bus_supply", {}).get("mode") != "observed_replay":
        raise ValueError("Schedule recovery requires a mapped observed replay bundle")
    bundle = {key: copy.deepcopy(value) for key, value in observed_bundle.items() if key != "bus_supply"}
    metadata = bundle["metadata"]
    duration = metadata["duration_seconds"]
    stops = {stop["id"]: stop for stop in bundle["scenario"]["stops"]}
    source_runs = {run["source_run_id"]: run for run in observed_bundle["bus_supply"]["runs"]}
    components, reachability = road_components(road_index), {}
    exclusions, evidence_counts, native_lines, line_reports = Counter(), Counter(), [], []
    source_count = sum(len(line.get("schedule", [])) for line in bundle["scenario"]["lines"])
    for source_line in bundle["scenario"]["lines"]:
        runs = []
        for raw in source_line.get("schedule", []):
            try:
                run = _source_run(source_line, raw)
                original = source_runs.get(run["trip_id"], {})
                run.update({key: copy.deepcopy(original[key]) for key in ("source_vehicle_id", "source_service_date", "stop_evidence") if key in original})
                runs.append(run)
            except (ValueError, KeyError, TypeError):
                exclusions["invalid_or_nonmonotonic_stop_evidence"] += 1
        if not runs:
            continue
        try:
            profile = _timing_profile(source_line, runs, stops)
        except ValueError:
            exclusions["pattern_leg_without_timing_evidence"] += len(runs)
            continue
        ids = source_line["stops"][profile["first"]:profile["last"] + 1]
        roads = [stops[identifier]["road_id"] for identifier in ids]
        # Native buses return from their terminal to their holding origin. Both
        # service legs and the return must exist in the directed road graph.
        if any(not _reachable(a, b, road_index, components, reachability) for a, b in zip(roads, roads[1:] + roads[:1])):
            exclusions["no_directed_native_service_or_return_path"] += len(runs)
            continue
        recovered = []
        for run in runs:
            try:
                item = recover_run(source_line, run, profile, duration, max_endpoint_seconds)
            except ValueError as error:
                exclusions[str(error)] += 1
                continue
            recovered.append(item)
            evidence_counts.update(row["basis"] for row in item["stop_evidence"])
        if not recovered:
            continue
        fleet = _minimum_fleet(recovered)
        if fleet > 100:
            raise ValueError("Recovered line requires more than 100 concurrent modeled buses")
        line = {key: copy.deepcopy(value) for key, value in source_line.items() if key not in {"schedule", "geometry", "geometry_basis", "route_links"}}
        line.update(stops=ids, schedule=recovered, runs=len(recovered), buses=fleet,
                    supply_mode="recovered_schedule", geometry_basis="native_road_routing_between_recovered_stops")
        native_lines.append(line)
        line_reports.append({"line_id": line["id"], "route_id": line.get("route_id"), "source_runs": len(source_line["schedule"]),
                             "recovered_runs": len(recovered), "modeled_buses": fleet, "stop_count": len(ids),
                             "unobserved_pattern_end_stops_omitted": profile["first"] + len(source_line["stops"]) - 1 - profile["last"],
                             "running_time_samples_per_leg": profile["running_samples"][profile["first"]:profile["last"]]})
    if not native_lines:
        from .baseline import BaselineUnavailable
        raise BaselineUnavailable("No recovered GPS timetable has sufficient timing evidence and a connected native service/return path")
    native_lines.sort(key=lambda line: line["id"])
    representatives = {}
    for line in native_lines:
        prior = representatives.get(line.get("route_id"))
        if prior is None or (len(line["stops"]), line["id"]) > (len(prior["stops"]), prior["id"]):
            representatives[line.get("route_id")] = line
    for line in native_lines:
        line["display_representative"] = line is representatives[line.get("route_id")]
    used = {identifier for line in native_lines for identifier in line["stops"]}
    bundle["scenario"] = {"stops": [stop for stop in bundle["scenario"]["stops"] if stop.get("kind") != "fixed_transit" or stop["id"] in used], "lines": native_lines}
    total_runs = sum(len(line["schedule"]) for line in native_lines)
    recovery = {"version": RECOVERY_VERSION, "status": "recovered_unvalidated", "source_runs": source_count,
                "recovered_runs": total_runs, "excluded_runs": source_count - total_runs,
                "exclusions": dict(exclusions), "stop_time_evidence_counts": dict(evidence_counts),
                "max_endpoint_extrapolation_seconds": max_endpoint_seconds,
                "modeled_bus_count": sum(line["buses"] for line in native_lines),
                "line_count": len(native_lines), "lines": line_reports,
                "method": f"Preserve cleaned source stop arrivals/departures. Use median per-pattern running/dwell weights to interpolate skipped stops within each run's observed brackets. Extrapolate to the pattern's evidence-covered ends by at most {max_endpoint_seconds / 60:g} minutes per end; omit unsupported pattern endpoints and runs outside the requested window.",
                "timing_weight_method": "Allocate observed elapsed intervals across crossed legs by straight-line stop spacing; this distributes timing evidence and never controls native vehicle geometry.",
                "fleet_policy": "Independent modeled line fleets sized by peak overlapping recovered target intervals. GPS vehicle IDs remain provenance, not native identities; cross-line blocks, terminal return time and charging reserve are not reconstructed.",
                "native_behavior": "Native network routing, traffic, passenger boarding and charging determine actual motion. Recovered departure times are earliest-departure targets, not guaranteed arrival times.",
                "source_limitations": list(metadata.get("limitations", [])),
                "calibration_status": "Travel times, dwell, fleet feasibility and demand-response outcomes require independent native validation."}
    supply = metadata.setdefault("bus_supply", {})
    supply.update(mode="recovered_schedule", recovery=recovery,
                  description="GPS-recovered stop timetables operated by native buses; observed trajectories are not imposed.")
    metadata["title"] = "Birmingham recovered bus timetables with annual microtransit demand"
    metadata["fixed_transit"].update(line_count=len(native_lines), route_count=len(representatives),
        stop_count=len(used), scheduled_runs=total_runs, bus_count=recovery["modeled_bus_count"],
        source_stop_count=len({stops[identifier].get("source_stop_id", identifier) for identifier in used}),
        selection_method="Evidence-covered GPS patterns with inferred per-stop native timetables")
    metadata["fixed_transit"]["route_coverage"] = [{"route_id": identifier, "name": representative["name"],
        "stop_count": len(representative["stops"]), "pattern_count": sum(line.get("route_id") == identifier for line in native_lines),
        "scheduled_runs": sum(len(line["schedule"]) for line in native_lines if line.get("route_id") == identifier),
        "status": "recovered_unvalidated"} for identifier, representative in representatives.items()]
    daily_runs = Counter(run.get("service_date") for line in native_lines for run in line["schedule"])
    for day in metadata["fixed_transit"].get("daily_service", []):
        day["recovered_scheduled_runs"] = daily_runs[day["date"]]
    metadata["route_ids"] = sorted(key for key in representatives if key is not None)
    metadata["limitations"] = ["GPS source evidence: " + note for note in metadata.get("limitations", [])
        if not any(text in note for text in ("Bus motion is exogenous", "The replay is exogenous",
                                            "carry replay passengers", "Fallback vehicle identities"))]
    metadata["limitations"].extend([recovery["native_behavior"], recovery["fleet_policy"],
        "Recovered stop clocks include explicitly flagged interpolation and bounded extrapolation. They are modeled targets, not additional GPS observations.",
        "The observed replay calibration does not validate recovered native bus travel, dwell or energy behavior."])
    return bundle
