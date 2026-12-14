"""Prepare a five-weekday GPS replay with an explicit real-to-simulation mapping.

The collection starts partway through 17 February. The complete observed Monday
24 February is therefore replayed on simulated Monday 17 February; Tuesday to
Friday retain their original dates. This is a synthetic weekday sequence, not
an assertion that 24 February service actually operated on 17 February.
"""
from __future__ import annotations

import argparse
import copy
from datetime import datetime, time
import gzip
import hashlib
import json
from pathlib import Path
from zoneinfo import ZoneInfo

from .observed_baseline import read_observed_service

HERE = Path(__file__).resolve().parent
DEFAULT_SOURCE = HERE / "baseline_data/bus_gps/observed_service.json.gz"
DEFAULT_OUTPUT = HERE.parents[1] / "output/transit_weekday_calibration_20261206/weekday_bus_supply.json.gz"
DEFAULT_MAPPING = {
    "2025-02-17": "2025-02-24",
    "2025-02-18": "2025-02-18",
    "2025-02-19": "2025-02-19",
    "2025-02-20": "2025-02-20",
    "2025-02-21": "2025-02-21",
}


def _midnight(day, zone):
    return datetime.combine(datetime.fromisoformat(day).date(), time(), zone).timestamp()


def _shift_epochs(record, seconds):
    """Shift every named epoch, including uncertainty bounds, in place."""
    for key, value in record.items():
        if key.endswith("_epoch") and value is not None:
            record[key] = value + seconds


