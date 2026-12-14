"""Recompute anonymous daily supply counts for exactly the weekday study cohort.

Run from the repository root. Raw Vehicle IDs are used only in memory; output
contains counts, dates and input hashes. This script never launches METS-R.

python -m demo.transit_dashboard.weekday_supply_review --work output/transit_weekday_calibration_20261206
"""
from __future__ import annotations
import argparse
from collections import Counter, defaultdict
import hashlib
import json
import math
from pathlib import Path
import statistics
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from openpyxl import load_workbook
from demo.transit_dashboard.weekday_calibration_data import (
    DEFAULT_DATA, DEFAULT_NETWORK, network_mapper, find_workbook, SOURCE_FIELDS,
    SHEET_NAME, _date, _seconds, normalize_request, status_group,
)


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def summarize(vehicles, dates):
    values = [len(vehicles[day]) for day in sorted(dates)]
    return {"days": len(values), "mean": statistics.mean(values), "median": statistics.median(values),
            "min": min(values), "max": max(values), "days_at_least_17": sum(n >= 17 for n in values),
            "days_at_least_19": sum(n >= 19 for n in values), "histogram": dict(sorted(Counter(values).items()))}


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--data-root", type=Path, default=DEFAULT_DATA)
    p.add_argument("--network", type=Path, default=DEFAULT_NETWORK)
    p.add_argument("--work", type=Path, default=ROOT / "output/transit_weekday_calibration_20261206")
    args = p.parse_args(argv)
    model_path = args.work / "data_audit.demand_model.json"
    audit_path = args.work / "data_audit.json"
    model, audit = [json.loads(path.read_text(encoding="utf-8")) for path in (model_path, audit_path)]
    workbook = find_workbook(args.data_root)
    assert sha(workbook) == audit["source"]["sha256"]
    assert sha(args.network) == audit["network"]["sha256"]
    mapper, mapped = network_mapper(args.network), []
    for lon, lat in model["locations"]:
        try:
            mapped.append(mapper(lon, lat))
        except (TypeError, ValueError, OverflowError):
            mapped.append(None)
    accepted = set()
    for a, b, clock, party, count in model["atoms"]:
        if party > 6 or mapped[a] is None or mapped[b] is None:
            continue
        keys = [(mapped[i]["road_id"], round(mapped[i]["x"] / 20), round(mapped[i]["y"] / 20)) for i in (a, b)]
        if keys[0] != keys[1]:
            accepted.add((*model["locations"][a], *model["locations"][b], clock, party))
    print("Reading aggregate Vehicle ID counts; no individual IDs will be exported", flush=True)
    book = load_workbook(workbook, read_only=True, data_only=True)
    rows = book[SHEET_NAME].iter_rows(values_only=True)
    header = next(rows)
    fields = list(dict.fromkeys([*SOURCE_FIELDS, "Vehicle ID"]))
    positions = {key: header.index(key) for key in fields}
    seen, dates = set(), set()
    cohorts = {key: defaultdict(set) for key in ("full_assigned", "full_completed", "mapped_assigned", "mapped_completed")}
    counts, missing = Counter(), Counter()
    try:
        for ordinal, values in enumerate(rows, 1):
            row = {key: values[index] for key, index in positions.items()}
            day, identifier = _date(row.get("Trip Date")), row.get("Trip ID")
            if day is None or day.weekday() >= 5 or identifier is None or identifier in seen:
                continue
            seen.add(identifier)
            status = status_group(row.get("Trip Status"))
            if status not in {"completed", "cancel", "no_show"}:
                continue
            date = day.isoformat()
            dates.add(date)
            vehicle = str(row.get("Vehicle ID") or "").strip()
            keys = ["full_assigned"] + (["full_completed"] if status == "completed" else [])
            request = normalize_request(row, ordinal)
            pickup = _seconds(request["pickup_time"]) if request["pickup_time"] else None
            coords = [request[key] for key in ("pickup_lon", "pickup_lat", "dropoff_lon", "dropoff_lat")]
            valid = pickup is not None and request["passengers"] is not None and all(
                x is not None and math.isfinite(x) for x in coords)
            if valid and (*[round(x, 5) for x in coords], pickup // 900, request["passengers"]) in accepted:
                keys += ["mapped_assigned"] + (["mapped_completed"] if status == "completed" else [])
            for key in keys:
                counts[key] += 1
                if vehicle:
                    cohorts[key][date].add(vehicle)
                else:
                    missing[key] += 1
    finally:
        book.close()
    assert counts["mapped_assigned"] == audit["mapped_six_seat"]["requests"] == 81677
    assert counts["mapped_completed"] == audit["mapped_six_seat"]["request_status_counts"]["completed"] == 45445
    assert len(dates) == 261
    splits = {"annual": dates, "train": [day for day in dates if day < "2023-04-01"],
              "retrospective_apr_jun": [day for day in dates if day >= "2023-04-01"]}
    report = {"schema_version": 1, "status": "verified", "source_workbook": workbook.name,
        "source_sha256": sha(workbook), "network_sha256": sha(args.network), "model_sha256": sha(model_path),
        "data_audit_sha256": sha(audit_path), "script_sha256": sha(__file__),
        "period": {"start": min(dates), "end": max(dates), "weekday_only": True, "days": 261},
        "definition": "Distinct Vehicle IDs linked to at least one request attempt or completed attempt on each source weekday, including zero-completion weekdays.",
        "cohorts": {key: {"requests": counts[key], "requests_missing_vehicle_id": missing[key],
                           "splits": {split: summarize(rows, days) for split, days in splits.items()}}
                    for key, rows in cohorts.items()},
        "daily": [{"date": day, **{key: len(rows[day]) for key, rows in cohorts.items()}} for day in sorted(dates)],
        "limitations": [
            "Operating Vehicle IDs per day are not simultaneously available vehicles, shift coverage, owned fleet size, or vehicles available for dispatch.",
            "Six-seat filtering limits passenger party size; it does not establish actual observed vehicle capacity.",
            "Assigned IDs on canceled/no-show attempts do not establish actual operation for those requests.",
            "Mapped completed counts apply the same rounded-coordinate signature, road snap, capacity and distinct-zone rules as data_audit.json.",
            "Apr-Jun has informed development; it is not an untouched validation set."]}
    output = args.work / "supply_review/matched_weekday_supply.json"
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"output": str(output), "status": report["status"], "cohorts": report["cohorts"]}, indent=2), flush=True)


if __name__ == "__main__":
    main()
