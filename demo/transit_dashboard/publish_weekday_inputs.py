"""Publish the audited weekday input package independently of fitted policy.

The ordinary baseline remains untouched. Model bytes are copied unchanged;
the five-day GPS bundle receives only a portable relative GTFS reference.
No weekday_scenario.json is written by this preparation step.
"""
from __future__ import annotations

import argparse
from collections import Counter
from datetime import datetime, time
from functools import lru_cache
import gzip
import hashlib
import json
from pathlib import Path
import shutil
import zipfile
from zoneinfo import ZoneInfo

from .annual_demand import load_annual_model
from .observed_baseline import read_observed_service, _clip_run, stop_aliases
from .prepare_calibration_targets import DEFAULT_NETWORK, network_mapper
from .weekday_bus_supply import DEFAULT_MAPPING

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
DEFAULT_SOURCE = ROOT / "output/transit_weekday_calibration_20261206"
DEFAULT_OUTPUT = HERE / "baseline_data/weekday"
MODEL_FILES = {
    "all_year": ("data_audit.demand_model.json", "all_attempts.json"),
    "train": ("data_audit.demand_model.train.json", "all_attempts.train.json"),
    "holdout": ("data_audit.demand_model.holdout.json", "all_attempts.holdout.json"),
}


def sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def write_json(path, value):
    Path(path).write_text(json.dumps(value, indent=2, allow_nan=False) + "\n", encoding="utf-8")


def validate_inputs(output, network):
    output, network = Path(output), Path(network)
    audit = json.loads((output / "data_audit.json").read_text(encoding="utf-8"))
    mapper = lru_cache(None)(network_mapper(network))
    models = {}
    for key, (_, filename) in MODEL_FILES.items():
        model_file = output / filename
        source = json.loads(model_file.read_text(encoding="utf-8"))
        training_days = [source["days"][i]["date"] for i in source["training_day_indices"]]
        if any(datetime.fromisoformat(day).weekday() >= 5 for day in training_days):
            raise ValueError(f"Weekend records entered the {key} training cohort")
        expected = audit["mapped_six_seat"] if key == "all_year" else audit["retrospective_split"][key]
        mapped = load_annual_model(model_file, mapper)["audit"]
        if mapped["retained_requests"] != expected["requests"] or mapped["retained_passengers"] != expected["passengers_with_valid_party_size"]:
            raise ValueError(f"Mapped {key} cohort no longer reconciles with the audited source")
        models[key] = {"retained_requests": mapped["retained_requests"],
                       "retained_passengers": mapped["retained_passengers"],
                       "training_days": len(training_days),
                       "first_training_date": min(training_days), "last_training_date": max(training_days),
                       "weekend_training_dates": 0,
                       "weekday_mean_requests": [p["empirical_mean_requests_per_day"] for p in mapped["weekday_profiles"][:5]]}
    gps_file = output / "observed_service.json.gz"
    gps = read_observed_service(gps_file, network)
    if gps["gtfs_file"] != "../bus_gps/gtfs_2025.zip":
        raise ValueError("Published GPS GTFS reference must be portable")
    archive = (output / gps["gtfs_file"]).resolve()
    with zipfile.ZipFile(archive) as stream:
        if not {"routes.txt", "trips.txt", "stops.txt", "stop_times.txt"} <= set(stream.namelist()):
            raise ValueError("The existing relative GTFS dependency is incomplete")
    daily = gps["summary"]["daily"]
    if [row["date"] for row in daily] != sorted(DEFAULT_MAPPING):
        raise ValueError("Published bus supply must contain exactly the five mapped weekdays")
    if {run["service_date"] for run in gps["runs"]} != set(DEFAULT_MAPPING):
        raise ValueError("Published bus runs contain missing days or dates outside Monday-Friday")
    for day in daily:
        if day["source_date"] != DEFAULT_MAPPING[day["date"]]:
            raise ValueError("Published daily GPS source provenance changed")
    for run in gps["runs"]:
        if run["source_service_date"] != DEFAULT_MAPPING[run["service_date"]]:
            raise ValueError("Published run source date changed")
        if run["id"] != run["original_bundle_run_id"]:
            raise ValueError("Published GPS run identity changed")
        if run["first_epoch"] - run["source_first_epoch"] != run["simulation_epoch_shift_seconds"]:
            raise ValueError("Published GPS run epoch shift changed")
    monday = next(run for run in gps["runs"] if run["service_date"] == "2025-02-17")
    patterns = {pattern["id"]: pattern for pattern in gps["patterns"]}
    stops = {stop["id"]: stop for stop in gps["stops"]}
    aliases, _ = stop_aliases(patterns[monday["pattern_id"]], stops)
    epoch = datetime.combine(datetime.fromisoformat("2025-02-17").date(), time(), ZoneInfo(gps["timezone"])).timestamp()
    prepared = _clip_run(monday, epoch, epoch + 432000, aliases)
    if prepared["source_service_date"] != "2025-02-24" or prepared["source_run_id"] != monday["id"]:
        raise ValueError("Native bus preparation lost real Monday source provenance")
    return {"status": "passed", "models": models,
            "bus": {"run_count": len(gps["runs"]),
                    "vehicle_count": len({run["source_vehicle_id"] for run in gps["runs"]}),
                    "runs_by_simulation_date": dict(sorted(Counter(run["service_date"] for run in gps["runs"]).items())),
                    "monday_source_date": prepared["source_service_date"],
                    "monday_epoch_shift_seconds": monday["simulation_epoch_shift_seconds"],
                    "gtfs_relative_path": gps["gtfs_file"], "gtfs_sha256": sha256(archive)},
            "network_sha256": sha256(network)}


