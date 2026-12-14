"""Audit saved paired native trials; never launch or modify a simulator.

python -m demo.transit_dashboard.audit_paired_experiment --pair output/<pair>
"""
from __future__ import annotations

import argparse
from collections import Counter
import hashlib
import json
import math
from pathlib import Path

from .compare import build_comparison, FLEET_METRICS
from .audit_reactive_fleet import lifecycle as audit_fleet_lifecycle, assignments as audit_assignments
from .audit_weekday_patience import audit_result as audit_patience_result
from .audit_initial_positions import audit_initial_positions


FEEDER_RATIO_FIELD = "feeder_distance_ratio_limit"


def require(condition, message):
    if not condition:
        raise ValueError(message)


def close(actual, expected, label, *, absolute=1e-6, relative=1e-9):
    if expected is None:
        require(actual is None, f"{label}: expected an unavailable value")
    else:
        require(isinstance(actual, (int, float)) and not isinstance(actual, bool)
                and math.isfinite(actual) and math.isclose(actual, expected, rel_tol=relative, abs_tol=absolute),
                f"{label}: {actual!r} differs from {expected!r}")


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def file_digest(path):
    checksum = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            checksum.update(chunk)
    return checksum.hexdigest()


def rows(value):
    if isinstance(value, dict):
        value = value.get("data", value.get("runs", value.get("records")))
    require(isinstance(value, list), "Expected an array of native records")
    return value


def recorded_feeder_policy(result):
    """Read evidence, never the current planner default, for historical runs."""
    candidates = []
    for name, record in (("configured strategy", result.get("configuration", {}).get("service_strategy", {})),
                         ("reported strategy", result.get("service_strategy", {})),
                         ("journey report", result.get("journeys", {}))):
        if FEEDER_RATIO_FIELD in record:
            value = record[FEEDER_RATIO_FIELD]
            require(isinstance(value, (float, int)) and not isinstance(value, bool)
                    and math.isfinite(value) and 0 <= value <= 1,
                    f"{name} feeder distance ratio must be a finite number in [0, 1]")
            candidates.append((name, float(value)))
    if candidates:
        alpha = candidates[0][1]
        require(all(value == alpha for _, value in candidates), "Recorded feeder distance ratios disagree")
        return {FEEDER_RATIO_FIELD: alpha, "feeder_distance_ratio_inferred": False}
    if result.get("journeys", {}).get("microtransit_mileage_reduction_required") is True:
        return {FEEDER_RATIO_FIELD: 1.0, "feeder_distance_ratio_inferred": True}
    return {FEEDER_RATIO_FIELD: None, "feeder_distance_ratio_inferred": False}


def recorded_connection_selection(result):
    """Historical missing policy means timetable feasibility, never today's default."""
    configured = result.get("configuration", {}).get("service_strategy", {})
    selection = configured.get("connection_selection", "timetable_feasible")
    require(selection in {"timetable_feasible", "distance_only"}, "Unknown recorded connection selection")
    for record in (result.get("service_strategy", {}), result.get("journeys", {})):
        if "connection_selection" in record:
            require(record["connection_selection"] == selection, "Recorded connection selections disagree")
    return selection


def supported_trace_distance(schedule, board, alight):
    """Return only a source-supported forward stop-pair distance."""
    stop_ids = schedule["stop_ids"]
    if board not in stop_ids or alight not in stop_ids:
        return None
    a, b = stop_ids.index(board), stop_ids.index(alight)
    if a >= b:
        return None
    distance = schedule["arrival_distance_m"][b] - schedule["departure_distance_m"][a]
    return distance if math.isfinite(distance) and distance > 1e-6 else None