def build_bundle(source, source_path, mapping=None):
    mapping = dict(DEFAULT_MAPPING if mapping is None else mapping)
    ordered = sorted(mapping)
    if len(ordered) != 5 or [datetime.fromisoformat(d).weekday() for d in ordered] != list(range(5)):
        raise ValueError("Mapping must contain exactly one Monday-to-Friday simulation week")
    target_dates = [datetime.fromisoformat(d).date() for d in ordered]
    if (target_dates[-1] - target_dates[0]).days != 4 or len(set(mapping.values())) != 5:
        raise ValueError("Mapping requires consecutive simulation weekdays and distinct source days")
    source_path = Path(source_path).resolve()
    zone = ZoneInfo(source["timezone"])
    by_date = {day["date"]: day for day in source["summary"]["daily"]}
    shifts = {}
    for target, original in mapping.items():
        if datetime.fromisoformat(target).weekday() != datetime.fromisoformat(original).weekday():
            raise ValueError("Source and simulation day must have the same weekday")
        if by_date.get(original, {}).get("coverage_status") != "observed":
            raise ValueError(f"A complete observed source day is required: {original}")
        shifts[original] = (target, _midnight(target, zone) - _midnight(original, zone))
    result = copy.deepcopy(source)
    runs = []
    for original in source["runs"]:
        if original["service_date"] not in shifts:
            continue
        target, shift = shifts[original["service_date"]]
        run = copy.deepcopy(original)
        run["source_service_date"] = original["service_date"]
        run["original_bundle_run_id"] = original["id"]
        run["simulation_epoch_shift_seconds"] = shift
        run["source_first_epoch"] = original["first_epoch"]
        run["source_last_epoch"] = original["last_epoch"]
        # Shift only original epoch fields; source_* provenance remains original.
        for key in original:
            if key.endswith("_epoch") and original[key] is not None:
                run[key] = original[key] + shift
        run["service_date"] = target
        run["trace"] = [[row[0] + shift, *row[1:]] for row in original["trace"]]
        for event in run["stop_events"]:
            _shift_epochs(event, shift)
        runs.append(run)
    runs.sort(key=lambda run: (run["first_epoch"], run["id"]))
    if not runs:
        raise ValueError("No GPS replay runs exist on the requested source days")
    lower = _midnight(ordered[0], zone)
    upper = _midnight(ordered[-1], zone) + 86400
    if any(t < lower or t >= upper for run in runs for t, *_ in run["trace"]):
        raise ValueError("A selected trace crosses the five-weekday simulation boundary")
    result["runs"] = runs
    daily = []
    for target in ordered:
        original = mapping[target]
        _, shift = shifts[original]
        row = copy.deepcopy(by_date[original])
        _shift_epochs(row, shift)
        row.update(date=target, source_date=original,
                   source_coverage_status=by_date[original]["coverage_status"],
                   simulation_epoch_shift_seconds=shift)
        daily.append(row)
    activity = []
    for original in source["summary"].get("activity_bins", []):
        if original["date"] not in shifts:
            continue
        target, shift = shifts[original["date"]]
        row = copy.deepcopy(original)
        _shift_epochs(row, shift)
        row.update(date=target, source_date=original["date"],
                   start_local=datetime.fromtimestamp(row["start_epoch"], zone).isoformat())
        activity.append(row)
    activity.sort(key=lambda row: row["start_epoch"])
    vehicles = sorted({v for day in daily for v in day["observed_vehicle_ids"]})
    route_ids = {v for day in daily for v in day["observed_route_ids"]}
    summary = copy.deepcopy(source["summary"])
    # Whole-source quality statistics remain available with an explicit scope.
    summary.pop("quality", None)
    summary.update(daily=daily, activity_bins=activity,
                   observed_vehicle_ids=vehicles, observed_vehicle_count=len(vehicles),
                   observed_route_count=len(route_ids), replay_segment_count=len(runs),
                   replay_vehicle_count=len({run["source_vehicle_id"] for run in runs}),
                   stop_event_count=sum(len(run["stop_events"]) for run in runs),
                   replay_trace_point_count=sum(len(run["trace"]) for run in runs))
    result.update(summary=summary, default_service_date=ordered[0],
                  recommended_service_date=ordered[0], default_duration_seconds=5 * 86400,
                  first_epoch=min(day["first_gps_epoch"] for day in daily),
                  last_epoch=max(day["last_gps_epoch"] for day in daily))
    result["source_bundle_summary"] = copy.deepcopy(source["summary"])
    result["weekday_mapping"] = {
        "kind": "synthetic_weekday_sequence_from_observed_GPS",
        "mapping": [{"simulation_date": target, "source_date": mapping[target],
                     "epoch_shift_seconds": shifts[mapping[target]][1]} for target in ordered],
        "source_bundle": str(source_path),
        "source_bundle_sha256": hashlib.sha256(source_path.read_bytes()).hexdigest() if source_path.is_file() else None,
        "run_id_policy": "Original bundle run IDs and telemetry source run/vehicle/block/trip IDs are preserved unchanged.",
        "time_policy": "Local midnight epoch difference shifts traces, stop arrivals/departures and all uncertainty bounds together.",
        "coverage_policy": "Only complete observed weekdays; no weekend, partial collection day, or timetable fallback is inserted.",
    }
    # observed_baseline joins this value to the relocated bundle's parent.
    result["gtfs_file"] = str((source_path.parent / source["gtfs_file"]).resolve())
    result["limitations"] = [*source.get("limitations", []),
        "Five-day supply is a declared synthetic weekday sequence: observed Monday 2025-02-24 is mapped to simulation Monday 2025-02-17; Tuesday-Friday 2025-02-18 to 2025-02-21 retain their dates.",
        "Observed coverage does not certify uninterrupted service at every stop. Original spatial and interpolation gaps remain; no timetable supply is invented."]
    return result


def prepare(source=DEFAULT_SOURCE, output=DEFAULT_OUTPUT):
    source, output = Path(source), Path(output)
    result = build_bundle(read_observed_service(source), source)
    payload = json.dumps(result, separators=(",", ":"), allow_nan=False).encode()
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_bytes(gzip.compress(payload, compresslevel=9, mtime=0) if output.suffix == ".gz" else payload)
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=DEFAULT_SOURCE)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    args = parser.parse_args(argv)
    result = prepare(args.source, args.output)
    print(json.dumps({"output": str(args.output), "mapping": result["weekday_mapping"]["mapping"],
                      "runs": len(result["runs"]), "vehicles": result["summary"]["replay_vehicle_count"]}, indent=2))


if __name__ == "__main__":
    main()
