"""Map dated AVL observations into an explicit fixed-supply simulation plan.

GPS evidence remains distinct from a labeled published-timetable fallback.
Microtransit demand is sampled from the separate annual empirical model.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from bisect import bisect_right
from datetime import datetime, time, timedelta
import copy
import gzip
import hashlib
import json
import math
from pathlib import Path
from zoneinfo import ZoneInfo
import zipfile


def observed_path(root):
    return Path(root) / "bus_gps" / "observed_service.json.gz"


def read_observed_service(path, network_file=None):
    path = Path(path)
    raw = gzip.decompress(path.read_bytes()) if path.suffix == ".gz" else path.read_bytes()
    data = json.loads(raw)
    if data.get("schema_version") != 1 or data.get("kind") != "observed_bus_service":
        raise ValueError("Expected a prepared observed_bus_service bundle")
    if network_file is not None and data.get("network", {}).get("sha256"):
        checksum = hashlib.sha256(Path(network_file).read_bytes()).hexdigest()
        if checksum != data["network"]["sha256"]:
            raise ValueError("Observed bus mapping belongs to a different road network; rebuild with prepare_bus_gps")
    return data


def stop_aliases(pattern, stops):
    """Give repeated physical stops distinct route occurrences, as in GTFS mode."""
    occurrences, identifiers, mapped = Counter(), [], []
    for source_id in pattern["stops"]:
        occurrences[source_id] += 1
        number = occurrences[source_id]
        identifier = source_id + (f"-visit-{number}" if number > 1 else "")
        identifiers.append(identifier)
        source = stops.get(source_id)
        if source and source.get("network_mapping") == "mapped":
            mapped.append({"id": identifier, "name": source["name"], "kind": "fixed_transit",
                "source_stop_id": source.get("source_stop_id", source_id),
                "road_id": source["road_id"], "x": source["x"], "y": source["y"],
                "snap_distance_m": source["road_snap_distance_m"],
                "longitude": source.get("longitude"), "latitude": source.get("latitude")})
    return identifiers, mapped


def clip_trace(points, start, end, max_gap=90):
    """Retain a bounded interpolation sample at either study-window boundary.

    An inferred stop event just inside the window may lie between GPS samples
    on opposite sides of that boundary. Clipping must retain that evidence,
    without extrapolating a position before or after the original trace.
    """
    times = [row[0] for row in points]
    result = [list(row) for row in points if start <= row[0] <= end]
    for boundary in (start, end):
        i = bisect_right(times, boundary) - 1
        if i < 0 or i + 1 >= len(points) or times[i] == boundary:
            continue
        left, right = points[i], points[i + 1]
        if right[0] - left[0] > max_gap:
            continue
        f = (boundary - left[0]) / (right[0] - left[0])
        result.append([boundary, *[left[j] + f * (right[j] - left[j]) for j in (1, 2)]])
    return sorted(result)


def _clip_run(run, start_epoch, end_epoch, aliases, max_gap=90):
    events = [event for event in run["stop_events"]
              if start_epoch <= event["arrival_epoch"] < end_epoch and event["departure_epoch"] < end_epoch]
    if len(events) < 2:
        return None
    ids = [aliases[event["pattern_index"]] for event in events]
    arrivals = [event["arrival_epoch"] - start_epoch for event in events]
    departures = [event["departure_epoch"] - start_epoch for event in events]
    if any(b < a for a, b in zip(departures, arrivals[1:])):
        raise ValueError(f"Observed stop dwell intervals overlap in {run['id']}")
    # Keep the surrounding observations. Native replay bounds position validity
    # by the actual GPS samples and maxInterpolationGapTicks, without extrapolation.
    trajectory = [[row[0] - start_epoch, row[1], row[2]]
                  for row in clip_trace(run["trace"], start_epoch, end_epoch, max_gap)]
    if not trajectory:
        return None
    return {"source_run_id": run["id"], "source_vehicle_id": str(run["source_vehicle_id"]),
            "source_kind": "gps", "line_id": run["pattern_id"], "service_date": run["service_date"],
            "source_service_date": run.get("source_service_date", run["service_date"]),
            "stop_ids": ids, "arrival_seconds": arrivals, "departure_seconds": departures,
            "stop_distance_m": [event["cumulative_distance_m"] for event in events],
            "arrival_distance_m": [event.get("arrival_cumulative_distance_m", event["cumulative_distance_m"]) for event in events],
            "departure_distance_m": [event.get("departure_cumulative_distance_m", event["cumulative_distance_m"]) for event in events],
            "trajectory": trajectory, "pattern_match_method": run.get("pattern_match_method"),
            "stop_evidence": [{key: value for key, value in event.items()
                               if key not in {"stop_id", "pattern_index"}} for event in events]}


def _fallback_runs(data, archive_path, day, start_epoch, end_epoch, aliases_by_pattern, mapped_ids,
                   projector, intervals):
    """Published trips in wholly unobserved periods; never label them GPS."""
    from .baseline import read_schedule, _table
    schedule = read_schedule(archive_path, day, 0, 86400)
    membership = {trip["trip_id"]: trip for trip in data["gtfs_trip_membership"]}
    midnight = datetime.combine(datetime.fromisoformat(day).date(), time(), ZoneInfo(data["timezone"])).timestamp()
    with zipfile.ZipFile(archive_path) as archive:
        times = defaultdict(list)
        for row in _table(archive, "stop_times.txt"):
            times[row["trip_id"]].append(row)
        shapes = defaultdict(list)
        for row in _table(archive, "shapes.txt", False):
            x, y = projector.transform(float(row["shape_pt_lon"]), float(row["shape_pt_lat"]))
            shapes[row["shape_id"]].append((int(row["shape_pt_sequence"]), [x, y]))
    shapes = {key: [xy for _, xy in sorted(rows)] for key, rows in shapes.items()}
    from .baseline import time_seconds
    for runs in schedule["patterns"].values():
        for source in runs:
            trip = membership.get(source["trip_id"])
            if not trip or trip["pattern_id"] not in aliases_by_pattern:
                continue
            rows = sorted(times[source["trip_id"]], key=lambda row: int(row["stop_sequence"]))
            arr = [midnight + time_seconds(row.get("arrival_time") or row["departure_time"]) for row in rows]
            dep = [midnight + time_seconds(row.get("departure_time") or row["arrival_time"]) for row in rows]
            # Do not overwrite an observed portion of a day or mix timestamps
            # from different sources inside one modeled run.
            if not any(lo <= arr[0] and dep[-1] <= hi for lo, hi in intervals):
                continue
            indices = [i for i in range(len(rows)) if start_epoch <= arr[i] < end_epoch and dep[i] < end_epoch]
            ids = aliases_by_pattern[trip["pattern_id"]]
            if len(indices) < 2 or any(ids[i] not in mapped_ids for i in indices):
                continue
            geometry = shapes.get(trip.get("shape_id"), [])
            # A shape is the published route. Locate stops monotonically on it
            # and distribute intermediate shape points between published times.
            points = _scheduled_trajectory(rows, arr, dep, geometry, data["stops"], projector)
            points = [[t - start_epoch, x, y] for t, x, y in points if start_epoch <= t < end_epoch]
            if len(points) < 2:
                continue
            relative_arr, relative_dep = [arr[i] - start_epoch for i in indices], [dep[i] - start_epoch for i in indices]
            yield {"source_run_id": f"timetable-{day}-{source['trip_id']}",
                "source_vehicle_id": "scheduled-block-" + (source.get("block_id") or source["trip_id"]),
                "source_kind": "timetable", "line_id": trip["pattern_id"], "service_date": day,
                "stop_ids": [ids[i] for i in indices], "arrival_seconds": relative_arr,
                "departure_seconds": relative_dep, "trajectory": points,
                "arrival_distance_m": trace_distances(points, relative_arr),
                "departure_distance_m": trace_distances(points, relative_dep),
                "pattern_match_method": "published_GTFS_fallback_not_observed_GPS"}


def _scheduled_trajectory(rows, arrivals, departures, shape, source_stops, projector):
    """Interpolate published shape points using stop clocks, not a bus energy model."""
    stops = {stop["source_stop_id"]: stop for stop in source_stops}
    positions = [[stops[row["stop_id"]]["gps_x"], stops[row["stop_id"]]["gps_y"]] for row in rows]
    if not shape:
        shape = positions
    indices, beginning = [], 0
    for position in positions:
        index = min(range(beginning, len(shape)), key=lambda i: math.dist(position, shape[i]))
        indices.append(index)
        beginning = index
    result = []
    def append(t, xy):
        row = [float(t), float(xy[0]), float(xy[1])]
        if result and t == result[-1][0]:
            result[-1] = row
        elif not result or t > result[-1][0]:
            result.append(row)
    for i, position in enumerate(positions):
        append(arrivals[i], position)
        for part in range(1, math.ceil((departures[i] - arrivals[i]) / 60)):
            append(arrivals[i] + part * 60, position)
        append(departures[i], position)
        if i + 1 == len(positions):
            continue
        path = [position] + shape[indices[i]:indices[i + 1] + 1] + [positions[i + 1]]
        lengths = [0.0]
        for left, right in zip(path, path[1:]):
            lengths.append(lengths[-1] + math.dist(left, right))
        duration = arrivals[i + 1] - departures[i]
        # A scheduled fallback is an explicit interpolation assumption. Densify
        # it so the ordinary bounded-gap replay code can handle long layovers.
        for j in range(1, len(path)):
            prior = departures[i] + duration * (lengths[j - 1] / lengths[-1] if lengths[-1] else 0)
            current = departures[i] + duration * (lengths[j] / lengths[-1] if lengths[-1] else 1)
            pieces = max(1, math.ceil((current - prior) / 60))
            for k in range(1, pieces + 1):
                f = k / pieces
                append(prior + f * (current - prior), [path[j - 1][a] + f * (path[j][a] - path[j - 1][a]) for a in (0, 1)])
    return result


def trace_distances(points, timestamps):
    """Distance along the exact piecewise-linear replay, at requested clocks."""
    times, lengths = [row[0] for row in points], [0.0]
    for left, right in zip(points, points[1:]):
        lengths.append(lengths[-1] + math.dist(left[1:3], right[1:3]))
    result = []
    for timestamp in timestamps:
        i = bisect_right(times, timestamp) - 1
        if i < 0 or timestamp > times[-1]:
            raise ValueError("Stop clock lies outside replay position evidence")
        if i == len(times) - 1:
            result.append(lengths[-1])
        else:
            f = (timestamp - times[i]) / (times[i + 1] - times[i])
            result.append(lengths[i] + f * (lengths[i + 1] - lengths[i]))
    return result


def assign_timetable_resources(runs):
    """Split overlapping published blocks into explicit modeled resource slots.

    GTFS block identifiers are not evidence of observed vehicle identity. A
    deterministic interval partition prevents one fallback bus serving two
    routes simultaneously without changing any published stop clock.
    """
    by_block = defaultdict(list)
    for run in runs:
        if run["source_kind"] == "timetable":
            by_block[run["source_vehicle_id"]].append(run)
    split_blocks = 0
    for block, members in by_block.items():
        ends = []
        for run in sorted(members, key=lambda r: (r["arrival_seconds"][0], r["source_run_id"])):
            start = run["arrival_seconds"][0]
            slot = next((i for i, end in enumerate(ends) if end + 0.2 < start), len(ends))
            if slot == len(ends):
                ends.append(0)
            ends[slot] = run["departure_seconds"][-1]
            run["source_vehicle_id"] = f"{block}-slot-{slot + 1}"
            run["published_block_id"] = block.removeprefix("scheduled-block-")
        split_blocks += len(ends) > 1
    return {"overlapping_blocks_split": split_blocks,
            "policy": "Modeled nonoverlapping block slots; these are not observed bus identities"}


def build_observed_bundle(network_file, road_index, root, *, service_date=None, start_time="00:00:00",
                          duration_seconds=604800, route_id="all", annual_model_path=None,
                          mean_requests_per_day=None, daily_cv=None, demand_seed=42,
                          max_snap_m=500, gap_policy="timetable", gps_path=None):
    from .baseline import (_annual_path, _projector, _RoadSnapper, _main_component,
                           time_seconds, BaselineUnavailable)
    from .annual_demand import load_annual_model, generate_annual_demand
    if gap_policy not in {"timetable", "unavailable"}:
        raise ValueError("GPS gap policy must be timetable or unavailable")
    path = Path(gps_path) if gps_path is not None else observed_path(root)
    data = read_observed_service(path, network_file)
    service_date = service_date or data["recommended_service_date"]
    zone = ZoneInfo(data["timezone"])
    start = datetime.combine(datetime.fromisoformat(service_date).date(), time(), zone) + timedelta(seconds=time_seconds(start_time))
    start_epoch, end_epoch = start.timestamp(), start.timestamp() + duration_seconds
    if start_epoch < data["first_epoch"] - 86400 or end_epoch > data["last_epoch"] + 86400:
        raise BaselineUnavailable("Requested dates lie outside the collected GPS period; choose a covered window or --bus-supply gtfs")
    source_stops = {stop["id"]: stop for stop in data["stops"]}
    patterns = {pattern["id"]: pattern for pattern in data["patterns"]
                if route_id in ("all", "*", None) or str(pattern["route_id"]) == str(route_id)}
    aliases_by_pattern, fixed_stops = {}, {}
    for key, pattern in patterns.items():
        aliases, mapped = stop_aliases(pattern, source_stops)
        aliases_by_pattern[key] = aliases
        fixed_stops.update({stop["id"]: stop for stop in mapped})
    runs, discarded = [], Counter()
    for run in data["runs"]:
        if run["pattern_id"] not in patterns or run["last_epoch"] < start_epoch or run["first_epoch"] >= end_epoch:
            continue
        prepared = _clip_run(run, start_epoch, end_epoch, aliases_by_pattern[run["pattern_id"]],
                             data["settings"]["max_interpolation_gap_seconds"])
        if prepared is None:
            discarded["fewer_than_two_supported_stops_in_window"] += 1
            continue
        if any(stop not in fixed_stops for stop in prepared["stop_ids"]):
            raise ValueError("GPS stop event refers to an unmapped native stop")
        runs.append(prepared)
    projector = _projector(network_file)
    archive_path = path.parent / data["gtfs_file"]
    coverage = []
    by_date = {day["date"]: day for day in data["summary"]["daily"]}
    day = start.date()
    while datetime.combine(day, time(), zone).timestamp() < end_epoch:
        midnight = datetime.combine(day, time(), zone).timestamp()
        following = datetime.combine(day + timedelta(days=1), time(), zone).timestamp()
        evidence = copy.deepcopy(by_date.get(day.isoformat(), {"date": day.isoformat(), "coverage_status": "unavailable"}))
        intervals = []
        if not evidence.get("retained_gps_points"):
            intervals = [(midnight, following)]
        elif evidence["coverage_status"] == "partial_collection_endpoint":
            if day.isoformat() == data["summary"]["daily"][0]["date"]:
                intervals.append((midnight, evidence["first_gps_epoch"]))
            if day.isoformat() == data["summary"]["daily"][-1]["date"]:
                intervals.append((evidence["last_gps_epoch"], following))
        intervals = [(max(lo, start_epoch), min(hi, end_epoch)) for lo, hi in intervals if lo < end_epoch and hi > start_epoch]
        if intervals and gap_policy == "timetable":
            additions = list(_fallback_runs(data, archive_path, day.isoformat(), start_epoch, end_epoch,
                aliases_by_pattern, fixed_stops, projector, intervals))
            runs.extend(additions)
            evidence["timetable_fallback_runs"] = len(additions)
        else:
            evidence["timetable_fallback_runs"] = 0
        evidence["missing_gps_seconds_in_window"] = sum(hi - lo for lo, hi in intervals)
        coverage.append(evidence)
        day += timedelta(days=1)
    if not runs:
        raise BaselineUnavailable("No supported observed bus runs or permitted timetable fallback exist in this window")
    fallback_resources = assign_timetable_resources(runs)
    # Retain all supported service patterns; mark one longest pattern per route
    # for the uncluttered map. Hidden variants still carry passengers.
    by_line = defaultdict(list)
    for run in runs:
        by_line[run["line_id"]].append(run)
    lines = []
    for identifier, line_runs in sorted(by_line.items()):
        source = patterns[identifier]
        stops = [sid for sid in aliases_by_pattern[identifier] if sid in fixed_stops]
        line_runs.sort(key=lambda r: (r["departure_seconds"][0], r["source_run_id"]))
        lines.append({"id": identifier, "route_id": source["route_id"], "name": source["name"],
            "route_short_name": source["route_short_name"], "direction_id": source["direction_id"],
            "stops": stops, "buses": len({r["source_vehicle_id"] for r in line_runs}),
            "runs": len(line_runs), "headway_seconds": 600, "geometry": source.get("geometry", []),
            "geometry_basis": source.get("geometry_basis"), "supply_mode": "observed_replay",
            "schedule": [{"trip_id": run["source_run_id"], "service_date": run["service_date"],
                **{key: copy.deepcopy(run[key]) for key in ("stop_ids", "arrival_seconds", "departure_seconds", "source_kind")},
                **{key: run[key] for key in ("stop_distance_m", "arrival_distance_m", "departure_distance_m") if key in run}} for run in line_runs]})
    representative = {}
    for line in lines:
        prior = representative.get(line["route_id"])
        if prior is None or (len(line["stops"]), line["id"]) > (len(prior["stops"]), prior["id"]):
            representative[line["route_id"]] = line
    for line in lines:
        line["display_representative"] = line is representative[line["route_id"]]
    used = {sid for line in lines for sid in line["stops"]}
    stops = [fixed_stops[sid] for sid in sorted(used)]
    snapper = _RoadSnapper(_main_component(road_index), max_snap_m)
    def map_demand(lon, lat):
        x, y = projector.transform(float(lon), float(lat), errcheck=True)
        point = snapper.snap(x, y)
        if point["distance_m"] > max_snap_m:
            raise ValueError("Outside the mapped network")
        return {"id": "pending", "name": "pending", "kind": "paratransit", "road_id": point["road_id"],
                "x": point["x"], "y": point["y"], "snap_distance_m": point["distance_m"]}
    annual_path = Path(annual_model_path) if annual_model_path else _annual_path(root)
    annual = load_annual_model(annual_path, map_demand)
    generated = generate_annual_demand(annual["model"], service_date=service_date, start_time=start_time,
        duration_seconds=duration_seconds, mean_requests_per_day=mean_requests_per_day, daily_cv=daily_cv, seed=demand_seed)
    fixed_count = len(stops)
    stops.extend(annual["stops"])
    supply = {"mode": "observed_replay", "timezone": data["timezone"], "gap_policy": gap_policy,
        "start_epoch": start_epoch, "max_interpolation_gap_seconds": data["settings"]["max_interpolation_gap_seconds"],
        "runs": sorted(runs, key=lambda run: (run["source_vehicle_id"], run["arrival_seconds"][0], run["source_run_id"]))}
    counts = Counter(run["source_kind"] for run in runs)
    summary = {"mode": "observed_replay", "gap_policy": gap_policy, "timezone": data["timezone"],
        "bundle_sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        "timetable_resource_assignment": fallback_resources,
        "raw_observation_summary": data["summary"], "daily": coverage,
        "gps_runs": counts["gps"], "timetable_fallback_runs": counts["timetable"],
        "gps_vehicle_count": len({r["source_vehicle_id"] for r in runs if r["source_kind"] == "gps"}),
        "timetable_vehicle_count": len({r["source_vehicle_id"] for r in runs if r["source_kind"] == "timetable"}),
        "discarded_window_segments": dict(discarded), "source_file": str(path)}
    if data.get("weekday_mapping"):
        summary["weekday_mapping"] = copy.deepcopy(data["weekday_mapping"])
    route_coverage = [{"route_id": key, "name": line["name"], "stop_count": len(line["stops"]),
        "pattern_count": sum(row["route_id"] == key for row in lines),
        "scheduled_runs": sum(row["runs"] for row in lines if row["route_id"] == key), "status": "included"}
        for key, line in sorted(representative.items())]
    metadata = {"status": "ready", "title": "Birmingham observed bus supply with annual microtransit demand",
        "service_date": service_date, "start_time": start_time, "duration_seconds": duration_seconds,
        "end_date": datetime.fromtimestamp(end_epoch, zone).date().isoformat(),
        "end_time": datetime.fromtimestamp(end_epoch, zone).strftime("%H:%M:%S"),
        "route_id": str(route_id), "route_ids": sorted(representative), "feed_version": "2024-2025 MAX GTFS matched to February 2025 GPS",
        "sources": [{"name": "Observed MAX bus GPS mapping", "path": str(path), "kind": "observed_bus"},
            {"name": "Matching MAX published GTFS", "path": str(archive_path), "kind": "fixed_transit"},
            {"name": "Annual Ecolane empirical demand", "path": str(annual_path), "kind": "demand_model"}],
        "bus_supply": summary, "fixed_transit": {"route_count": len(representative), "line_count": len(lines),
            "stop_count": fixed_count, "source_stop_count": len({s["source_stop_id"] for s in stops if s["kind"] == "fixed_transit"}),
            "route_coverage": route_coverage, "daily_service": coverage, "scheduled_runs": len(runs),
            "bus_count": len({r["source_vehicle_id"] for r in runs}),
            "selection_method": "All supported observed patterns; display one longest pattern per route",
            "first_departure": datetime.fromtimestamp(start_epoch + min(r["departure_seconds"][0] for r in runs), zone).isoformat(),
            "last_departure": datetime.fromtimestamp(start_epoch + max(r["departure_seconds"][0] for r in runs), zone).isoformat()},
        "demand_model": generated["demand_model"], "annual_training": annual["audit"],
        "observed": {"source_format": "annual_empirical", "requests": None, "passengers": None, "hourly_requests": [], "daily_requests": []},
        "filters": annual["audit"]["filters"], "mapping": {"max_snap_m": max_snap_m, "demand_zones": len(annual["stops"]),
            "fixed_stop_max_snap_m": max(stop["snap_distance_m"] for stop in stops if stop["kind"] == "fixed_transit")},
        "suggested_taxi_count": 20, "limitations": [*data["limitations"],
            "Microtransit requests are generated from the separate annual Ecolane distribution, preserving weekday and time-of-day patterns. They are not observed passenger requests from the February 2025 GPS week.",
            "Published timetable fallback is explicitly modeled, not an observation of missing GPS service. It fills only missing collection periods, not every unobserved stop within a GPS run.",
            "Fallback vehicle identities are modeled block slots. Overlapping published blocks are split into nonoverlapping resources; their count is not an observed fleet count.",
            "Bus motion is exogenous to road congestion; native passenger boarding, capacity and dropoff remain simulated. Bus energy and charging are not modeled in observed-supply mode."]}
    return {"scenario": {"stops": stops, "lines": lines}, "demand": generated["demand"],
            "metadata": metadata, "annual_model": annual["model"], "bus_supply": supply}
