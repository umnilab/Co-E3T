"""Compare door-to-door and microtransit/bus/microtransit native trials.

Both scenarios receive identical original demand, initial taxi pool/placement,
simulation seed, timetable and control cadence. Reactive feeder supply is an
explicit additional resource assumption. Transfer legs never become new passengers
in the comparison. Preview scores and mismatched inputs are rejected.
"""
from __future__ import annotations

import argparse
from collections import Counter
import csv
from datetime import datetime, timezone
import hashlib
import json
import math
from pathlib import Path

from demo.transit_dashboard.helpers.transit_journeys import validate_strategy, parse_feeder_reuse_radius


KIND = "transit_paired_comparison"
METRICS = (
    ("total_vehicle_mileage_miles", "Total microtransit vehicle mileage", "miles", "microtransit", 1),
    ("served_passengers", "Passengers reaching final destination", "passengers", "journeys", 1),
    ("service_rate_percent", "End-to-end passenger service rate", "%", "journeys", 1),
    ("average_waiting_time_seconds", "Average total waiting time", "minutes", "journeys", 1 / 60),
    ("total_deadhead_mileage_miles", "Microtransit deadhead mileage", "miles", "microtransit", 1),
    ("total_vacant_time_seconds", "Total microtransit vacant time", "vehicle-hours", "microtransit", 1 / 3600),
    ("total_energy_kwh", "Net microtransit energy consumed", "kWh", "microtransit", 1),
    ("average_journey_time_seconds", "Average end-to-end journey time", "minutes", "journeys", 1 / 60),
)
FLEET_METRICS = (
    ("initial_pool_size", "Initial reusable taxi pool"),
    ("created_vehicle_count", "Additional feeder taxis created"),
    ("total_registered_vehicle_count", "Total distinct microtransit taxis"),
    ("active_vehicle_count", "Active microtransit taxis at horizon"),
    ("retired_vehicle_count", "Retired microtransit taxis"),
    ("peak_active_vehicle_count", "Peak concurrent microtransit taxis"),
)
LEGACY_COMMON_FIELDS = ("taxi_count", "max_wait_seconds", "simulation_seed", "demand_seed",
                 "dispatch_interval_seconds", "demand_multiplier", "duration_seconds",
                 "service_date", "start_time", "step_size", "microtransit_capacity",
                 "fleet_placement_policy", "dispatch_policy", "reservation_lookahead_seconds")
LEGACY_SUPPLY_SETTINGS = {"bus_supply_mode": "gtfs_native", "gps_gap_policy": "not_applicable",
                          "service_timezone": "America/Chicago"}
COMMON_FIELDS = (*LEGACY_COMMON_FIELDS, *LEGACY_SUPPLY_SETTINGS, "patience_policy")
SOURCE_FIELDS = ("network", "demand_model", "gtfs", "native_patch", "orchestration", "native_image", "runtime_config")


def configuration_with_supply(configuration):
    """Missing supply fields in historical artifacts mean the original GTFS model."""
    return {**LEGACY_SUPPLY_SETTINGS, "patience_policy": {"family": "disabled", "seed": 42},
            "replay_interval_seconds": None, **configuration}


def _recorded_strategy(value):
    """Validate recorded settings without applying today's policy to historical runs."""
    settings = validate_strategy({"connection_selection": "timetable_feasible",
                                  "max_bus_wait_seconds": 1800.0,
                                  "feeder_reuse_radius_miles": None,
                                  "feeder_fleet_policy": "shared", **value})
    if settings["mode"] != "intermodal" or settings["feeder_fleet_policy"] != "reactive_bus_stop":
        # Reuse radius has no effect on fixed/shared supply. Normalize only the
        # comparison view; never rewrite raw recorded settings or identities.
        settings["feeder_reuse_radius_miles"] = None
    if "feeder_distance_ratio_limit" not in value:
        settings.pop("feeder_distance_ratio_limit", None)
    return settings