def contract_index(payload, start_tick):
    """Accept upload batches or flattened runs; hash a supplied trace once."""
    indexed = {}
    for record in rows(payload):
        for run in record.get("runs", [record]):
            identifier = run["sourceRunId"]
            require(identifier not in indexed, f"Duplicate native source run {identifier}")
            source = run.get("sourceVehicleId", record.get("sourceVehicleId"))
            require(isinstance(source, str) and source, "Native source vehicle ID is missing")
            trace_hash = run.get("trajectory_sha256", run.get("trajectorySha256"))
            if "trajectory" in run:
                calculated = digest(run["trajectory"])
                require(trace_hash is None or trace_hash == calculated, f"Trajectory hash differs for {identifier}")
                trace_hash = calculated
            require(isinstance(trace_hash, str) and len(trace_hash) == 64, f"Trajectory fingerprint missing for {identifier}")
            item = {key: run[key] for key in ("sourceRunId", "routeName", "sourceKind", "stopZoneIds", "arrivalTicks", "departureTicks")}
            item.update(sourceVehicleId=source, trajectory_sha256=trace_hash)
            count = len(item["stopZoneIds"])
            require(count >= 2 and len(set(item["stopZoneIds"])) == count
                    and len(item["arrivalTicks"]) == len(item["departureTicks"]) == count,
                    f"Invalid sparse stop contract for {identifier}")
            require(all(isinstance(tick, int) and not isinstance(tick, bool) and tick > start_tick
                        for key in ("arrivalTicks", "departureTicks") for tick in item[key]),
                    f"Invalid native stop clocks for {identifier}")
            require(all(a <= d for a, d in zip(item["arrivalTicks"], item["departureTicks"]))
                    and all(d < a for d, a in zip(item["departureTicks"], item["arrivalTicks"][1:])),
                    f"Overlapping native stop clocks for {identifier}")
            indexed[identifier] = item
    return indexed


