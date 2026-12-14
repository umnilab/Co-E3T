"""Reconcile native taxi trip logs with a completed comparison's fleet counters.

Run from the repository root::

    python -m demo.transit_dashboard.analyze_vehicle_mileage \
        --comparison output/transit-comparison-week-20261204 \
        --output demo/transit_dashboard/baseline_data/comparison/mileage_breakdown.json

Source logs, trials and comparison outcomes are never modified. The resulting
aggregate JSON is portable and contains no individual vehicle/request records.
Strict reconciliation is the default. ``--allow-unclassified`` permits missing
trip-log distance only when a saved native taxi snapshot verifies the counters;
the residual remains explicitly unclassified, regardless of endpoint taxi state.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
from pathlib import Path

METERS_PER_MILE = 1609.344
TOLERANCE_MILES = 0.0001
ENERGY_TOLERANCE_KWH = 0.0001
ROOT = Path(__file__).resolve().parents[2]
CATEGORIES = (
    ("occupied", "Carrying passengers"),
    ("pickup", "Driving to pickup"),
    ("charging_outbound", "Driving to charge"),
    ("charging_return", "Returning from charging"),
    ("cruising", "Cruising without an assignment"),
    ("relocation", "Other relocation"),
    ("parking", "Parked or held idle"),
)


def _json(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def _number(value, label, *, nonnegative=False, integer=False):
    if isinstance(value, bool):
        raise ValueError(f"{label} must be numeric")
    try:
        number = float(value)
    except (ValueError, TypeError) as error:
        raise ValueError(f"{label} must be numeric") from error
    if not math.isfinite(number) or (nonnegative and number < 0) or (integer and number != int(number)):
        raise ValueError(f"{label} is invalid")
    return int(number) if integer else number


def _source(path):
    path = Path(path).resolve()
    try:
        label = path.relative_to(ROOT).as_posix()
    except ValueError:
        label = path.name
    return {"path": label, "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}


def _properties(path):
    result = {}
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith(("#", "!")) and "=" in line:
            key, value = line.split("=", 1)
            result[key.strip()] = value.strip()
    return result


def _category(state, origin):
    if state == 1:
        return "occupied"
    if state == 6:
        return "pickup"
    if state == 4:
        return "charging_outbound"
    if state == 2 and origin < 0:
        return "charging_return"
    if state in (2, 7):
        return "relocation"
    if state == 5:
        return "cruising"
    if state in (-1, 0):
        return "parking"
    raise ValueError(f"Unsupported taxi trip type {state}; cannot safely classify its mileage")


def _fleet_identity(config, native, state, run, lifecycle_path):
    """Audit every created taxi without equating initial supply with fleet growth."""
    taxi_rows = (state.get("taxis") or {}).get("taxis", [])
    final_ids = {_number(row.get("taxiId"), "taxi ID", nonnegative=True, integer=True) for row in taxi_rows}
    initial = _number(config.get("taxi_count"), "initial fleet size", nonnegative=True, integer=True)
    policy = (config.get("service_strategy") or {}).get("feeder_fleet_policy", "shared")
    if len(taxi_rows) != len(final_ids):
        raise ValueError("Final taxi snapshot does not identify the complete isolated trial fleet")
    if not lifecycle_path.is_file():
        if policy == "reactive_bus_stop" and config["service_strategy"]["mode"] == "intermodal":
            raise ValueError("Reactive mileage audit requires saved vehicle_lifecycle.json evidence")
        if len(final_ids) != initial or native.get("fleet_size") != initial:
            raise ValueError("Final taxi snapshot does not identify the complete isolated trial fleet")
        return final_ids, None, {"verified": True, "source_kind": "legacy_fixed_fleet_snapshot",
            "initial_pool_size": initial, "created_vehicle_count": 0, "total_registered_vehicle_count": initial,
            "active_vehicle_count": initial, "retired_vehicle_count": 0, "peak_active_vehicle_count": initial}
    lifecycle = _json(lifecycle_path)
    vehicles = lifecycle.get("vehicles")
    if not isinstance(vehicles, list) or any(not isinstance(row, dict) for row in vehicles):
        raise ValueError("Saved vehicle lifecycle must contain a vehicle registration list")
    final_tick = _number(state.get("tick"), "final trial tick", nonnegative=True, integer=True)
    start_tick = _number(run.get("start_tick", 0), "native start tick", nonnegative=True, integer=True)
    registrations, active, events = {}, set(), {}
    for row in vehicles:
        identifier = _number(row.get("taxi_id"), "registered taxi ID", nonnegative=True, integer=True)
        if identifier in registrations or row.get("cohort") not in {"initial_pool", "reactive"}:
            raise ValueError("Vehicle lifecycle has a duplicate taxi ID or unknown cohort")
        birth = _number(row.get("created_tick"), "taxi creation tick", nonnegative=True, integer=True)
        retirement = row.get("retired_tick")
        if retirement is not None:
            retirement = _number(retirement, "taxi retirement tick", nonnegative=True, integer=True)
        if not start_tick <= birth <= final_tick or retirement is not None and not birth <= retirement <= final_tick:
            raise ValueError("Vehicle lifecycle birth/retirement lies outside the trial")
        if row["cohort"] == "initial_pool" and birth != start_tick:
            raise ValueError("Initial taxi pool was not created at the native start tick")
        registrations[identifier] = {"cohort": row["cohort"], "created_tick": birth, "retired_tick": retirement}
        events[birth] = events.get(birth, 0) + 1
        if retirement is None:
            active.add(identifier)
        else:
            events[retirement] = events.get(retirement, 0) - 1
    concurrent, peak = 0, 0
    for tick in sorted(events):
        concurrent += events[tick]
        peak = max(peak, concurrent)
    peak = max(peak, int(bool(registrations)))
    measured_initial = sum(row["cohort"] == "initial_pool" for row in registrations.values())
    counts = {"initial_pool_size": measured_initial, "created_vehicle_count": len(registrations) - measured_initial,
              "total_registered_vehicle_count": len(registrations), "active_vehicle_count": len(active),
              "retired_vehicle_count": len(registrations) - len(active), "peak_active_vehicle_count": peak}
    if measured_initial != initial or final_ids != active or native.get("fleet_size") != len(registrations):
        raise ValueError("Vehicle lifecycle does not identify the complete isolated fleet and initial pool")
    for source in (lifecycle, native):
        if any(_number(source.get(key), key, nonnegative=True, integer=True) != value for key, value in counts.items()):
            raise ValueError("Vehicle lifecycle counts do not reconcile with trial fleet metrics")
    if lifecycle.get("feeder_fleet_policy") != policy:
        raise ValueError("Vehicle lifecycle feeder policy differs from the recorded trial")
    if counts["created_vehicle_count"] and (policy != "reactive_bus_stop" or config["service_strategy"]["mode"] != "intermodal"):
        raise ValueError("Additional reactive taxis are incompatible with the recorded shared-pool policy")
    return set(registrations), registrations, {"verified": True, "source_kind": "native_birth_registration",
        **counts, "source": _source(lifecycle_path)}


def _native_counters(path, taxi_ids, logged, expected_total, expected_empty, tick=None,
                     registrations=None, expected_energy=None, expected_vacant=None):
    """Verify independent endpoint counters without inferring trip categories."""
    rows = _json(path)
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
        raise ValueError("Saved native taxi metrics must be a list of taxi records")
    identifiers = [_number(row.get("taxiId"), "native taxi ID", integer=True) for row in rows]
    if len(set(identifiers)) != len(rows) or set(identifiers) != taxi_ids:
        raise ValueError("Saved native taxi metrics do not identify the complete isolated fleet")
    total, empty, energy, vacant_seconds, ticks = 0.0, 0.0, 0.0, 0.0, set()
    tolerance = TOLERANCE_MILES * METERS_PER_MILE
    for row, identifier in zip(rows, identifiers):
        counters = row.get("transitMetrics") or {}
        if counters.get("version") != 1:
            raise ValueError("Saved native taxi lifecycle counters have an unsupported version")
        snapshot_tick = _number(counters.get("snapshotTick"), "native snapshot tick", nonnegative=True, integer=True)
        ticks.add(snapshot_tick)
        if registrations is not None:
            registered = registrations[identifier]
            if _number(counters.get("createdTick"), "native creation tick", nonnegative=True, integer=True) != registered["created_tick"]:
                raise ValueError("Native taxi creation tick differs from its lifecycle registration")
            retirement = registered["retired_tick"]
            if retirement is not None:
                if row.get("retired") is not True or row.get("retirementTick") != retirement or snapshot_tick != retirement:
                    raise ValueError("Native retired taxi metrics were not frozen at its recorded retirement")
            elif row.get("retired") is True or snapshot_tick != tick:
                raise ValueError("Saved active native taxi metrics are not from the final trial tick")
        distance = _number(counters.get("distanceMeters"), "native taxi distance", nonnegative=True)
        vacant = _number(counters.get("emptyDistanceMeters"), "native taxi empty distance", nonnegative=True)
        if vacant > distance + tolerance:
            raise ValueError("Saved native empty distance exceeds total distance")
        recorded = logged[identifier]
        if (recorded["total"] > distance + tolerance
                or recorded["empty"] > vacant + tolerance
                or recorded["total"] - recorded["empty"] > distance - vacant + tolerance):
            raise ValueError("Per-taxi trip logs exceed native distance/occupancy counters; cannot classify a residual")
        total += distance
        empty += vacant
        if expected_energy is not None:
            energy += _number(row.get("energyConsumed", row.get("totalEnergyConsumed")), "native consumed energy")
        if expected_vacant is not None:
            vacant_seconds += _number(counters.get("emptySeconds"), "native vacant seconds", nonnegative=True)
    if registrations is None and (len(ticks) > 1 or tick is not None and ticks and ticks != {tick}):
        raise ValueError("Saved native taxi metrics are not from the final trial tick")
    if (abs(total / METERS_PER_MILE - expected_total) > TOLERANCE_MILES
            or abs(empty / METERS_PER_MILE - expected_empty) > TOLERANCE_MILES):
        raise ValueError("Saved native taxi counters do not reconcile with the trial metrics")
    if expected_energy is not None and abs(energy - expected_energy) > ENERGY_TOLERANCE_KWH:
        raise ValueError("Saved native taxi energy counters do not reconcile with the trial metrics")
    if expected_vacant is not None and abs(vacant_seconds - expected_vacant) > 1e-6:
        raise ValueError("Saved native taxi vacant-time counters do not reconcile with the trial metrics")
    return {"verified": True, "snapshot_tick": tick if registrations is not None else next(iter(ticks), tick),
            "native_snapshot_ticks": sorted(ticks), "taxi_count": len(taxi_ids),
            "total_miles": total / METERS_PER_MILE, "empty_miles": empty / METERS_PER_MILE,
            "total_energy_kwh": energy if expected_energy is not None else None,
            "total_vacant_time_seconds": vacant_seconds if expected_vacant is not None else None,
            "source": _source(path)}


def analyze_trial(trial_directory, *, native_directory=None, allow_unclassified=False, native_snapshot=None):
    """Return a verified trip-state decomposition, rejecting incomplete evidence."""
    trial = Path(trial_directory).resolve()
    metrics_path, config_path = trial / "metrics.json", trial / "configuration.json"
    experiment_path, run_path = trial / "experiment.json", trial / "native_run.json"
    metrics, config, experiment, run = map(_json, (metrics_path, config_path, experiment_path, run_path))
    if metrics.get("mode") != "live" or not metrics.get("at_horizon"):
        raise ValueError("Mileage analysis requires a native trial that reached its requested horizon")
    state = experiment.get("state", {})
    native = metrics.get("microtransit", {})
    lifecycle_path = trial / "vehicle_lifecycle.json"
    taxi_ids, registrations, fleet_lifecycle = _fleet_identity(config, native, state, run, lifecycle_path)
    fleet_size = len(taxi_ids)
    sample_ids = {_number(sample.get("taxi_id"), "sample taxi ID", integer=True)
                  for sample in native.get("waiting_time_samples", [])}
    if not sample_ids.issubset(taxi_ids):
        raise ValueError("Lifecycle samples contain taxis outside the final trial fleet")
    native_dir = Path(native_directory or run["simulation_directory"]).resolve()
    ev_logs = sorted(native_dir.glob("agg_output/*/EVLog*.csv"))
    unfinished_logs = sorted(native_dir.glob("agg_output/*/UnfinishedTripLog*.csv"))
    if not ev_logs or not unfinished_logs and not allow_unclassified:
        raise ValueError("Both EVLog and UnfinishedTripLog evidence are required")
    groups = {key: {"key": key, "label": label, "completed_legs": 0, "unfinished_legs": 0,
                    "distance_meters": 0.0, "energy_kwh": 0.0} for key, label in CATEGORIES}
    rows_read = {"completed": 0, "unfinished": 0}
    logged = {identifier: {"total": 0.0, "empty": 0.0} for identifier in taxi_ids}
    for unfinished, paths in ((False, ev_logs), (True, unfinished_logs)):
        distance_field = "accumulatedDistance" if unfinished else "distance"
        for path in paths:
            with path.open(encoding="utf-8", newline="") as stream:
                reader = csv.DictReader(stream)
                required = {"vehicleID", "tripType", "originID", distance_field, "tripEnergy"}
                if unfinished:
                    required.add("vehicleClass")
                if not required.issubset(reader.fieldnames or []):
                    raise ValueError(f"Missing required columns in {path.name}")
                for row in reader:
                    vehicle_id = _number(row["vehicleID"], "logged vehicle ID", integer=True)
                    if unfinished and int(row["vehicleClass"]) != 1:
                        continue  # Bus/private unfinished records belong to other fleets.
                    if vehicle_id not in taxi_ids:
                        raise ValueError(f"EV log contains a vehicle outside the isolated taxi fleet: {vehicle_id}")
                    group = groups[_category(_number(row["tripType"], "trip type", integer=True),
                                             _number(row["originID"], "origin ID", integer=True))]
                    distance = _number(row[distance_field], "trip distance", nonnegative=True)
                    if group["key"] == "parking" and distance > 0.001:
                        raise ValueError("A parked/idle trip reports motion; refusing to label it as stationary")
                    group["distance_meters"] += distance
                    logged[vehicle_id]["total"] += distance
                    if group["key"] != "occupied":
                        logged[vehicle_id]["empty"] += distance
                    group["energy_kwh"] += _number(row["tripEnergy"], "trip energy")
                    group["unfinished_legs" if unfinished else "completed_legs"] += 1
                    rows_read["unfinished" if unfinished else "completed"] += 1
    total = sum(row["distance_meters"] for row in groups.values()) / METERS_PER_MILE
    occupied = groups["occupied"]["distance_meters"] / METERS_PER_MILE
    expected_total = _number(native.get("total_vehicle_mileage_miles"), "native total mileage", nonnegative=True)
    expected_empty = _number(native.get("total_deadhead_mileage_miles"), "native empty mileage", nonnegative=True)
    total_error, empty_error = abs(total - expected_total), abs(total - occupied - expected_empty)
    complete = total_error <= TOLERANCE_MILES and empty_error <= TOLERANCE_MILES
    residual, empty_residual = expected_total - total, expected_empty - (total - occupied)
    snapshot_path = Path(native_snapshot) if native_snapshot is not None else trial / "native_taxi_metrics.json"
    if registrations is not None and not snapshot_path.is_file():
        raise ValueError("Vehicle lifecycle audit requires saved native_taxi_metrics.json counters")
    expected_energy = (_number(native["total_energy_kwh"], "native total energy")
                       if "total_energy_kwh" in native else None)
    expected_vacant = (_number(native["total_vacant_time_seconds"], "native total vacant time", nonnegative=True)
                       if "total_vacant_time_seconds" in native else None)
    native_counter_provenance = None
    if snapshot_path.is_file():
        native_counter_provenance = _native_counters(snapshot_path, taxi_ids, logged, expected_total,
                                                     expected_empty, state.get("tick"), registrations,
                                                     expected_energy, expected_vacant)
    if not complete:
        if (not allow_unclassified or residual <= TOLERANCE_MILES
                or empty_residual < -TOLERANCE_MILES or empty_residual > residual + TOLERANCE_MILES):
            raise ValueError("Trip logs do not reconcile with native total/empty mileage; logs may be incomplete or pickup legs may carry pooled passengers")
        if native_counter_provenance is None:
            raise ValueError("Unclassified mileage requires saved native_taxi_metrics.json counters")
        groups["unclassified"] = {"key": "unclassified", "label": "Unclassified mileage missing from trip logs",
            "completed_legs": None, "unfinished_legs": None,
            "distance_meters": residual * METERS_PER_MILE, "energy_kwh": None}
    for row in groups.values():
        row["distance_miles"] = row["distance_meters"] / METERS_PER_MILE
        row["share_percent"] = 100 * row["distance_miles"] / expected_total if expected_total else 0.0
    logged_energy = sum(row["energy_kwh"] for row in groups.values() if row["energy_kwh"] is not None)
    energy_error = abs(logged_energy - expected_energy) if expected_energy is not None else None
    if complete and energy_error is not None and energy_error > ENERGY_TOLERANCE_KWH:
        raise ValueError("Classified trip-log energy does not reconcile with native consumed energy")
    properties_path = native_dir / "data/Data.properties"
    properties = _properties(properties_path)
    external_dispatch = properties.get("DISPATCHING_CONTROLLED_BY_CONTROL_APIS", "").lower() == "true"
    external_reposition = properties.get("REPOSITIONING_CONTROLLED_BY_CONTROL_APIS", "").lower() == "true"
    cruise = groups["cruising"]
    no_logged_cruising = cruise["completed_legs"] == 0 and cruise["unfinished_legs"] == 0
    evidence = [metrics_path, config_path, experiment_path, run_path, properties_path, *ev_logs, *unfinished_logs]
    if native_counter_provenance is not None:
        evidence.append(snapshot_path)
    if lifecycle_path.is_file():
        evidence.append(lifecycle_path)
    return {
        "available": True, "status": "verified" if complete else "verified_with_unclassified",
        "strategy": config["service_strategy"]["mode"],
        "fleet_size": fleet_size, "simulated_seconds": metrics["elapsed_seconds"],
        "fleet_lifecycle": fleet_lifecycle,
        "original_requests": metrics["journeys"]["generated_requests"],
        "categories": list(groups.values()),
        "total_vehicle_mileage_miles": expected_total, "total_deadhead_mileage_miles": expected_empty,
        "no_cruising_observed": no_logged_cruising if complete else None,
        "no_cruising_logged": no_logged_cruising,
        "cruising_evidence_scope": "reconciled_trip_logs" if complete else "available_trip_logs_only",
        "native_counter_provenance": native_counter_provenance,
        "energy_reconciliation": {"available": expected_energy is not None,
            "verified": energy_error is not None and energy_error <= ENERGY_TOLERANCE_KWH,
            "logged_energy_kwh": logged_energy, "native_energy_kwh": expected_energy,
            "difference_kwh": logged_energy - expected_energy if expected_energy is not None else None,
            "tolerance_kwh": ENERGY_TOLERANCE_KWH},
        "idle_policy": {"external_dispatch": external_dispatch, "external_repositioning": external_reposition,
                        "curbside_hold_enabled": external_dispatch and external_reposition,
                        "automatic_charging_enabled": properties.get("CHARGING_CONTROLLED_BY_CONTROL_APIS", "").lower() == "false"},
        "reconciliation": {"verified": True, "complete": complete,
                           "log_total_miles": total, "log_empty_miles": total - occupied,
                           "unclassified_miles": max(0.0, residual) if not complete else 0.0,
                           "unclassified_empty_miles": max(0.0, empty_residual) if not complete else 0.0,
                           "total_error_miles": total_error, "empty_error_miles": empty_error,
                           "tolerance_miles": TOLERANCE_MILES, "completed_log_rows": rows_read["completed"],
                           "unfinished_log_rows": rows_read["unfinished"],
                           "unfinished_log_present": bool(unfinished_logs)},
        "limitations": [] if complete else [
            "Available trip logs omit some native cumulative mileage. The residual is explicitly unclassified; its trip count and energy are unavailable.",
            "Endpoint vehicle states are not used to assign unlogged distance to pickup, passengers, cruising, parking or charging.",
            "Zero logged cruising is not proof of zero cruising across the missing mileage."],
        "evidence": [_source(p) for p in evidence],
    }


def analyze_comparison(comparison_directory, *, baseline_native=None, intermodal_native=None, allow_unclassified=False):
    comparison = Path(comparison_directory).resolve()
    scenarios = {name: analyze_trial(comparison / name, native_directory=directory, allow_unclassified=allow_unclassified)
                 for name, directory in (("baseline", baseline_native), ("intermodal", intermodal_native))}
    comparison_path = comparison / "comparison.json"
    identity, checksum = None, None
    if comparison_path.is_file():
        paired = _json(comparison_path)
        if paired.get("kind") != "transit_paired_comparison" or paired.get("status") != "completed_native_comparison":
            raise ValueError("Mileage comparison identity requires a completed native paired comparison")
        from .compare import _demand_identity, configuration_with_supply
        for name in scenarios:
            trial_metrics = _json(comparison / name / "metrics.json")
            configuration = configuration_with_supply(_json(comparison / name / "configuration.json"))
            if (trial_metrics.get("source_hashes") != paired.get("source_hashes")
                    or configuration.get("service_strategy") != paired.get("strategies", {}).get(name)
                    or any(configuration.get(key) != value for key, value in paired.get("common_settings", {}).items())
                    or _demand_identity(trial_metrics.get("journeys", {}).get("journeys", [])) != paired.get("original_demand_sha256")):
                raise ValueError("Comparison identity does not match audited trial sources, settings or original demand")
        for field in ("total_vehicle_mileage_miles", "total_deadhead_mileage_miles"):
            matches = [row for row in paired.get("metrics", []) if row.get("metric") == field]
            if len(matches) != 1 or any(abs(_number(matches[0].get(name), "comparison mileage", nonnegative=True)
                                         - scenario[field]) > TOLERANCE_MILES for name, scenario in scenarios.items()):
                raise ValueError("Comparison mileage does not match the audited native trials")
        identity = {key: paired[key] for key in ("created_at_utc", "common_settings", "strategies",
                                                "source_hashes", "original_demand_sha256")}
        checksum = _source(comparison_path)["sha256"]
    status = "verified" if all(row["reconciliation"]["complete"] for row in scenarios.values()) else "verified_with_unclassified"
    return {"schema_version": 1, "status": status, "comparison_id": comparison.name,
            "comparison_identity": identity, "comparison_sha256": checksum,
            "distance_unit": "miles", "scenarios": scenarios,
            "definitions": {
                "scope": "Only the isolated trial's microtransit taxis; fixed buses are excluded.",
                "pickup": "Native pickup-leg travel. Reserved seats are not physical occupancy; the empty-mileage reconciliation verifies this decomposition.",
                "charging_return": "Native relocation legs originating at a negative charging-station ID.",
                "parking": "Curbside or reserved-space holding contributes no driven mileage. Vacant time can accumulate while parked.",
                "energy_kwh": "Native net trip consumption; charging input is not consumption, and regenerative values can be negative.",
                "unclassified": "Native cumulative mileage minus available trip-log distance, accepted only with independently saved per-taxi native counters. Endpoint states never assign its travel purpose; energy and leg counts are unknown.",
                "no_cruising_logged": "No cruising legs in available trip logs. When unclassified mileage exists, whole-run no_cruising_observed is null, not true.",
            },
            "limitations": ["This audit describes only the recorded comparison identified above; it does not measure a new simulation or another configuration.",
                            "Trip-state totals do not explain route choice, optimal pickup distance, or passenger waiting time.",
                            "Missing logs or pooled pickup occupancy are never silently labeled as empty travel. Explicitly unclassified distance remains a limitation even when native counters verify total mileage."]}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--comparison", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--baseline-native", type=Path, help="Override archived baseline native run path")
    parser.add_argument("--intermodal-native", type=Path, help="Override archived intermodal native run path")
    parser.add_argument("--allow-unclassified", action="store_true",
                        help="Retain counter-verified mileage missing from trip logs as an explicit unclassified category")
    args = parser.parse_args(argv)
    report = analyze_comparison(args.comparison, baseline_native=args.baseline_native,
                                intermodal_native=args.intermodal_native, allow_unclassified=args.allow_unclassified)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    temporary = args.output.with_suffix(args.output.suffix + ".tmp")
    temporary.write_text(json.dumps(report, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    temporary.replace(args.output)
    print(f"Verified mileage breakdown written to {args.output}")


if __name__ == "__main__":
    main()