def recorded_feeder_distance_ratio(result):
    """Resolve measured alpha; only the explicit pre-alpha saving rule implies 1.0."""
    field = "feeder_distance_ratio_limit"
    report = result.get("journeys") or {}
    sources = (result.get("service_strategy") or {},
               (result.get("configuration") or {}).get("service_strategy") or {}, report)
    values = [_number(source[field], "Recorded feeder distance ratio", nonnegative=True)
              for source in sources if field in source]
    if any(value > 1 for value in values):
        raise ValueError("Recorded feeder distance ratio must be between 0 and 1")
    if values and any(value != values[0] for value in values):
        raise ValueError("Reported and configured feeder distance ratios differ")
    if report.get("microtransit_mileage_reduction_required") is not True:
        return None
    return values[0] if values else 1.0


def _number(value, name, *, nullable=False, nonnegative=False, integer=False):
    if nullable and value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError(f"{name} must be a finite number")
    if nonnegative and value < 0 or integer and int(value) != value:
        raise ValueError(f"{name} has an invalid value")
    return value


def fleet_measurements(result):
    """Validate measured fleet growth, preserving historical shared-pool meaning."""
    strategy = _recorded_strategy((result.get("configuration") or {}).get("service_strategy") or {})
    policy = strategy["feeder_fleet_policy"] if strategy["mode"] == "intermodal" else "shared"
    micro = result.get("microtransit") or {}
    fields = [key for key, _ in FLEET_METRICS]
    initial = _number(result["configuration"]["taxi_count"], "Initial taxi pool", nonnegative=True, integer=True)
    present = [key in micro for key in fields]
    if any(present) and not all(present):
        raise ValueError("Trial has incomplete native fleet lifecycle counts")
    inferred = not any(present)
    if inferred:
        if policy != "shared":
            raise ValueError("Reactive feeder supply requires measured fleet lifecycle counts")
        counts = {"initial_pool_size": initial, "created_vehicle_count": 0,
                  "total_registered_vehicle_count": initial, "active_vehicle_count": initial,
                  "retired_vehicle_count": 0, "peak_active_vehicle_count": initial}
    else:
        counts = {key: _number(micro[key], key, nonnegative=True, integer=True) for key in fields}
        if (counts["initial_pool_size"] != initial or
                counts["total_registered_vehicle_count"] != initial + counts["created_vehicle_count"] or
                counts["active_vehicle_count"] + counts["retired_vehicle_count"] != counts["total_registered_vehicle_count"] or
                not counts["active_vehicle_count"] <= counts["peak_active_vehicle_count"] <= counts["total_registered_vehicle_count"]):
            raise ValueError("Native fleet lifecycle counts do not reconcile with the initial pool")
        if policy == "shared" and (counts["created_vehicle_count"] or counts["retired_vehicle_count"]):
            raise ValueError("Shared-pool trials cannot claim additional or retired feeder taxis")
    return {**counts, "feeder_fleet_policy": policy, "fleet_counts_inferred": inferred,
            "feeder_reuse_radius_miles": strategy["feeder_reuse_radius_miles"],
            "feeder_reuse_radius_inferred": policy == "reactive_bus_stop" and
                "feeder_reuse_radius_miles" not in result["configuration"]["service_strategy"],
            "feeder_reuse_distance_definition": "Current vehicle-to-pickup projected straight-line distance" if policy == "reactive_bus_stop" else "not_applicable",
            "unlimited_additional_feeders": policy == "reactive_bus_stop",
            "feeder_lifecycle": "park_and_reuse" if policy == "reactive_bus_stop" else "shared_pool"}