def publish(source=DEFAULT_SOURCE, output=DEFAULT_OUTPUT, network=DEFAULT_NETWORK):
    source, output, network = Path(source), Path(output), Path(network)
    if output.resolve() == HERE.joinpath("baseline_data").resolve():
        raise ValueError("Publish into the dedicated weekday subdirectory, not the ordinary baseline root")
    audit = json.loads((source / "data_audit.json").read_text(encoding="utf-8"))
    output.mkdir(parents=True, exist_ok=True)
    inputs = {}
    for key, (original, filename) in MODEL_FILES.items():
        src, destination = source / original, output / filename
        expected = audit["demand_model"] if key == "all_year" else audit["demand_model_subsets"][key]
        if sha256(src) != expected["sha256"]:
            raise ValueError(f"Source {key} model differs from the audited fingerprint")
        shutil.copyfile(src, destination)
        inputs[key] = {"path": filename, "sha256": sha256(destination), "source_path": str(src)}
    gps_source = source / "weekday_bus_supply.json.gz"
    gps = read_observed_service(gps_source, network)
    gps["gtfs_file"] = "../bus_gps/gtfs_2025.zip"
    payload = json.dumps(gps, separators=(",", ":"), allow_nan=False).encode()
    gps_destination = output / "observed_service.json.gz"
    gps_destination.write_bytes(gzip.compress(payload, compresslevel=9, mtime=0))
    inputs["bus_gps"] = {"path": gps_destination.name, "sha256": sha256(gps_destination),
                         "source_path": str(gps_source), "source_sha256": sha256(gps_source),
                         "publication_change": "Only gtfs_file rewritten to ../bus_gps/gtfs_2025.zip"}
    audit["demand_model"]["path"] = inputs["all_year"]["path"]
    for key in ("train", "holdout"):
        audit["demand_model_subsets"][key]["path"] = inputs[key]["path"]
    audit["publication"] = {"package": "weekday inputs", "source_audit_sha256": sha256(source / "data_audit.json"),
                            "path_resolution": "Demand model paths are relative to this audit file"}
    audit_destination = output / "data_audit.json"
    write_json(audit_destination, audit)
    inputs["audit"] = {"path": audit_destination.name, "sha256": sha256(audit_destination),
                       "source_path": str(source / "data_audit.json")}
    print("Validating published weekday models and GPS provenance", flush=True)
    validation = validate_inputs(output, network)
    inputs["gtfs"] = {"path": "../bus_gps/gtfs_2025.zip", "sha256": validation["bus"]["gtfs_sha256"]}
    manifest = {"schema_version": 1, "kind": "weekday_input_package",
                "fit_status": "inputs_only_no_fitted_policy_published",
                "inputs": inputs, "validation": validation,
                "scope": "Anonymous aggregated weekday request-attempt demand and declared observed bus weekday mapping. No original passenger IDs, addresses, individual records, or fitted behavioral claim.",
                "reproduce": "python -m demo.transit_dashboard.publish_weekday_inputs"}
    write_json(output / "inputs_manifest.json", manifest)
    print(json.dumps({"output": str(output), "inputs": inputs, "validation": validation}, indent=2))
    return manifest


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=DEFAULT_SOURCE)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--network", type=Path, default=DEFAULT_NETWORK)
    args = parser.parse_args(argv)
    publish(args.source, args.output, args.network)


if __name__ == "__main__":
    main()
