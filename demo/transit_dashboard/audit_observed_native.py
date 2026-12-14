"""Recheck saved observed-bus native evidence without starting a simulator."""
from __future__ import annotations

import argparse
import bisect
import hashlib
import json
import math
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def require(condition, message):
    if not condition:
        raise ValueError(message)


def audit(directory, final_cache=None, taxi_audit=None):
    directory = Path(directory).resolve()
    def read(name):
        return json.loads((directory / name).read_text(encoding="utf-8"))
    evidence = read("validation.json")
    runs = {row["sourceRunId"]: row for row in read("native_run_contract.json")}
    buses, taxis = read("native_bus_journals.json"), read("native_taxi_metrics.json")
    configuration, result = read("trial/configuration.json"), read("trial/metrics.json")
    require(not evidence["violations"], "Live validation recorded violations")
    require(evidence["source_hashes"] == configuration["source_hashes"] == result["source_hashes"],
            "Run provenance does not agree across artifacts")
    require(evidence["native_patch"] == configuration["native_runtime"], "Native runtime provenance differs")
    require(len(runs) == evidence["uploaded_runs"], "Uploaded source runs differ")
    require(len({bus["observedService"]["sourceVehicleId"] for bus in buses}) == len(buses),
            "Source vehicles do not have unique native identities")
    boardings = completed = 0
    for bus in buses:
        meta = bus["observedService"]
        require(bus["onRoad"] is False and meta["energyMode"] == "not_modeled",
                "Observed bus entered physical road or energy modeling")
        require(all(bus.get(key) is None for key in ("battery", "energyConsumed", "totalEnergyConsumed")),
                "Observed bus contains an invented energy value")
        require(evidence["source_vehicle_native_ids"][meta["sourceVehicleId"]] == bus["busId"],
                "Source/native vehicle identity changed")
        for leg in bus["transitMetrics"]["pickupSamples"]:
            run = runs[leg["observedRunId"]]
            origin, destination = (run["stopZoneIds"].index(leg[key])
                                   for key in ("originZoneId", "destinationZoneId"))
            require(meta["sourceVehicleId"] == run["sourceVehicleId"] and leg["routeName"] == run["routeName"],
                    "Boarded vehicle or route differs from the source run")
            require(origin < destination and run["arrivalTicks"][origin] <= leg["pickupTick"] <= run["departureTicks"][origin],
                    f"Pickup outside the supported stop window: {leg['requestId']}")
            boardings += 1
            if leg["completionTick"] is not None:
                require(leg["completionTick"] == run["arrivalTicks"][destination],
                        f"Native alighting differs from observed stop arrival: {leg['requestId']}")
                completed += 1
    completed_runs = sum(bus["observedService"]["completedRuns"] for bus in buses)
    require(completed_runs == len(runs), "Not every bounded source run completed")
    require(boardings == evidence["native_pickups"] and completed == evidence["native_completed_bus_legs"],
            "Native lifecycle counts differ from the live check")
    for sample in evidence["sample_poses"]:
        points = runs[sample["source_run_id"]]["trajectory"]
        index = min(len(points) - 2, max(0, bisect.bisect_right([row[0] for row in points], sample["tick"]) - 1))
        a, b = points[index:index + 2]
        fraction = (sample["tick"] - a[0]) / (b[0] - a[0])
        expected = [a[k] + fraction * (b[k] - a[k]) for k in (1, 2)]
        require(0 <= fraction <= 1 and math.dist([sample["x"], sample["y"]], expected) < 3,
                "Saved pose does not agree with bounded interpolation")
    require(all(taxi.get("idlePolicy") == "park_when_unassigned" for taxi in taxis),
            "One or more microtransit taxis lacks the explicit idle policy")
    files = ["validation.json", "native_run_contract.json", "native_bus_journals.json",
             "native_taxi_metrics.json", "trial/configuration.json", "trial/metrics.json", "trial/native_run.json"]
    summary = {"schema_version": 1, "kind": "observed_bus_native_validation", "status": "passed",
        "period": evidence["period"], "wall_seconds_including_startup_and_deployment": result["wall_seconds"],
        "native_runtime_used_for_live_run": evidence["native_patch"], "source_hashes_used_for_live_run": evidence["source_hashes"],
        "live_validator_script_sha256": evidence["script_sha256"],
        "read_only_auditor_sha256": digest(__file__),
        "bus_supply": {"source_vehicles": len(buses), "uploaded_runs": len(runs), "completed_runs": completed_runs,
            "native_pickups": boardings, "native_completed_bus_legs": completed,
            "snapshot_count": evidence["snapshot_count"], "active_position_checks": evidence["active_position_checks"],
            "max_position_error_m": evidence["max_position_error_m"], "retained_pose_samples_rechecked": len(evidence["sample_poses"]),
            "moving_source_vehicles": len(evidence["moving_source_vehicles"]),
            "energy_mode": "not_modeled", "all_queried_buses_off_road": True},
        "journeys": {key: result["journeys"][key] for key in ("generated_requests", "generated_passengers",
            "completed_requests", "served_passengers", "completed_intermodal_requests", "incomplete_requests")},
        "microtransit_idle": {"fleet_size": len(taxis), "all_idle_policy": "park_when_unassigned",
            "parked_at_horizon": sum(taxi.get("idleParked") is True for taxi in taxis)},
        "artifacts": [{"path": str((directory / name).relative_to(ROOT)).replace("\\", "/"),
                       "sha256": digest(directory / name)} for name in files],
        "scope": "Four-hour integration and lifecycle validation; not a full-week policy comparison or historical demand/supply reconstruction."}
    if taxi_audit:
        summary["microtransit_mileage_audit"] = {"path": str(taxi_audit), "sha256": digest(taxi_audit),
            "evidence": json.loads(Path(taxi_audit).read_text(encoding="utf-8"))}
    if final_cache:
        path = Path(final_cache) / "manifest.json"
        manifest = json.loads(path.read_text(encoding="utf-8"))
        require(manifest["verified_observed_bus_version"] == manifest["verified_idle_parking_version"] == 1,
                "Later runtime lacks observed/parking native proof")
        summary["later_runtime_native_probe"] = {"patch_sha256": manifest["patch_sha256"],
            "manifest_sha256": digest(path), "image_id": manifest["image_id"], "class_count": len(manifest["classes"]),
            "verified_observed_bus_version": 1, "verified_idle_parking_version": 1,
            "change_after_live_run": "Reject unsupported assignRequestToBus for observed buses before altering the pending queue; this API was not used in the live validation. No live results are relabeled with this later fingerprint."}
    return summary


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run", type=Path, required=True)
    parser.add_argument("--final-cache", type=Path)
    parser.add_argument("--taxi-audit", type=Path)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args(argv)
    summary = audit(args.run, args.final_cache, args.taxi_audit)
    text = json.dumps(summary, indent=2, allow_nan=False) + "\n"
    if args.output:
        args.output.write_text(text, encoding="utf-8")
        print(f"Verified observed native evidence: {args.output}")
    else:
        print(text, end="")


if __name__ == "__main__":
    main()