def _demand_identity(journeys):
    fields = []
    for journey in journeys:
        requested = _number(journey.get("requested_seconds"), "Original requested time", nonnegative=True)
        passengers = _number(journey.get("passengers"), "Original passenger count", nonnegative=True, integer=True)
        if not passengers or not isinstance(journey.get("origin"), str) or not isinstance(journey.get("destination"), str):
            raise ValueError("Original journey OD/passenger fields are missing")
        fields.append([requested, journey["origin"], journey["destination"], passengers])
    # Preserve duplicate requests; only order is irrelevant to the comparison.
    fields.sort()
    return hashlib.sha256(json.dumps(fields, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def validate_native_result(result, expected_mode):
    if result.get("mode") != "live" or result.get("native_version") != 1:
        raise ValueError("Comparison requires measured native runs, not preview or unknown native results")
    recorded_configuration = result.get("configuration") or {}
    configuration = configuration_with_supply(recorded_configuration)
    if any(key not in configuration for key in LEGACY_COMMON_FIELDS):
        raise ValueError("Trial is missing common configuration fields")
    if configuration["bus_supply_mode"] not in {"gtfs_native", "observed_replay"}:
        raise ValueError("Unknown recorded bus supply mode")
    if configuration["bus_supply_mode"] == "observed_replay":
        if any(key not in recorded_configuration for key in LEGACY_SUPPLY_SETTINGS):
            raise ValueError("Observed replay requires explicit bus supply settings")
        if configuration["gps_gap_policy"] not in {"timetable", "unavailable"}:
            raise ValueError("Observed replay has an invalid GPS gap policy")
    elif configuration["gps_gap_policy"] != "not_applicable":
        raise ValueError("Physical GTFS runs cannot claim a GPS gap policy")
    strategy = _recorded_strategy(configuration.get("service_strategy") or {})
    if strategy["mode"] != expected_mode:
        raise ValueError(f"Expected {expected_mode} trial settings")
    if _recorded_strategy(result.get("service_strategy") or {}) != strategy:
        raise ValueError("Reported and configured service strategies differ")
    hashes = result.get("source_hashes") or {}
    if any(not isinstance(hashes.get(key), str) or not hashes[key] for key in SOURCE_FIELDS):
        raise ValueError("Trial is missing required source/native fingerprints")
    if configuration["bus_supply_mode"] == "observed_replay" and any(
            not isinstance(hashes.get(key), str) or not hashes[key]
            for key in ("observed_bus", "observed_bus_analysis")):
        raise ValueError("Observed replay is missing GPS source/analysis fingerprints")
    duration = _number(configuration["duration_seconds"], "Duration", nonnegative=True)
    step_size = _number(configuration["step_size"], "Simulation step size", nonnegative=True)
    elapsed = _number(result.get("elapsed_seconds"), "Elapsed time", nonnegative=True)
    if not result.get("at_horizon") or duration <= 0 or step_size <= 0 or abs(elapsed - duration) > step_size + 1e-6:
        raise ValueError("Both trials must finish the same requested finite horizon")
    micro = result.get("microtransit") or {}
    report = result.get("journeys") or {}
    if micro.get("available") is not True or report.get("available") is not True:
        raise ValueError("Native vehicle and end-to-end journey measurements must be available")
    if report.get("strategy") != expected_mode:
        raise ValueError("Journey report is for a different service strategy")
    for field in ("connection_selection", "max_bus_wait_seconds", "feeder_fleet_policy"):
        if field in report and report[field] != strategy[field]:
            raise ValueError(f"Reported and configured {field} differ")
    if (expected_mode == "intermodal" and strategy["feeder_fleet_policy"] == "reactive_bus_stop"
            and "feeder_reuse_radius_miles" in report
            and parse_feeder_reuse_radius(report["feeder_reuse_radius_miles"]) != strategy["feeder_reuse_radius_miles"]):
        raise ValueError("Reported and configured feeder_reuse_radius_miles differ")
    original = report.get("journeys")
    if not isinstance(original, list):
        raise ValueError("Original journey records are required to verify paired demand")
    identity = _demand_identity(original)
    generated_requests = _number(report.get("generated_requests"), "Generated requests", nonnegative=True, integer=True)
    generated = _number(report.get("generated_passengers"), "Generated passengers", nonnegative=True, integer=True)
    completed = [journey for journey in original if journey.get("stage") == "completed"]
    served = _number(report.get("served_passengers"), "Served original passengers", nonnegative=True, integer=True)
    if len(original) != generated_requests or sum(journey["passengers"] for journey in original) != generated:
        raise ValueError("Original journey counts do not reconcile with generated demand")
    if len(completed) != report.get("completed_requests") or sum(journey["passengers"] for journey in completed) != served:
        raise ValueError("Served passengers must count completed original journeys, not taxi legs")
    if report.get("incomplete_requests") != generated_requests - len(completed):
        raise ValueError("Incomplete journeys are not reconciled")
    service = _number(report.get("service_rate_percent"), "Service rate", nullable=generated == 0)
    if generated and abs(service - 100 * served / generated) > 1e-6:
        raise ValueError("Service rate must use original generated passengers")
    for key, _, _, owner, _ in METRICS:
        value = (micro if owner == "microtransit" else report).get(key)
        _number(value, key, nullable=key in {"average_waiting_time_seconds", "average_journey_time_seconds"} and not served,
                nonnegative=key != "total_energy_kwh")
    if micro["total_deadhead_mileage_miles"] > micro["total_vehicle_mileage_miles"] + 1e-6:
        raise ValueError("Deadhead mileage cannot exceed total mileage")
    recorded_feeder_distance_ratio(result)
    fleet_measurements(result)
    return identity


def build_comparison(baseline, intermodal):
    """Validate actual paired trials, then produce an aggregate portable report."""
    identities = [validate_native_result(baseline, "door_to_door"), validate_native_result(intermodal, "intermodal")]
    baseline_configuration = configuration_with_supply(baseline["configuration"])
    intermodal_configuration = configuration_with_supply(intermodal["configuration"])
    common = {key: baseline_configuration[key] for key in COMMON_FIELDS}
    if common != {key: intermodal_configuration[key] for key in COMMON_FIELDS}:
        raise ValueError("Paired trials differ in initial fleet, demand, seed, horizon or control settings")
    if baseline["source_hashes"] != intermodal["source_hashes"]:
        raise ValueError("Paired trials have different source/native fingerprints")
    if identities[0] != identities[1]:
        raise ValueError("Paired trials did not receive identical original demand")
    rows = []
    for key, label, unit, owner, scale in METRICS:
        before = baseline[owner][key]
        after = intermodal[owner][key]
        before = before * scale if before is not None else None
        after = after * scale if after is not None else None
        difference = after - before if after is not None and before is not None else None
        rows.append({"metric": key, "label": label, "unit": unit, "baseline": before, "intermodal": after,
                     "difference": difference, "difference_unit": "percentage points" if unit == "%" else unit,
                     "percent_change": 100 * difference / abs(before) if difference is not None and before else None})
    fleets = {"baseline": fleet_measurements(baseline), "intermodal": fleet_measurements(intermodal)}
    for key, label in FLEET_METRICS:
        before, after = fleets["baseline"][key], fleets["intermodal"][key]
        difference = after - before
        rows.append({"metric": key, "label": label, "unit": "vehicles", "baseline": before, "intermodal": after,
                     "difference": difference, "difference_unit": "vehicles",
                     "percent_change": 100 * difference / before if before else None})
    outcomes = {}
    for name, trial in (("baseline", baseline), ("intermodal", intermodal)):
        report = trial["journeys"]
        total = report["generated_requests"]
        outcomes[name] = {key: report[key] for key in (
            "generated_requests", "generated_passengers", "completed_requests", "served_passengers",
            "planned_intermodal_requests", "completed_intermodal_requests", "direct_fallback_requests",
            "recovery_requests", "abandoned_requests", "incomplete_requests", "stage_counts")}
        outcomes[name].update(
            **fleets[name],
            abandoned_requests_by_leg=dict(Counter(
                (journey.get("legs") or [{}])[-1].get("kind", "unknown")
                for journey in report["journeys"] if journey["stage"] == "abandoned")),
            planned_intermodal_request_percent=100 * report["planned_intermodal_requests"] / total if total else None,
            direct_fallback_request_percent=100 * report["direct_fallback_requests"] / total if total else None,
            recovery_request_percent=100 * report["recovery_requests"] / total if total else None,
            wall_seconds=trial.get("wall_seconds"))
    observed = common["bus_supply_mode"] == "observed_replay"
    savings_required = intermodal["journeys"].get("microtransit_mileage_reduction_required")
    feeder_ratio = recorded_feeder_distance_ratio(intermodal)
    feeder_ratio_inferred = feeder_ratio is not None and all(
        "feeder_distance_ratio_limit" not in source for source in (
            intermodal["service_strategy"], intermodal["configuration"]["service_strategy"], intermodal["journeys"]))
    feeder_inequality = None if feeder_ratio is None else (
        "planned first-mile + last-mile microtransit distance < direct microtransit distance" if feeder_ratio == 1
        else f"planned first-mile + last-mile microtransit distance < {feeder_ratio:g} * direct microtransit distance")
    reactive = fleets["intermodal"]["unlimited_additional_feeders"]
    reuse_radius = fleets["intermodal"]["feeder_reuse_radius_miles"]
    reuse_rule = ("an idle feeder is reused without a distance limit" if reuse_radius is None else
                  f"an idle feeder is reused only within {reuse_radius:g} miles of pickup, measured from its current projected position by straight-line distance")
    supply_description = (
        f"Both scenarios start with the same reusable taxi pool. Connecting service additionally uses an initially empty elastic feeder pool: {reuse_rule}; otherwise a taxi is created at a bus stop selected by native pickup-route distance. Feeders park after dropoff and remain reusable. There is no fixed feeder-fleet limit; this compares different supply policies."
        if reactive else "Both scenarios use the same fixed reusable taxi pool; feeder legs compete with direct trips for that pool.")
    return {"schema_version": 1, "kind": KIND, "status": "completed_native_comparison",
            "created_at_utc": datetime.now(timezone.utc).isoformat(), "common_settings": common,
            "strategies": {"baseline": baseline["service_strategy"], "intermodal": intermodal["service_strategy"]},
            "source_hashes": dict(baseline["source_hashes"]), "original_demand_sha256": identities[0],
            "bus_supply": {key: common[key] for key in LEGACY_SUPPLY_SETTINGS},
            "fleet_supply": {"same_supply_policy": not reactive, "baseline": fleets["baseline"],
                             "intermodal": fleets["intermodal"], "description": supply_description},
            "connection_policy": {"requires_microtransit_mileage_reduction": savings_required,
                "feeder_fleet_policy": fleets["intermodal"]["feeder_fleet_policy"],
                "feeder_lifecycle": fleets["intermodal"]["feeder_lifecycle"],
                "feeder_reuse_radius_miles": reuse_radius,
                "feeder_reuse_radius_inferred": fleets["intermodal"]["feeder_reuse_radius_inferred"],
                "feeder_reuse_distance_definition": fleets["intermodal"]["feeder_reuse_distance_definition"],
                "unlimited_additional_feeders": reactive,
                "feeder_fleet_policy_inferred": "feeder_fleet_policy" not in intermodal["service_strategy"],
                "connection_selection": _recorded_strategy(intermodal["service_strategy"])["connection_selection"],
                "max_bus_wait_seconds": _recorded_strategy(intermodal["service_strategy"])["max_bus_wait_seconds"],
                "feeder_distance_ratio_limit": feeder_ratio,
                "feeder_distance_ratio_inferred": feeder_ratio_inferred,
                "inequality": feeder_inequality,
                "bus_mileage_in_savings": False,
                "total_path_detour_limit": intermodal["service_strategy"]["detour_ratio_limit"]},
            "legacy_supply_metadata_inferred": any(key not in trial["configuration"]
                for trial in (baseline, intermodal) for key in LEGACY_SUPPLY_SETTINGS),
            "metrics": rows, "outcomes": outcomes,
            "findings": [f"Connecting service: {outcomes['intermodal']['abandoned_requests_by_leg'].get('bus', 0)} bus-wait abandonments; {outcomes['intermodal']['recovery_requests']} recovery taxi requests after access."],
            "definitions": {"difference": "Intermodal minus door-to-door baseline; negative is lower, not necessarily better.",
                            "vehicle_scope": ("Six-seat microtransit taxis only; both scenarios receive the same exogenous observed bus replay and labeled gap policy. Bus energy/charging are not modeled."
                                              if observed else "Six-seat microtransit taxis only; fixed-route buses receive the same timetable input in both cases and their mileage/energy are excluded."),
                            "passenger_scope": "Original passengers reaching final destinations; feeder and bus legs are not additional passengers.",
                            "fleet_supply": supply_description,
                            "microtransit_mileage_reduction": (f"Planned first-mile plus last-mile microtransit distance must be strictly below alpha times direct road distance (alpha = {feeder_ratio:g}). Fixed bus mileage is excluded from this test. Pickup deadheading, charging and actual taxi routing remain measured fleet costs, not a guaranteed saving."
                                if savings_required is True else "A microtransit-mileage saving requirement was not recorded in these historical results."),
                            "waiting": "Passenger-weighted sum of all waits for completed journeys, including transfer buffers/controller delay; unfinished journeys are not assigned zero wait.",
                            "detour": ("Planned access/egress road distance plus the chosen run's bus-polyline distance (observed GPS or labeled GTFS-shape fallback), divided by direct road distance; estimates do not guarantee realized detour."
                                       if observed else "Planned directed-road (first mile + along-line bus + last mile) distance divided by direct road distance."),
                            "horizon": "Finite requested study horizon with no automatic clearance period. Incomplete and abandoned journeys stay in the service-rate denominator.",
                            "pairing": "Same original demand, simulator/demand seeds, timetable, initial taxi pool/placement and dispatch cadence; service strategy and its explicitly reported feeder supply policy may differ."},
            "limitations": (["Reactive feeders have no fixed fleet limit and remain reusable after dropoff; service gains cannot be attributed to routing alone or interpreted as an equal-fleet comparison."] if reactive else []) +
                           ["One paired seed is a scenario comparison, not statistical evidence of superiority or calibration.",
                            "Travel-distance eligibility and scheduled times are predictions; native lifecycle journals determine actual transfers and final service.",
                            "The distance-ratio limit constrains planned paths. Realized driving distance can exceed it when native routing selects different roads.",
                            ("Bus positions are exogenous observed replay; bus congestion, charging and energy are not simulated. GPS stop-event estimates and labeled timetable fallback remain explicit supply assumptions."
                             if observed else "Native bus charging, traffic and finite vehicle availability can delay or prevent scheduled service. Imported timetables do not guarantee realized bus availability."),
                            "Differences in wait/journey time condition on completed journeys and must be read alongside service rate and incomplete counts."]}


def _expected_settings(context, *, taxi_count, max_wait_seconds, simulation_seed, demand_seed,
                       dispatch_interval_seconds, demand_multiplier):
    metadata = context["bundle"]["metadata"]
    from .experiment import bus_supply_settings
    return {"taxi_count": taxi_count, "max_wait_seconds": float(max_wait_seconds), "simulation_seed": simulation_seed,
            "demand_seed": demand_seed, "dispatch_interval_seconds": dispatch_interval_seconds,
            "demand_multiplier": demand_multiplier, "duration_seconds": metadata["duration_seconds"],
            "service_date": metadata["service_date"], "start_time": metadata["start_time"],
            "step_size": context["template_service"].step_size, "microtransit_capacity": 6,
            "fleet_placement_policy": context.get("fleet_placement_policy", "annual_origin_weighted"),
            "dispatch_policy": "oldest_request_nearest_available", "reservation_lookahead_seconds": 0,
            **bus_supply_settings(metadata)}


def run_comparison(context, *, output_dir, taxi_count=20, max_wait_seconds=1800, simulation_seed=42,
                   demand_seed=42, dispatch_interval_seconds=30, demand_multiplier=1,
                   intermodal_settings=None, resume=False, runner=None):
    if context.get("preview"):
        raise ValueError("A measured comparison cannot run in preview mode")
    from .experiment import run_trial, _write_json
    runner = runner or run_trial
    output = Path(output_dir)
    if output.exists() and any(output.iterdir()) and not resume:
        raise ValueError("Comparison output is not empty; choose a new directory or explicitly --resume completed matching runs")
    output.mkdir(parents=True, exist_ok=True)
    settings = _expected_settings(context, taxi_count=taxi_count, max_wait_seconds=max_wait_seconds,
                                  simulation_seed=simulation_seed, demand_seed=demand_seed,
                                  dispatch_interval_seconds=dispatch_interval_seconds, demand_multiplier=demand_multiplier)
    variants = {"baseline": validate_strategy({"mode": "door_to_door"}),
                "intermodal": validate_strategy({**(intermodal_settings or {}), "mode": "intermodal"})}
    trials = {}
    for name, strategy in variants.items():
        directory = output / name
        metrics_path = directory / "metrics.json"
        if metrics_path.is_file() and resume:
            result = json.loads(metrics_path.read_text(encoding="utf-8"))
            validate_native_result(result, strategy["mode"])
            if result["source_hashes"] != context["source_hashes"]:
                raise ValueError(f"Cannot resume {name}: source/native fingerprints changed")
            recorded_settings = configuration_with_supply(result["configuration"])
            recorded_settings["service_strategy"] = _recorded_strategy(recorded_settings.get("service_strategy") or {})
            if recorded_settings != configuration_with_supply({**settings, "service_strategy": _recorded_strategy(strategy)}):
                raise ValueError(f"Cannot resume {name}: requested settings differ")
            print(f"{name}: reusing completed, matching native run", flush=True)
        else:
            if directory.exists() and any(directory.iterdir()):
                raise ValueError(f"Cannot overwrite an incomplete or unverified trial: {directory}; choose a fresh output directory")
            result = runner(context, output_dir=directory, taxi_count=taxi_count, max_wait_seconds=max_wait_seconds,
                            simulation_seed=simulation_seed, demand_seed=demand_seed,
                            dispatch_interval_seconds=dispatch_interval_seconds, demand_multiplier=demand_multiplier,
                            reservation_lookahead_seconds=0, service_strategy=strategy)
        trials[name] = result
    comparison = build_comparison(trials["baseline"], trials["intermodal"])
    _write_json(output / "comparison.json", comparison)
    with (output / "comparison.csv").open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(comparison["metrics"][0]))
        writer.writeheader()
        writer.writerows(comparison["metrics"])
    print(json.dumps({"comparison": str(output / "comparison.json"), "outcomes": comparison["outcomes"]}), flush=True)
    return comparison


def main(argv=None):
    from .experiment import DEFAULT_CONFIG, prepare_context
    parser = argparse.ArgumentParser(description=__doc__)
    period = parser.add_mutually_exclusive_group()
    period.add_argument("--days", type=float, default=7)
    period.add_argument("--duration-hours", type=float)
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    parser.add_argument("--transit-data", type=Path)
    parser.add_argument("--service-date", help="Default: recommended observed GPS date; explicit historical dates preserve GTFS behavior")
    parser.add_argument("--bus-supply", choices=("auto", "observed", "gtfs"), default="auto")
    parser.add_argument("--gps-gap-policy", choices=("timetable", "unavailable"), default="timetable")
    parser.add_argument("--bus-gps-path", type=Path)
    parser.add_argument("--start-time", default="00:00:00")
    parser.add_argument("--detour-ratio", type=float, default=1.5)
    parser.add_argument("--feeder-distance-ratio", type=float, default=0.5,
                        help="Alpha: first-mile + last-mile distance must be below alpha * direct distance (0-1; default 0.5)")
    parser.add_argument("--feeder-fleet-policy", choices=("reactive_bus_stop", "shared"), default="reactive_bus_stop",
                        help="Reactive: reuse nearby idle feeders or create one at a bus stop, then park/reuse; no fixed feeder limit. Shared reproduces the historical fixed-pool policy.")
    parser.add_argument("--feeder-reuse-radius-miles", type=parse_feeder_reuse_radius, default=5.0,
                        help="Reuse an idle feeder within this current-position straight-line radius (0-100 miles; default 5); unlimited reproduces the earlier unrestricted policy")
    parser.add_argument("--taxi-count", type=int, default=20, help="Initial reusable taxi pool in both scenarios; excludes additional reactive feeders")
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--demand-seed", type=int)
    parser.add_argument("--demand-multiplier", type=float, default=1)
    parser.add_argument("--dispatch-interval-seconds", type=float, default=30)
    parser.add_argument("--max-wait-seconds", type=float, default=1800)
    parser.add_argument("--max-bus-wait-seconds", type=float, default=None,
                        help="Optional finite bus-wait cap; default waits for the next qualifying departure without a time cap")
    parser.add_argument("--connection-selection", choices=("distance_only", "timetable_feasible"), default="distance_only",
                        help="Initial stop-pair policy; timetable_feasible preserves the historical departure filter")
    parser.add_argument("--transfer-buffer-seconds", type=float, default=60)
    parser.add_argument("--access-speed-mps", type=float, default=8.33)
    parser.add_argument("--output", type=Path, default=Path("output") / ("transit-comparison-" + datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")))
    parser.add_argument("--resume", action="store_true", help="Reuse only completed runs with matching settings and fingerprints")
    args = parser.parse_args(argv)
    duration = args.duration_hours * 3600 if args.duration_hours is not None else args.days * 86400
    if not math.isfinite(duration) or not 0 < duration <= 31 * 86400:
        parser.error("Study duration must be positive and at most 31 days")
    if not math.isfinite(args.feeder_distance_ratio) or not 0 <= args.feeder_distance_ratio <= 1:
        parser.error("--feeder-distance-ratio must be between 0 and 1")
    strategy = validate_strategy({"mode": "intermodal", "detour_ratio_limit": args.detour_ratio,
                                  "feeder_fleet_policy": args.feeder_fleet_policy,
                                  "feeder_reuse_radius_miles": args.feeder_reuse_radius_miles,
                                  "connection_selection": args.connection_selection,
                                  "feeder_distance_ratio_limit": args.feeder_distance_ratio,
                                  "transfer_buffer_seconds": args.transfer_buffer_seconds,
                                  "max_bus_wait_seconds": args.max_bus_wait_seconds, "access_speed_mps": args.access_speed_mps})
    context = prepare_context(args.config, data_root=args.transit_data, service_date=args.service_date,
                              start_time=args.start_time, duration_seconds=duration, preview=False,
                              bus_supply=args.bus_supply, gps_gap_policy=args.gps_gap_policy,
                              bus_gps_path=args.bus_gps_path)
    run_comparison(context, output_dir=args.output, taxi_count=args.taxi_count, max_wait_seconds=args.max_wait_seconds,
                   simulation_seed=args.seed, demand_seed=args.seed if args.demand_seed is None else args.demand_seed,
                   dispatch_interval_seconds=args.dispatch_interval_seconds, demand_multiplier=args.demand_multiplier,
                   intermodal_settings=strategy, resume=args.resume)


if __name__ == "__main__":
    main()