def audit_trial(directory, result, *, require_savings, detour_limit):
    directory = Path(directory)
    def read(name):
        return json.loads((directory / name).read_text(encoding="utf-8"))
    configuration = read("configuration.json")
    native_run = read("native_run.json")
    export = read("experiment.json")
    state = export["state"]
    native_buses = rows(read("native_bus_journals.json"))
    native_taxis = rows(read("native_taxi_metrics.json"))
    policy = result["configuration"].get("patience_policy", {"family": "disabled"})
    patience_audit = {"status": "not_applicable"}
    if policy.get("family") != "disabled":
        patience_audit = audit_patience_result(result, export, [*native_taxis, *native_buses])
        patience_audit = {key: value for key, value in patience_audit.items() if key != "budgets"}
    require(configuration["source_hashes"] == result["source_hashes"], "Configuration/result provenance differs")
    require(all(configuration[key] == value for key, value in result["configuration"].items()),
            "Configuration/result settings differ")
    feeder_policy = recorded_feeder_policy(result)
    alpha = feeder_policy[FEEDER_RATIO_FIELD]
    connection_selection = recorded_connection_selection(result)
    if require_savings:
        require(result["journeys"].get("microtransit_mileage_reduction_required") is True and alpha is not None,
                "Feeder-distance policy was not recorded; pre-rule results cannot be relabeled")
    require(configuration["native_runtime"]["patch_sha256"] == result["source_hashes"]["native_patch"]
            and configuration["native_runtime"].get("verified") is True,
            "Native runtime patch proof differs from the run fingerprint")
    require(configuration["native_runtime"]["image"] == native_run["image"], "Native image record differs")
    start_tick = native_run["start_tick"]
    require(isinstance(start_tick, int) and not isinstance(start_tick, bool), "Native start_tick is required")
    step = configuration["step_size"]
    end_tick = start_tick + round(configuration["duration_seconds"] / step)
    close(state["tick"], end_tick, "Native final tick", absolute=1)
    contracts = contract_index(read("native_run_contract.json"), start_tick)
    require(all(run["departureTicks"][-1] <= end_tick for run in contracts.values()),
            "Uploaded source service extends beyond the study horizon")
    stops = {stop["id"]: stop["zone_id"] for stop in state["stops"]}
    schedules = {}
    for line in state["lines"]:
        for run in line.get("schedule", []):
            identifier = run["trip_id"]
            require(identifier not in schedules, f"Duplicate exported source run {identifier}")
            schedules[identifier] = {**run, "line_id": line["id"], "stop_ids": run.get("stop_ids", line["stops"])}
    require(set(contracts) == set(schedules), "Native uploads differ from exported schedules")
    def tick(seconds):
        return start_tick + max(1, math.ceil(seconds / step - 1e-8))
    for identifier, run in contracts.items():
        schedule = schedules[identifier]
        require(run["routeName"] == schedule["line_id"] and run["sourceKind"] == schedule["source_kind"],
                f"Native route/source kind differs for {identifier}")
        require(run["stopZoneIds"] == [stops[sid] for sid in schedule["stop_ids"]]
                and run["arrivalTicks"] == list(map(tick, schedule["arrival_seconds"]))
                and run["departureTicks"] == list(map(tick, schedule["departure_seconds"])),
                f"Native stop/clock upload differs from planner input for {identifier}")

    originals = result["journeys"]["journeys"]
    legs = {}
    planned = []
    geographic_distances = {}
    def minimum_supported_distance(plan):
        key = (plan["line_id"], plan["board_stop_id"], plan["alight_stop_id"])
        if key not in geographic_distances:
            distances = [supported_trace_distance(run, key[1], key[2]) for run in schedules.values()
                         if run["line_id"] == key[0]]
            geographic_distances[key] = min((distance for distance in distances if distance is not None), default=None)
        require(geographic_distances[key] is not None, "Geographic plan has no source-supported ordered stop pair")
        return geographic_distances[key]

    for journey in originals:
        require(journey["legs"] and journey["legs"][0]["origin"] == journey["origin"]
                and journey["legs"][0]["ready_tick"] == journey["generation_tick"],
                "Journey does not begin at its original origin/time")
        previous = None
        for leg in journey["legs"]:
            identifier = leg["request_id"]
            require(identifier not in legs, f"Native request reused across journey legs: {identifier}")
            legs[identifier] = (journey, leg)
            require(journey["generation_tick"] <= leg["ready_tick"] <= leg["generation_tick"] <= end_tick,
                    f"Invalid generation/ready clocks on request {identifier}")
            if previous is not None:
                require(previous["completion_tick"] == leg["ready_tick"] and previous["destination"] == leg["origin"],
                        f"Transfer was not released from actual previous dropoff: {identifier}")
                require(leg["generation_tick"] >= previous["completion_tick"] + math.ceil(
                    configuration["service_strategy"]["transfer_buffer_seconds"] / step),
                    f"Transfer buffer omitted: {identifier}")
            previous = leg
        plan = journey["plan"]
        if "connection_selection" in plan:
            require(plan["connection_selection"] == connection_selection, "Plan connection selection differs from configured policy")
        if require_savings:
            if FEEDER_RATIO_FIELD in plan:
                close(plan[FEEDER_RATIO_FIELD], alpha, "Plan feeder distance ratio", absolute=0, relative=0)
            else:
                require(feeder_policy["feeder_distance_ratio_inferred"], "New plan omits its feeder distance ratio")
        if plan["mode"] != "intermodal":
            continue
        direct, access, bus, egress = (plan[key] for key in
            ("direct_distance_m", "access_distance_m", "bus_distance_m", "egress_distance_m"))
        require(all(isinstance(v, (int, float)) and math.isfinite(v) and v > 0 for v in (direct, access, bus, egress)),
                f"Invalid planned distance for journey {journey['journey_id']}")
        tolerance = max(1e-6, direct * 1e-9)
        feeders = access + egress
        saved = direct - feeders
        if require_savings:
            require(alpha * direct - feeders > tolerance,
                    f"Journey {journey['journey_id']} does not meet the strict feeder distance ratio")
            require(plan.get("microtransit_mileage_reduction_required") is True, "Feeder-saving policy missing")
            for key, value in (("planned_microtransit_distance_m", access + egress),
                               ("planned_microtransit_saved_m", saved),
                               ("planned_microtransit_saved_fraction", saved / direct),
                               ("microtransit_savings_tolerance_m", tolerance)):
                close(plan.get(key), value, key)
            if not feeder_policy["feeder_distance_ratio_inferred"] or "max_feeder_distance_m" in plan:
                close(plan.get("max_feeder_distance_m"), alpha * direct, "Plan feeder distance budget")
            if not feeder_policy["feeder_distance_ratio_inferred"] or "planned_feeder_distance_ratio" in plan:
                close(plan.get("planned_feeder_distance_ratio"), (access + egress) / direct, "Planned feeder distance ratio")
        close(plan["total_distance_m"], access + bus + egress, "Planned total distance")
        close(plan["detour_ratio"], (access + bus + egress) / direct, "Planned detour ratio")
        close(plan["detour_ratio_limit"], detour_limit, "Configured detour limit")
        require(plan["detour_ratio"] <= detour_limit + 1e-9, "Planned total detour exceeds its limit")
        if connection_selection == "distance_only":
            require("planning_bus_distance_m" in plan, "Distance-only plan omits its retained initial bus distance")
            require(plan.get("planning_bus_distance_basis") == "minimum_supported_run_distance_for_stop_pair",
                    "Distance-only plan has an invalid initial bus distance basis")
            close(plan["planning_bus_distance_m"], minimum_supported_distance(plan),
                  "Initial geographic planning bus trace distance")
        selected_id = plan.get("observed_run_id")
        if selected_id is not None:
            require(selected_id in schedules, "Plan selected an unknown observed source run")
            selected = schedules[selected_id]
            distance = supported_trace_distance(selected, plan["board_stop_id"], plan["alight_stop_id"])
            require(distance is not None, "Planned stops are not a supported ordered subset")
            close(bus, distance, "Selected run trace distance")
            require(plan["line_id"] == selected["line_id"], "Plan line differs from selected run")
            if connection_selection == "distance_only":
                connection = journey.get("boarding_connection") or {}
                require(connection.get("observed_run_id") == selected_id
                        and any(leg["mode"] == "bus" and leg.get("observed_run_id") == selected_id
                                for leg in journey["legs"]),
                        "Distance-only plan bound a source run before actual transfer release")
            distance_basis = "selected_source_run"
        else:
            require(connection_selection == "distance_only", "Timetable-feasible plan lacks its selected source run")
            require(not journey.get("boarding_connection") and not any(leg["mode"] == "bus" for leg in journey["legs"]),
                    "A released bus leg lacks its selected source run")
            require(all(plan.get(key) is None for key in ("trip_id", "board_arrival_seconds", "board_departure_seconds",
                        "alight_arrival_seconds", "alight_departure_seconds", "bus_wait_seconds")),
                    "Unbound distance-only plan contains a departure selection")
            close(bus, minimum_supported_distance(plan), "Minimum supported geographic bus trace distance")
            distance_basis = "minimum_supported_source_trace"
        planned.append({"journey_id": journey["journey_id"], "direct_m": direct,
                        "feeders_m": access + egress, "saved_m": saved, "detour_ratio": plan["detour_ratio"],
                        "bus_distance_basis_checked": distance_basis,
                        "feeder_distance_ratio": (access + egress) / direct,
                        "feeder_budget_margin_m": alpha * direct - feeders if alpha is not None else None})

    source_counts = Counter(run["sourceVehicleId"] for run in contracts.values())
    bus_ids, source_ids, bus_samples = set(), set(), {}
    for bus in native_buses:
        identifier = bus["busId"]
        meta = bus["observedService"]
        source = meta["sourceVehicleId"]
        require(identifier not in bus_ids and source not in source_ids, "Duplicate bus/source vehicle identity")
        bus_ids.add(identifier); source_ids.add(source)
        require(meta["completedRuns"] == meta["runCount"] == source_counts[source],
                f"Observed runs were not all realized for source vehicle {source}")
        require(bus["onRoad"] is False and meta["energyMode"] == "not_modeled"
                and all(bus.get(key) is None for key in ("battery", "energyConsumed", "totalEnergyConsumed")),
                "Observed bus has unexpected physical/energy state")
        for sample in bus["transitMetrics"]["pickupSamples"]:
            request_id = sample["requestId"]
            require(request_id not in bus_samples and request_id in legs, "Unknown/duplicate native bus pickup")
            journey, leg = legs[request_id]
            run = contracts[sample["observedRunId"]]
            require(leg["mode"] == "bus" and leg["observed_run_id"] == sample["observedRunId"]
                    and journey["plan"]["observed_run_id"] == sample["observedRunId"]
                    and journey["boarding_connection"]["observed_run_id"] == sample["observedRunId"]
                    and leg["line_id"] == sample["routeName"] == run["routeName"]
                    and leg["bus_id"] == identifier and run["sourceVehicleId"] == source,
                    f"Native bus binding differs on request {request_id}")
            require(sample["originZoneId"] == stops[leg["origin"]]
                    and sample["destinationZoneId"] == stops[leg["destination"]], "Native bus endpoints differ")
            a, b = (run["stopZoneIds"].index(sample[key]) for key in ("originZoneId", "destinationZoneId"))
            require(a < b and run["arrivalTicks"][a] <= sample["pickupTick"] <= run["departureTicks"][a],
                    "Native boarding was outside the supported source window")
            if sample["completionTick"] is not None:
                require(sample["completionTick"] == run["arrivalTicks"][b], "Native alighting missed its source arrival")
            bus_samples[request_id] = sample
    require(source_ids == set(source_counts), "Native source fleet differs from uploaded supply")

    taxi_samples, taxi_ids = {}, set()
    fleet_lifecycle = audit_fleet_lifecycle(directory, result, native_taxis, start_tick, end_tick)
    vehicle_totals = {key: 0 for key in ("total_vehicle_mileage_miles", "total_deadhead_mileage_miles",
                                       "total_vacant_time_seconds", "total_energy_kwh")}
    for taxi in native_taxis:
        require(taxi["taxiId"] not in taxi_ids and taxi.get("idlePolicy") == "park_when_unassigned",
                "Duplicate taxi or missing six-seat parking policy")
        taxi_ids.add(taxi["taxiId"])
        native = taxi["transitMetrics"]
        vehicle_totals["total_vehicle_mileage_miles"] += native["distanceMeters"] / 1609.344
        vehicle_totals["total_deadhead_mileage_miles"] += native["emptyDistanceMeters"] / 1609.344
        vehicle_totals["total_vacant_time_seconds"] += native["emptySeconds"]
        vehicle_totals["total_energy_kwh"] += taxi["energyConsumed"]
        samples = native["pickupSamples"]
        completed = [sample for sample in samples if sample["completionTick"] is not None]
        require(len(samples) == taxi["pickupRequests"] and len(completed) == taxi["dropoffRequests"]
                and sum(s["passengers"] for s in samples) == taxi["pickupPassengers"]
                and sum(s["passengers"] for s in completed) == taxi["dropoffPassengers"],
                "Taxi journal/counter counts differ")
        for sample in samples:
            request_id = sample["requestId"]
            require(request_id not in taxi_samples and request_id in legs and legs[request_id][1]["mode"] == "taxi",
                    "Unknown/duplicate taxi pickup")
            taxi_samples[request_id] = sample
    require(len(taxi_ids) == fleet_lifecycle["counts"]["total_registered_vehicle_count"], "Native taxi fleet size differs")
    reactive_assignments = audit_assignments(result, state, native_taxis, fleet_lifecycle, start_tick, end_tick)
    for key, value in vehicle_totals.items():
        close(result["microtransit"][key], value, key)
    taxi_generated = [(j, leg) for j, leg in legs.values() if leg["mode"] == "taxi"]
    taxi_completed = [s for s in taxi_samples.values() if s["completionTick"] is not None]
    picked_passengers = sum(s["passengers"] for s in taxi_samples.values())
    for key, value in (("generated_requests", len(taxi_generated)),
                       ("generated_passengers", sum(j["passengers"] for j, _ in taxi_generated)),
                       ("completed_requests", len(taxi_completed)),
                       ("served_passengers", sum(s["passengers"] for s in taxi_completed)),
                       ("picked_up_requests", len(taxi_samples)), ("picked_up_passengers", picked_passengers)):
        close(result["microtransit"][key], value, f"Taxi leg {key}")
    close(result["microtransit"]["average_waiting_time_seconds"],
          sum(s["waitingSeconds"] * s["passengers"] for s in taxi_samples.values()) / picked_passengers if picked_passengers else None,
          "Taxi native pickup wait")
    for request_id, (journey, leg) in legs.items():
        sample = (bus_samples if leg["mode"] == "bus" else taxi_samples).get(request_id)
        if sample is None:
            require(leg["pickup_tick"] is None and leg["completion_tick"] is None,
                    f"Claimed service lacks native lifecycle evidence: {request_id}")
            continue
        require(sample["generationTick"] == leg["generation_tick"] and sample["passengers"] == journey["passengers"]
                and sample["pickupTick"] == leg["pickup_tick"] and sample["completionTick"] == leg["completion_tick"],
                f"Native lifecycle differs from journey leg {request_id}")
    completed = [j for j in originals if j["stage"] == "completed"]
    for journey in completed:
        require(journey["legs"][-1]["completion_tick"] == journey["completion_tick"]
                and journey["legs"][-1]["destination"] == journey["destination"]
                and all(leg["completion_tick"] is not None for leg in journey["legs"]),
                "Original completion lacks an unbroken completed native chain")
    served = sum(j["passengers"] for j in completed)
    waits = sum(sum(leg["pickup_tick"] - leg["ready_tick"] for leg in j["legs"]) * step * j["passengers"] for j in completed)
    time = sum((j["completion_tick"] - j["generation_tick"]) * step * j["passengers"] for j in completed)
    close(result["journeys"]["average_waiting_time_seconds"], waits / served if served else None, "Original passenger waiting")
    close(result["journeys"]["average_journey_time_seconds"], time / served if served else None, "Original passenger journey time")
    require(result["journeys"]["stage_counts"] == dict(Counter(j["stage"] for j in originals)), "Journey stage counts differ")
    for key, value in (("planned_intermodal_requests", len(planned)),
                       ("completed_intermodal_requests", sum(any(leg["kind"] == "bus" for leg in j["legs"]) for j in completed)),
                       ("direct_fallback_requests", sum(j["plan"]["mode"] != "intermodal" for j in originals)
                        if configuration["service_strategy"]["mode"] == "intermodal" else 0),
                       ("recovery_requests", sum(j["fallback_after_access"] for j in originals)),
                       ("abandoned_requests", sum(j["stage"] == "abandoned" for j in originals))):
        close(result["journeys"][key], value, f"Journey {key}")
    return {"original_requests": len(originals), "original_passengers": sum(j["passengers"] for j in originals),
            "completed_original_requests": len(completed), "served_original_passengers": served,
            "native_taxi_count": len(taxi_ids), "native_bus_count": len(bus_ids), "source_runs": len(contracts),
            "bus_source_kinds": dict(Counter(run["sourceKind"] for run in contracts.values())),
            "native_taxi_pickups": len(taxi_samples), "native_bus_pickups": len(bus_samples),
            "native_completed_bus_legs": sum(s["completionTick"] is not None for s in bus_samples.values()),
            "pending_or_abandoned_unpicked_legs": sum(leg["pickup_tick"] is None for _, leg in legs.values()),
            "planned_connections_checked": len(planned), "planned_connection_rows": planned,
            "connection_selection": connection_selection,
            **feeder_policy, "feeder_policy_enforced": require_savings,
            "minimum_planned_feeder_saving_m": min((row["saved_m"] for row in planned), default=None),
            "maximum_planned_feeder_distance_ratio": max((row["feeder_distance_ratio"] for row in planned), default=None),
            "minimum_feeder_budget_margin_m": min((row["feeder_budget_margin_m"] for row in planned
                                                    if row["feeder_budget_margin_m"] is not None), default=None),
            "maximum_planned_detour_ratio": max((row["detour_ratio"] for row in planned), default=None),
            "injected_demand_sha256": digest(sorted([j["generation_tick"] - start_tick, j["requested_seconds"],
                j["origin"], j["destination"], j["passengers"]] for j in originals)),
            "native_supply_sha256": digest([contracts[key] for key in sorted(contracts)]),
            "initial_native_tick": start_tick, "native_vehicle_metrics": vehicle_totals,
            "fleet_lifecycle": fleet_lifecycle, "reactive_assignments": reactive_assignments,
            "patience_audit": patience_audit}


