"""Read-only reconciliation of saved native fleet births and feeder assignments."""
from __future__ import annotations

import argparse
from collections import Counter
import hashlib
import json
import math
from pathlib import Path

MILE = 1609.344
FLEET_FIELDS = ("fleet_size", "initial_pool_size", "created_vehicle_count",
                "total_registered_vehicle_count", "active_vehicle_count",
                "retired_vehicle_count", "peak_active_vehicle_count")


def require(condition, message):
    if not condition:
        raise ValueError(message)


def number(value, label, *, integer=False):
    require(isinstance(value, (int, float)) and not isinstance(value, bool)
            and math.isfinite(value) and value >= 0 and (not integer or value == int(value)),
            f"{label} must be finite nonnegative {'integer' if integer else 'numeric'} data")
    return value


def close(value, expected, label):
    number(value, label)
    require(math.isclose(value, expected, rel_tol=1e-9, abs_tol=1e-6), f"{label} differs from evidence")


def read(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def lifecycle(directory, result, taxis, start_tick, end_tick):
    """Require explicit cohorts for elastic fleets; preserve old shared evidence."""
    strategy = result["configuration"]["service_strategy"]
    policy = strategy.get("feeder_fleet_policy", "shared") if strategy["mode"] == "intermodal" else "shared"
    require(policy in {"shared", "reactive_bus_stop"}, "Unknown saved feeder policy")
    initial = result["configuration"]["taxi_count"]
    by_id = {row["taxiId"]: row for row in taxis}
    require(len(by_id) == len(taxis), "Duplicate native taxi ID")
    path = Path(directory) / "vehicle_lifecycle.json"
    if path.exists():
        saved = read(path)
        require(saved["feeder_fleet_policy"] == policy, "Lifecycle feeder policy differs")
        registrations = saved["vehicles"]
    else:
        require(policy == "shared", "Reactive fleet requires saved vehicle lifecycle evidence")
        saved = None
        registrations = [{"taxi_id": identifier, "cohort": "initial_pool", "created_tick": start_tick,
                          "retired_tick": None} for identifier in by_id]
    indexed = {row["taxi_id"]: row for row in registrations}
    require(len(indexed) == len(registrations) and set(indexed) == set(by_id), "Fleet registrations/native IDs differ")
    events, cohorts = {}, Counter()
    retired = 0
    for identifier, registration in indexed.items():
        cohort = registration["cohort"]
        require(cohort in {"initial_pool", "reactive"}, "Unknown native taxi cohort")
        cohorts[cohort] += 1
        born = number(registration["created_tick"], "Taxi birth tick", integer=True)
        ended = registration["retired_tick"]
        require(start_tick <= born <= end_tick and (cohort != "initial_pool" or born == start_tick),
                "Taxi cohort/birth clock differs")
        taxi, native = by_id[identifier], by_id[identifier]["transitMetrics"]
        require(native["createdTick"] == born, "Registered/native taxi birth clock differs")
        require(taxi.get("idlePolicy") == "park_when_unassigned", "Taxi idle-parking policy missing")
        if ended is None:
            require(taxi.get("retired", False) is False and taxi.get("retirementTick") is None
                    and native["snapshotTick"] == end_tick, "Active taxi final snapshot/lifecycle differs")
        else:
            number(ended, "Taxi retirement tick", integer=True)
            require(born <= ended <= end_tick and taxi.get("retired") is True
                    and taxi.get("retirementTick") == ended and native["snapshotTick"] == ended,
                    "Retired taxi does not retain its exact final native snapshot")
            require(not taxi.get("passengerCount", 0) and not taxi.get("onBoard") and not taxi.get("toBoard"),
                    "Retired taxi still carries passengers/assignments")
            retired += 1
            events[ended] = events.get(ended, 0) - 1
        events[born] = events.get(born, 0) + 1
        terminal = end_tick if ended is None else ended
        for sample in native["pickupSamples"]:
            require(sample["generationTick"] <= sample["pickupTick"] and born <= sample["pickupTick"] <= terminal,
                    "Taxi pickup predates its native birth or follows retirement")
            require(sample["completionTick"] is None or
                    sample["pickupTick"] <= sample["completionTick"] <= terminal,
                    "Taxi completion lies outside its native lifetime")
        if cohort == "reactive" and policy == "reactive_bus_stop":
            require(ended is None and taxi.get("retireAfterService") is False,
                    "Persistent feeder unexpectedly retires after service")
    require(cohorts["initial_pool"] == initial, "Initial fleet count differs from configured pool")
    if policy == "shared":
        require(not cohorts["reactive"] and not retired, "Shared fleet has reactive births or retirement")
    current = peak = 0
    for tick in sorted(events):
        current += events[tick]
        peak = max(peak, current)
    if registrations:
        peak = max(peak, 1)
    counts = {"fleet_size": len(indexed), "initial_pool_size": initial,
              "created_vehicle_count": cohorts["reactive"], "total_registered_vehicle_count": len(indexed),
              "active_vehicle_count": len(indexed) - retired, "retired_vehicle_count": retired,
              "peak_active_vehicle_count": peak}
    for key, expected in counts.items():
        if saved is not None:
            require(saved.get(key) == expected, f"Saved lifecycle {key} differs")
        if key in result["microtransit"]:
            require(result["microtransit"][key] == expected, f"Reported fleet {key} differs")
        elif policy == "reactive_bus_stop":
            raise ValueError(f"Reactive fleet omits measured {key}")
    if saved is not None and policy == "reactive_bus_stop":
        require(saved.get("feeder_reuse_radius_miles") == strategy.get("feeder_reuse_radius_miles"),
                "Lifecycle/configured reuse radius differs")
    return {"feeder_fleet_policy": policy, "lifecycle_evidence_inferred": saved is None,
            "counts": counts, "registrations": registrations}


def spawn_certificate(selected, stops, fixed, pickup, tick):
    """Verify recorded exclusions/minimum; native metadata is retained evidence."""
    station = selected["stop_id"]
    require(selected["selection_certified"] is True and selected["status"] == "ok"
            and not selected["unavailable_roads"] and station in fixed
            and selected["zone_id"] == stops[station]["zone_id"]
            and selected["pickup_id"] == pickup["id"] and selected["pickup_zone_id"] == pickup["zone_id"]
            and selected["native_tick"] == tick, "Bus-stop spawn certificate does not match its native leg")
    require(selected["candidate_stops"] == len(fixed), "Spawn omitted fixed-stop candidates")
    modern = "ineligible_stops" in selected
    excluded = selected.get("ineligible_stops", [])
    require(isinstance(excluded, list), "Native spawn exclusions must be a list")
    excluded_ids, excluded_roads = set(), set()
    for row in excluded:
        identifier = row["stop_id"]
        require(identifier in fixed and identifier not in excluded_ids
                and row["zone_id"] == stops[identifier]["zone_id"]
                and isinstance(row["road_id"], str) and bool(row["road_id"])
                and isinstance(row["reason"], str) and bool(row["reason"]),
                "Native spawn exclusion identity/reason is invalid")
        require(number(row["vehicle_length_m"], "Spawn eligibility vehicle length") > 0,
                "Spawn eligibility vehicle length must be positive")
        excluded_ids.add(identifier)
        excluded_roads.add(row["road_id"])
    require(station not in excluded_ids and selected["stop_road_id"] not in excluded_roads,
            "Selected spawn is native-ineligible")
    if modern:
        eligible_count = len(fixed) - len(excluded_ids)
        require(selected["spawn_eligible_stops"] == eligible_count
                and 1 <= selected["unique_candidate_roads"] <= eligible_count
                and selected["unique_all_fixed_stop_roads"] == selected["unique_candidate_roads"] + len(excluded_roads),
                "Native spawn eligibility counts differ")
    route = selected["route"]
    require(route["segmentIds"][0] == selected["stop_road_id"]
            and route["segmentIds"][-1] == selected["pickup_road_id"], "Spawn native route endpoints differ")
    close(selected["distance_m"], route["distance"], "Selected native spawn distance")
    close(route["distance"], route["roadDistance"] + route["connectorDistance"], "Spawn physical route decomposition")
    examined = selected["candidate_audit"]
    require(examined and len({row["road_id"] for row in examined}) == len(examined), "Spawn candidate route audit missing/duplicate")
    require(selected["native_queries"] + selected["cached_queries"] == len(examined)
            and len(examined) + selected["lower_bound_pruned_roads"] == selected["eligible_candidate_roads"],
            "Spawn route query/pruning counts differ")
    available, unreachable = [], []
    for row in examined:
        require(row["stop_id"] in fixed and row["stop_id"] not in excluded_ids
                and row["road_id"] not in excluded_roads, "Spawn candidate is missing or native-ineligible")
        number(row["lower_bound_m"], "Candidate lower bound")
        if row["status"] == "ok":
            number(row["distance_m"], "Candidate native route distance")
            require(row["lower_bound_m"] <= row["distance_m"] + max(1e-6, row["distance_m"] * 1e-9),
                    "Spawn candidate violates its saved lower bound")
            available.append(row)
        else:
            raw = row.get("native_result")
            require(modern and row["status"] == "no_accessible_route" and row["distance_m"] is None
                    and isinstance(raw, dict) and raw.get("status") == "error"
                    and raw.get("errorCode") == "NO_ACCESSIBLE_ROUTE"
                    and raw.get("originRoadId") == row["road_id"]
                    and raw.get("destinationRoadId") == selected["pickup_road_id"]
                    and raw.get("accessCategory") == 4,
                    "Spawn candidate contains failed/native-unknown evidence")
            unreachable.append({"road_id": row["road_id"], "native_result": raw})
    require(selected.get("unreachable_roads", []) == unreachable, "Proven inaccessible route exclusions differ")
    if unreachable:
        raw_evidence = []
        for evidence in selected.get("query_diagnostics", []):
            query, response = evidence["query"], evidence["raw_response"]
            require(evidence["native_tick"] == tick and query["messageType"] == "routesBwRoads"
                    and response.get("status", "ok") in {"ok", "partial"}
                    and isinstance(query.get("data"), list) and isinstance(response.get("data"), list)
                    and len(query["data"]) == len(response["data"]),
                    "Spawn route raw query/response is not correlated")
            for parameters, raw in zip(query["data"], response["data"]):
                require(parameters.get("destinationRoadId") == selected["pickup_road_id"]
                        and parameters.get("accessCategory") == "taxi", "Spawn raw query access/endpoint differs")
                raw_evidence.append((parameters["originRoadId"], raw))
        require(all((row["road_id"], row["native_result"]) in raw_evidence for row in unreachable),
                "Proven inaccessible route lacks its raw native batch evidence")
    require(available, "Spawn has no successful native approach route")
    winner = min(available, key=lambda row: (row["distance_m"], row["stop_id"]))
    require(winner["road_id"] == selected["stop_road_id"] and winner["stop_id"] == station,
            "Spawn did not select the minimum examined native route")
    close(winner["distance_m"], selected["distance_m"], "Spawn winning candidate distance")
    if pickup["id"] in fixed and pickup["id"] not in excluded_ids:
        require(station == pickup["id"] and selected["selection_reason"] == "pickup_is_fixed_stop"
                and selected["minimum_certified"] is False and selected["eligible_candidate_roads"] == 1,
                "Fixed-stop pickup did not spawn at that same stop")
    else:
        reason = ("fixed_pickup_spawn_ineligible_minimum_native_approach_distance"
                  if pickup["id"] in excluded_ids else "minimum_native_approach_distance")
        require(selected["minimum_certified"] is True and selected["selection_reason"] == reason
                and selected["eligible_candidate_roads"] == selected["unique_candidate_roads"],
                "Demand-origin or ineligible-stop spawn lacks its all-eligible-stop native minimum certificate")


def confirmed_assignment_cancellation(journey, leg, taxi_id, assigned_tick, end_tick, native_samples):
    """Certify removal of a matched pickup, without assuming immediate idleness."""
    evidence = journey.get("patience", {})
    receipt = evidence.get("native_cancellation")
    if receipt is None or journey["legs"][-1]["request_id"] != leg["request_id"]:
        return None
    request = leg["request_id"]
    require(journey["stage"] == "abandoned"
            and journey.get("abandonment_reason") == "passenger_patience_exhausted",
            "Assigned cancellation lacks terminal patience abandonment")
    require(leg["pickup_tick"] is None and leg["completion_tick"] is None and request not in native_samples,
            "Canceled assignment has native pickup or completion evidence")
    cancelled = number(journey.get("abandoned_tick"), "Assigned cancellation tick", integer=True)
    require(assigned_tick <= cancelled <= end_tick
            and evidence.get("expired_tick") == cancelled and evidence.get("observed_tick") == cancelled,
            "Assigned cancellation clock precedes assignment, was backdated, or exceeds the horizon")
    response = receipt.get("native_response", {})
    data = response.get("data", [])
    require(receipt.get("confirmed") is True and response.get("status") == "ok"
            and response.get("messageType") == "cancelRequests" and len(data) == 1,
            "Assigned cancellation lacks a confirmed successful native response")
    native = data[0]
    require(native.get("requestId") == request and native.get("status") == "ok"
            and native.get("vehicleId") == taxi_id and native.get("mode") == "taxi"
            and native.get("requestState") == "matched",
            "Assigned cancellation identifies a different request/taxi or unmatched state")
    require(native.get("removedPickupTrip") is True and isinstance(native.get("availableAfterCancellation"), bool),
            "Assigned cancellation does not prove removal of pickup or report native availability")
    return {"tick": cancelled, "available_immediately": native["availableAfterCancellation"]}


def assignments(result, state, taxis, fleet, start_tick, end_tick):
    """Check recorded decisions and native chains, without claiming saved full RPC history."""
    if fleet["feeder_fleet_policy"] != "reactive_bus_stop":
        require(not result.get("reactive_fleet_audit"), "Shared fleet contains reactive assignments")
        return {"status": "not_applicable", "assignment_count": 0}
    strategy = result["configuration"]["service_strategy"]
    radius = strategy.get("feeder_reuse_radius_miles")  # historical reactive missing value means unlimited
    if radius is not None:
        number(radius, "Reuse radius")
        require(radius <= 100, "Reuse radius is outside the validated policy range")
    meters = None if radius is None else radius * MILE
    stops = {row["id"]: row for row in state["stops"]}
    fixed = {identifier for line in state["lines"] for identifier in line["stops"]}
    fixed.update(identifier for identifier, stop in stops.items() if stop.get("kind") == "fixed_transit")
    registry = {row["taxi_id"]: row for row in fleet["registrations"]}
    reactive_ids = {identifier for identifier, row in registry.items() if row["cohort"] == "reactive"}
    legs = {leg["request_id"]: (journey, leg) for journey in result["journeys"]["journeys"] for leg in journey["legs"]}
    sample_ids = {}
    for taxi in taxis:
        for sample in taxi["transitMetrics"]["pickupSamples"]:
            require(sample["requestId"] not in sample_ids, "Duplicate taxi native request")
            sample_ids[sample["requestId"]] = (taxi["taxiId"], sample)
    audits = result.get("reactive_fleet_audit")
    require(isinstance(audits, list), "Reactive assignment audit is missing")
    assigned, born, previous, verified_rows = set(), set(), {}, []
    cancelled_assignments = {}
    reuses_after_cancellation = 0
    native_candidate_records = legacy_candidate_records = 0
    last_tick = start_tick
    for audit in audits:
        request, identifier = audit["request_id"], audit["taxi_id"]
        tick = number(audit["assigned_tick"], "Assignment tick", integer=True)
        require(last_tick <= tick <= end_tick and request not in assigned and request in legs,
                "Reactive assignment order/request correlation differs")
        last_tick = tick
        journey, leg = legs[request]
        require(leg["mode"] == "taxi" and leg["kind"] in {"access", "egress", "recovery"}
                and audit["kind"] == leg["kind"] and audit["status"] == "dispatched"
                and leg["generation_tick"] <= tick and journey["passengers"] <= 6,
                "Reactive assignment is not a valid feeder leg")
        require(identifier in reactive_ids, "Reactive assignment used the initial/shared pool")
        require(leg.get("reactive_vehicle") == audit, "Journey/aggregate reactive assignment evidence differs")
        pickup = stops[leg["origin"]]
        search = audit["reuse_search"]
        require(search["radius_miles"] == radius and search["radius_meters"] == meters,
                "Assignment/configured reuse radius differs")
        require(search["inclusive_boundary_tolerance_m"] == 1e-6, "Reuse boundary tolerance differs")
        candidates = search["candidates"]
        cancellation_release_evidence = {}
        native_candidates = {}
        candidate_ids = [row["taxi_id"] for row in candidates]
        require(len(candidate_ids) == len(set(candidate_ids)) and set(candidate_ids) <= born,
                "Reuse candidates duplicate or precede their feeder births")
        for candidate in candidates:
            distance = number(candidate["distance_m"], "Reuse distance")
            require(candidate["within_radius"] is (meters is None or distance <= meters + 1e-6),
                    "Recorded reuse candidate has incorrect radius eligibility")
            if "native_position" in candidate or "native_availability" in candidate:
                pose, available = candidate.get("native_position"), candidate.get("native_availability")
                require(isinstance(pose, dict) and isinstance(available, dict)
                        and pose.get("vehicleId") == candidate["taxi_id"] == available.get("taxiId"),
                        "Candidate native position/availability identifiers differ or evidence is incomplete")
                require(available.get("hasEnoughBattery") is True
                        and isinstance(available.get("passengerCount"), int)
                        and not isinstance(available["passengerCount"], bool) and available["passengerCount"] == 0,
                        "Candidate native availability does not prove an empty eligible taxi")
                require(isinstance(pose.get("state"), int) and not isinstance(pose["state"], bool)
                        and isinstance(available.get("state"), int) and not isinstance(available["state"], bool)
                        and pose["state"] == available["state"],
                        "Candidate native position/availability states differ")
                require(all(isinstance(pose.get(axis), (int, float)) and not isinstance(pose[axis], bool)
                            and math.isfinite(pose[axis]) for axis in ("x", "y")),
                        "Candidate native position is not finite")
                close(distance, math.hypot(pose["x"] - pickup["x"], pose["y"] - pickup["y"]),
                      "Every-candidate native-position reuse distance")
                native_candidates[candidate["taxi_id"]] = pose
                native_candidate_records += 1
            else:
                legacy_candidate_records += 1
            if candidate["taxi_id"] in previous:
                prior_request = previous[candidate["taxi_id"]]
                prev_leg = legs[prior_request][1]
                completed = prev_leg["completion_tick"] is not None and prev_leg["completion_tick"] <= tick
                cancellation = cancelled_assignments.get(prior_request)
                cancelled = cancellation is not None and cancellation["tick"] <= tick
                if cancelled:
                    if cancellation["available_immediately"]:
                        cancellation_release_evidence[candidate["taxi_id"]] = "native_cancellation_returned_available"
                    elif candidate["taxi_id"] in native_candidates:
                        cancellation_release_evidence[candidate["taxi_id"]] = "later_native_available_pool_and_position"
                    else:
                        # cancelRequests may remove a queued pickup while a non-passenger
                        # trip continues. The receipt alone cannot prove later availability.
                        # Legacy evidence retained only the chosen taxi's native state.
                        pose = audit.get("assignment_position", {})
                        require(candidate["taxi_id"] == identifier and audit["created_new"] is False
                                and pose.get("vehicleId") == identifier
                                and isinstance(pose.get("state"), int) and not isinstance(pose["state"], bool)
                                and pose["state"] in {-1, 0, 5},
                                "Delayed-release cancellation lacks native idle-state evidence at candidate reuse")
                        cancellation_release_evidence[identifier] = "later_native_assignment_position_idle_state"
                require(completed or cancelled,
                        "An available feeder candidate was still serving its previous leg")
        require(search["available_feeder_count"] == len(candidates)
                and search["within_radius_feeder_count"] == sum(row["within_radius"] for row in candidates),
                "Reuse search counts differ from its candidates")
        ordered = sorted(candidates, key=lambda row: (row["distance_m"], row["taxi_id"]))
        require(candidates == ordered, "Reuse candidates are not in deterministic nearest order")
        if ordered:
            close(search["nearest_available_distance_m"], ordered[0]["distance_m"], "Nearest reuse distance")
        else:
            require(search["nearest_available_distance_m"] is None, "Empty reuse search has a distance")
        created = audit["created_new"]
        require(isinstance(created, bool), "Reactive birth marker is not boolean")
        if created:
            require(identifier not in born and audit["created_tick"] == tick == registry[identifier]["created_tick"],
                    "Reactive native birth/assignment clock differs")
            require(not any(row["within_radius"] for row in candidates), "Created a taxi despite an eligible available feeder")
            reason = "no_available_feeder" if not candidates else "all_available_feeders_outside_reuse_radius"
            require(audit["creation_reason"] == reason, "Reactive creation reason differs")
            selected = audit["selection"]
            spawn_certificate(selected, stops, fixed, pickup, tick)
            reply = audit["native_creation_reply"]
            require(len(reply) == 1 and reply[0]["vehicleIds"] == [identifier]
                    and reply[0]["passengerCapacity"] == 6 and reply[0]["retireAfterService"] is False
                    and reply[0]["departureRoadId"] == selected["stop_road_id"]
                    and reply[0]["createdTick"] == tick, "Native feeder creation differs from selected station/birth")
            pose = audit["spawn_position"]
            born.add(identifier)
        else:
            require(identifier in born and ordered and ordered[0]["taxi_id"] == identifier
                    and ordered[0]["within_radius"] is True, "Reused feeder is not the nearest eligible candidate")
            reuses_after_cancellation += previous.get(identifier) in cancelled_assignments
            pose = audit["assignment_position"]
            if identifier in native_candidates:
                require(pose == native_candidates[identifier], "Chosen native pose differs from candidate query evidence")
            require(all(isinstance(pose.get(k), (int, float)) and not isinstance(pose[k], bool)
                        and math.isfinite(pose[k]) for k in ("x", "y")), "Invalid native reuse position")
            actual = math.hypot(pose["x"] - pickup["x"], pose["y"] - pickup["y"])
            close(ordered[0]["distance_m"], actual, "Native chosen-position reuse distance")
        require(pose["vehicleId"] == identifier and all(isinstance(pose.get(k), (int, float))
                and not isinstance(pose[k], bool) and math.isfinite(pose[k]) for k in ("x", "y")),
                "Reactive taxi position does not identify a finite native vehicle pose")
        cancellation = confirmed_assignment_cancellation(journey, leg, identifier, tick, end_tick, sample_ids)
        if cancellation is not None:
            cancelled_assignments[request] = cancellation
        if request in sample_ids:
            actual_id, sample = sample_ids[request]
            require(actual_id == identifier and sample["generationTick"] == leg["generation_tick"]
                    and tick <= sample["pickupTick"] and sample["pickupTick"] == leg["pickup_tick"]
                    and sample["completionTick"] == leg["completion_tick"], "Assigned taxi/native lifecycle differs")
        else:
            require(leg["pickup_tick"] is None and leg["completion_tick"] is None, "Assigned leg claims missing native service")
        previous[identifier] = request
        assigned.add(request)
        verified_rows.append({"request_id": request, "taxi_id": identifier, "kind": leg["kind"],
            "created_new": created, "assigned_tick": tick, "native_pickup": request in sample_ids,
            "native_completed": leg["completion_tick"] is not None,
            "native_confirmed_cancelled": cancellation is not None,
            "native_cancellation_tick": cancellation["tick"] if cancellation else None,
            "native_available_immediately_after_cancellation": cancellation["available_immediately"] if cancellation else None,
            "reuse_after_cancellation_evidence": cancellation_release_evidence.get(identifier),
            "nearest_available_distance_m": search["nearest_available_distance_m"]})
    require(born == reactive_ids, "Native feeder births do not reconcile with assignment creation records")
    for request, (identifier, _) in sample_ids.items():
        leg = legs[request][1]
        if identifier in reactive_ids:
            require(request in assigned, "Reactive native taxi service lacks an assignment record")
        else:
            require(leg["kind"] not in {"access", "egress", "recovery"}, "Feeder leg used the initial pool")
    unassigned = [(journey, leg) for request, (journey, leg) in legs.items()
                  if leg["kind"] in {"access", "egress", "recovery"} and request not in assigned]
    require(all(leg["pickup_tick"] is None and leg["completion_tick"] is None for _, leg in unassigned),
            "Served feeder leg lacks a reactive assignment")
    return {"status": "passed", "feeder_reuse_radius_miles": radius,
            "assignment_count": len(audits), "birth_count": len(born), "reuse_count": len(audits) - len(born),
            "assignments_by_kind": dict(Counter(row["kind"] for row in audits)),
            "creation_reasons": dict(Counter(row["creation_reason"] for row in audits if row["created_new"])),
            "native_completed_assignments": sum(row["native_completed"] for row in verified_rows),
            "native_confirmed_cancelled_assignments": len(cancelled_assignments),
            "reuse_after_confirmed_cancellation_count": reuses_after_cancellation,
            "native_candidate_records_checked": native_candidate_records,
            "legacy_candidates_without_native_rows": legacy_candidate_records,
            "unpicked_uncancelled_assignments": sum(not row["native_pickup"] and not row["native_confirmed_cancelled"]
                                                    for row in verified_rows),
            "unassigned_feeder_requests": len(unassigned),
            "unassigned_feeder_passengers": sum(journey["passengers"] for journey, _ in unassigned),
            "rows": verified_rows,
            "limitations": ["Every candidate retaining raw native position and availability rows is checked for exact identity, empty/battery eligibility, matching state and recomputed distance. Legacy candidates without those rows retain only controller distance evidence, plus the chosen taxi's native position. Responses are bound to the recorded assignment tick by the fingerprinted no-step query sequence; unrelated noncandidate available-pool rows are not retained.",
                "Spawn checks reconcile the selected native route, examined candidate distances, typed inaccessible-route batch evidence, native eligibility exclusions, pruning counts and certificate. Eligibility reasons/vehicle lengths are saved native metadata, not independently reconstructed lane conditions. Unexamined lower-bound trees and every successful competing raw route were not retained; the all-eligible-stop guarantee also relies on the fingerprinted, tested selector.",
                "Native lifecycle journals verify assigned taxi identity, actual pickup/dropoff and nonoverlap. They do not reconstruct every intervening charging or parking transition."]}


def audit_pair(directory):
    directory = Path(directory)
    reports, artifacts = {}, {}
    for name in ("baseline", "intermodal"):
        trial = directory / name
        result, state = read(trial / "metrics.json"), read(trial / "experiment.json")["state"]
        taxis, run = read(trial / "native_taxi_metrics.json"), read(trial / "native_run.json")
        start = run["start_tick"]
        end = start + round(result["configuration"]["duration_seconds"] / result["configuration"]["step_size"])
        fleet = lifecycle(trial, result, taxis, start, end)
        reports[name] = {"fleet": fleet, "assignments": assignments(result, state, taxis, fleet, start, end)}
        for filename in ("metrics.json", "experiment.json", "native_taxi_metrics.json", "native_run.json", "vehicle_lifecycle.json"):
            path = trial / filename
            if path.exists():
                artifacts[str(path.relative_to(directory)).replace("\\", "/")] = sha(path)
    return {"schema_version": 1, "kind": "transit_reactive_assignment_audit", "status": "passed",
            "comparison_sha256": sha(directory / "comparison.json"), "trials": reports,
            "file_sha256": artifacts, "auditor_sha256": sha(__file__)}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pair", type=Path, required=True)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args(argv)
    result = audit_pair(args.pair)
    output = args.output or args.pair / "reactive_assignment_audit.json"
    output.write_text(json.dumps(result, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    print(json.dumps({"status": result["status"], "output": str(output)}))


if __name__ == "__main__":
    main()