def audit_pair(directory, *, expected_duration=604800, detour_limit=1.5):
    directory = Path(directory)
    results = {name: json.loads((directory / name / "metrics.json").read_text(encoding="utf-8"))
               for name in ("baseline", "intermodal")}
    rebuilt = build_comparison(results["baseline"], results["intermodal"])
    recorded = json.loads((directory / "comparison.json").read_text(encoding="utf-8"))
    legacy_patience = all("patience_policy" not in trial["configuration"] for trial in results.values())
    for key in ("common_settings", "strategies", "source_hashes", "original_demand_sha256"):
        expected = rebuilt[key]
        if key == "common_settings" and legacy_patience and "patience_policy" not in recorded[key]:
            expected = {name: value for name, value in expected.items() if name != "patience_policy"}
        require(recorded[key] == expected, f"Published paired comparison differs from native trials: {key}")
    legacy_fleet = all("feeder_fleet_policy" not in source for trial in results.values()
                       for source in (trial["configuration"]["service_strategy"], trial["service_strategy"], trial["journeys"]))
    expected_metrics = rebuilt["metrics"]
    fleet_metric_ids = {key for key, _ in FLEET_METRICS}
    if legacy_fleet and not any(row["metric"] in fleet_metric_ids for row in recorded["metrics"]):
        expected_metrics = [row for row in expected_metrics if row["metric"] not in fleet_metric_ids]
    require(recorded["metrics"] == expected_metrics, "Published paired comparison differs from native trials: metrics")
    fleet_outcome_fields = set(rebuilt["fleet_supply"]["intermodal"])
    for name in results:
        expected_outcome = dict(rebuilt["outcomes"][name])
        if legacy_fleet and not any(key in recorded["outcomes"][name] for key in fleet_outcome_fields):
            for key in fleet_outcome_fields:
                expected_outcome.pop(key, None)
        if legacy_fleet and "abandoned_requests_by_leg" not in recorded["outcomes"][name]:
            expected_outcome.pop("abandoned_requests_by_leg", None)
        require(recorded["outcomes"][name] == expected_outcome,
                f"Published paired comparison differs from native trials: {name} outcomes")
    if "fleet_supply" in recorded:
        require(recorded["fleet_supply"] == rebuilt["fleet_supply"], "Published fleet supply differs from native trials")
    else:
        require(legacy_fleet, "Explicit feeder policy is missing its paired fleet supply report")
    feeder_policy = recorded_feeder_policy(results["intermodal"])
    expected_policy = dict(rebuilt.get("connection_policy") or {})
    require(expected_policy.get("requires_microtransit_mileage_reduction") is True
            and feeder_policy[FEEDER_RATIO_FIELD] is not None,
            "Comparison does not explicitly identify the feeder-saving policy; pre-rule results cannot be relabeled")
    close(expected_policy.get(FEEDER_RATIO_FIELD), feeder_policy[FEEDER_RATIO_FIELD], "Comparison feeder distance ratio", absolute=0, relative=0)
    require(expected_policy.get("feeder_distance_ratio_inferred") is feeder_policy["feeder_distance_ratio_inferred"],
            "Comparison feeder ratio provenance differs")
    recorded_policy = recorded.get("connection_policy") or {}
    # An original pre-alpha report is accepted unchanged only when its native
    # trial explicitly records the earlier strict feeder-saving rule (alpha=1).
    legacy_fields = (FEEDER_RATIO_FIELD, "feeder_distance_ratio_inferred")
    if feeder_policy["feeder_distance_ratio_inferred"] and all(key not in recorded_policy for key in legacy_fields):
        for key in legacy_fields:
            expected_policy.pop(key)
    selection_sources = (results["intermodal"]["service_strategy"],
                         results["intermodal"]["configuration"]["service_strategy"],
                         results["intermodal"]["journeys"])
    selection_inferred = all("connection_selection" not in source for source in selection_sources)
    legacy_selection_fields = ("connection_selection", "max_bus_wait_seconds")
    if selection_inferred and all(key not in recorded_policy for key in legacy_selection_fields):
        # Historical reports already retain their finite bus-wait cap in the
        # strategy; the newer policy summary must not invalidate those bytes.
        for key in legacy_selection_fields:
            expected_policy.pop(key, None)
    fleet_policy_fields = ("feeder_fleet_policy", "feeder_lifecycle", "unlimited_additional_feeders", "feeder_fleet_policy_inferred")
    radius_policy_fields = ("feeder_reuse_radius_miles", "feeder_reuse_radius_inferred", "feeder_reuse_distance_definition")
    if legacy_fleet and all(key not in recorded_policy for key in (*fleet_policy_fields, *radius_policy_fields)):
        for key in (*fleet_policy_fields, *radius_policy_fields):
            expected_policy.pop(key, None)
    elif all("feeder_reuse_radius_miles" not in source for source in selection_sources) and all(
            key not in recorded_policy for key in radius_policy_fields):
        for key in radius_policy_fields:
            expected_policy.pop(key, None)
    require(recorded_policy == expected_policy, "Published connection policy differs from recorded native feeder ratio")
    require(rebuilt["common_settings"]["bus_supply_mode"] == "observed_replay", "This audit requires observed-supply trials")
    close(rebuilt["common_settings"]["duration_seconds"], expected_duration, "Requested paired study duration")
    trial_audits = {name: audit_trial(directory / name, result, require_savings=name == "intermodal", detour_limit=detour_limit)
                    for name, result in results.items()}
    require(trial_audits["baseline"]["native_supply_sha256"] == trial_audits["intermodal"]["native_supply_sha256"]
            and trial_audits["baseline"]["initial_native_tick"] == trial_audits["intermodal"]["initial_native_tick"],
            "Trials did not upload identical native bus service")
    require(trial_audits["baseline"]["injected_demand_sha256"] == trial_audits["intermodal"]["injected_demand_sha256"],
            "Original demand was injected at different native times")
    before_patience = trial_audits["baseline"]["patience_audit"]
    after_patience = trial_audits["intermodal"]["patience_audit"]
    require(before_patience["status"] == after_patience["status"], "Paired patience activation differs")
    if before_patience["status"] == "passed":
        require(results["baseline"]["configuration"]["patience_policy"]
                == results["intermodal"]["configuration"]["patience_policy"], "Paired patience policies differ")
        require(before_patience["original_party_draws_sha256"] == after_patience["original_party_draws_sha256"],
                "Paired original-party patience draws differ")
    initial_positions = audit_initial_positions(directory)
    filenames = ["comparison.json"] + [f"{name}/{file}" for name in results for file in
        ("metrics.json", "configuration.json", "native_run.json", "experiment.json", "native_run_contract.json",
         "native_bus_journals.json", "native_taxi_metrics.json")]
    filenames.extend(f"{name}/vehicle_lifecycle.json" for name in results
                     if (directory / name / "vehicle_lifecycle.json").exists())
    return {"schema_version": 1, "kind": "transit_paired_native_audit", "status": "passed",
            "common_settings": rebuilt["common_settings"], "source_hashes": rebuilt["source_hashes"],
            "legacy_disabled_patience_inferred": legacy_patience,
            "connection_policy": {**feeder_policy, "requires_microtransit_mileage_reduction": True,
                "connection_selection": recorded_connection_selection(results["intermodal"]),
                "connection_selection_inferred": selection_inferred,
                "max_bus_wait_seconds": results["intermodal"]["configuration"]["service_strategy"].get("max_bus_wait_seconds", 1800.)},
            "original_demand_sha256": rebuilt["original_demand_sha256"], "trials": trial_audits,
            "initial_positions": initial_positions,
            "auditor_sha256": file_digest(__file__),
            "fleet_auditor_sha256": file_digest(Path(__file__).with_name("audit_reactive_fleet.py")),
            "patience_auditor_sha256": file_digest(Path(__file__).with_name("audit_weekday_patience.py")),
            "initial_position_auditor_sha256": initial_positions["auditor_sha256"],
            "artifacts": [{"path": file, "sha256": file_digest(directory / file)} for file in filenames],
            "limits": ["Feeder savings and detour rules constrain planned passenger routes, not realized total fleet mileage or deadheading.",
                       ("Initial taxi IDs, measured positions, speeds and states match exactly at native start, at the saved 0.0001 m position precision."
                        if initial_positions["measured_equality_verified"] else initial_positions["reason"]),
                       "Native counters include unfinished vehicle movement; completed-trip CSV files need not contain all horizon mileage.",
                       "Original incomplete journeys remain unserved at the finite horizon; completed transfer legs are not extra passengers.",
                       "Observed bus motion is exogenous, with explicitly labeled timetable fallback; bus energy is not modeled."]}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pair", required=True, type=Path)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--expected-days", type=float, default=7)
    parser.add_argument("--detour-limit", type=float, default=1.5)
    args = parser.parse_args(argv)
    result = audit_pair(args.pair, expected_duration=args.expected_days * 86400, detour_limit=args.detour_limit)
    output = args.output or args.pair / "paired_audit.json"
    output.write_text(json.dumps(result, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    print(json.dumps({"status": result["status"], "output": str(output),
                      "planned_connections_checked": result["trials"]["intermodal"]["planned_connections_checked"]}))


if __name__ == "__main__":
    main()
