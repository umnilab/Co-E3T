"""Extract one actual completed-trip week without exporting source identities.

Run with a Python environment containing openpyxl::

    python -m demo.transit_dashboard.prepare_historical_matching_week \
        --data-root "D:/OneDrive/OneDrive - purdue.edu/1_Project/Co-E3T/Transit_data"

The workbook is opened read-only. This does not generate annual-model requests,
snap coordinates, query routes, or infer connecting service feasibility.
"""
from __future__ import annotations

import argparse
from collections import Counter
from datetime import date, datetime, time, timedelta
import hashlib
import json
import math
from pathlib import Path

DEFAULT_START = "2022-07-11"
DEFAULT_DATA_ROOT = Path("D:/OneDrive/OneDrive - purdue.edu/1_Project/Co-E3T/Transit_data")
DEFAULT_OUTPUT = Path(__file__).resolve().parent / "baseline_data" / "matching_week"
WORKBOOK_NAME = "Ecolane Reservation and Trip Data July 2022 - June 2023.xlsx"
WORKBOOK_RELATIVE = Path("Code-Data-Analyses/ClasTran SMART Data/ClasTran SMART Data/Ecolane Data") / WORKBOOK_NAME
SHEET = "SMART Trip Data"
GENERATOR_VERSION = "historical_matching_week_v1"
CLOCK_FIELDS = {
    "requested_pickup_time": "Requested Pick-up Time",
    "earliest_pickup_time": "Earliest Pick-up",
    "promised_pickup_time": "Promised Pick-up Time",
    "reported_pickup_arrival_time": "Reported Pick-up Arrival Time",
    "reported_pickup_departure_time": "Reported Pick-up Departure Time",
    "reported_dropoff_arrival_time": "Reported Drop-Off Arrival Time",
}
COORD_FIELDS = {
    "pickup_lon": "Pick-up Longitude", "pickup_lat": "Pick-up Latitude",
    "dropoff_lon": "Drop-off Longitude", "dropoff_lat": "Drop-off Latitude",
}
DISTANCE_FIELDS = {
    "source_reported_mileage": "Trip Reported Mileage",
    "source_actual_trip_distance": "Actual Trip Distance",
    "source_direct_estimated_distance": "Direct Estimated Distance",
}
REQUIRED_FIELDS = {"Trip Date", "Trip Status", "Trip ID", "Total Passengers", *COORD_FIELDS.values(),
                   *CLOCK_FIELDS.values()}
EXPORTED_FIELDS = {"id", "source_row", "trip_date", "passengers", "desired_pickup_at",
                   "pickup_time_basis", *COORD_FIELDS, *CLOCK_FIELDS, *DISTANCE_FIELDS}


def _number(value):
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if math.isfinite(number) else None


def _day(value):
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    for pattern in ("%Y-%m-%d", "%m/%d/%y", "%m/%d/%Y"):
        try:
            return datetime.strptime(str(value).strip(), pattern).date()
        except ValueError:
            pass
    return None


def _clock(value):
    """Preserve source subsecond precision; a clock has no observed calendar date."""
    if isinstance(value, datetime):
        value = value.time()
    if isinstance(value, timedelta):
        if not 0 <= value.total_seconds() < 86400:
            return None
        value = (datetime(2000, 1, 1) + value).time()
    if isinstance(value, str):
        for pattern in ("%H:%M:%S.%f", "%H:%M:%S", "%H:%M", "%I:%M:%S %p", "%I:%M %p"):
            try:
                value = datetime.strptime(value.strip(), pattern).time()
                break
            except ValueError:
                pass
    if isinstance(value, time) and value.tzinfo is None:
        return value.isoformat(timespec="microseconds" if value.microsecond else "seconds")
    return None


def _status(value):
    raw = str(value or "").strip().lower()
    return {"comp": "completed", "complete": "completed", "completed": "completed",
            "cancel": "cancel", "cancelled": "cancel", "canceled": "cancel",
            "noshow": "no_show", "no show": "no_show"}.get(raw, "unknown")


def find_workbook(data_root):
    root = Path(data_root)
    if root.is_file():
        return root
    for candidate in (root / "Transit/Transit" / WORKBOOK_RELATIVE,
                      root / "Data/Data/Transit" / WORKBOOK_RELATIVE, root / WORKBOOK_NAME):
        if candidate.is_file():
            return candidate
    raise FileNotFoundError(f"Original annual Ecolane workbook not found beneath {root}")


def extract_rows(rows, *, start_date=DEFAULT_START):
    """Extract (Excel row number, typed row mapping) pairs into allowlisted fields."""
    start = date.fromisoformat(start_date)
    end = start + timedelta(days=7)
    days = [(start + timedelta(days=i)).isoformat() for i in range(7)]
    daily = {day: {"date": day, "source_rows": 0, "status_counts": Counter(),
                   "raw_status_counts": Counter(), "retained_requests": 0, "retained_passengers": 0,
                   "exclusions": Counter()} for day in days}
    counts, exclusions, basis_counts, availability = Counter(), Counter(), Counter(), Counter()
    vehicles, runs = {day: set() for day in days}, {day: set() for day in days}
    trips, seen_ids, source_dates = [], set(), set()
    for row_number, row in rows:
        counts["workbook_rows"] += 1
        day = _day(row.get("Trip Date"))
        if day is None:
            counts["workbook_rows_invalid_date"] += 1
            continue
        source_dates.add(day)
        if not start <= day < end:
            continue
        day_key = day.isoformat()
        day_summary = daily[day_key]
        status = _status(row.get("Trip Status"))
        counts["selected_source_rows"] += 1
        day_summary["source_rows"] += 1
        day_summary["status_counts"][status] += 1
        day_summary["raw_status_counts"][str(row.get("Trip Status") or "").strip().lower()] += 1
        reason = None
        if status != "completed":
            reason = f"status_{status}"
        else:
            counts["selected_completed_rows"] += 1
            original_id = row.get("Trip ID")
            if original_id is not None and original_id in seen_ids:
                reason = "duplicate_source_trip_id"
            if original_id is not None:
                seen_ids.add(original_id)
        if reason is None:
            passengers = _number(row.get("Total Passengers"))
            coordinates = {name: _number(row.get(field)) for name, field in COORD_FIELDS.items()}
            clocks = {name: _clock(row.get(field)) for name, field in CLOCK_FIELDS.items()}
            desired, basis = next(((clocks[key], key.removesuffix("_time")) for key in
                                   ("requested_pickup_time", "earliest_pickup_time", "promised_pickup_time")
                                   if clocks[key] is not None), (None, None))
            if passengers is None or not passengers.is_integer() or passengers < 1:
                reason = "invalid_passengers"
            elif passengers > 6:
                reason = "party_over_six"
            elif any(value is None or abs(value) > (90 if key.endswith("lat") else 180)
                     for key, value in coordinates.items()):
                reason = "invalid_coordinates"
            elif desired is None:
                reason = "missing_desired_pickup_clock"
        if reason is not None:
            exclusions[reason] += 1
            day_summary["exclusions"][reason] += 1
            continue
        trip = {"id": f"historical-row-{row_number:06d}", "source_row": row_number,
                "trip_date": day_key, "passengers": int(passengers), **coordinates,
                "desired_pickup_at": f"{day_key}T{desired}", "pickup_time_basis": basis, **clocks,
                **{name: _number(row.get(field)) for name, field in DISTANCE_FIELDS.items()}}
        trips.append(trip)
        basis_counts[basis] += 1
        for key in (*CLOCK_FIELDS, *DISTANCE_FIELDS):
            availability[key] += trip[key] is not None
        day_summary["retained_requests"] += 1
        day_summary["retained_passengers"] += trip["passengers"]
        # IDs are used only in ephemeral sets. Only distinct counts are exported.
        for field, groups in (("Vehicle ID", vehicles), ("Run ID", runs)):
            value = row.get(field)
            if value not in (None, ""):
                groups[day_key].add(str(value))
    if not source_dates or min(source_dates) > start or max(source_dates) < end - timedelta(days=1):
        raise ValueError("Requested seven-day window is truncated by the source date range")
    missing = [day for day, values in daily.items() if not values["source_rows"]]
    if missing:
        raise ValueError(f"Selected week has dates without source records: {', '.join(missing)}")
    trips.sort(key=lambda row: (row["desired_pickup_at"], row["source_row"]))
    if not trips:
        raise ValueError("No usable completed trips remain in the selected historical week")
    for day in days:
        daily[day]["unique_completed_vehicle_ids"] = len(vehicles[day])
        daily[day]["unique_completed_run_ids"] = len(runs[day])
        daily[day]["coverage"] = "records_present"
    payload = {"schema_version": 1, "kind": "historical_completed_trips", "date_start": start.isoformat(),
               "date_end": (end - timedelta(days=1)).isoformat(), "days": 7, "trips": trips}
    audit = {"counts": dict(counts), "exclusions": dict(exclusions), "daily": list(daily.values()),
             "retained_requests": len(trips), "retained_passengers": sum(row["passengers"] for row in trips),
             "pickup_time_basis_counts": dict(basis_counts), "retained_field_availability": dict(availability),
             "unique_completed_vehicle_ids": len(set().union(*vehicles.values())),
             "unique_completed_run_ids": len(set().union(*runs.values())),
             "source_date_start": min(source_dates).isoformat(), "source_date_end": max(source_dates).isoformat()}
    return payload, audit


def validate_payload(payload, audit):
    rows = payload["trips"]
    if any(set(row) != EXPORTED_FIELDS for row in rows):
        raise ValueError("Historical payload contains unexpected or missing fields")
    if len({row["id"] for row in rows}) != len(rows) or len({row["source_row"] for row in rows}) != len(rows):
        raise ValueError("Historical row identifiers must be unique")
    if len(rows) != audit["retained_requests"] or sum(row["passengers"] for row in rows) != audit["retained_passengers"]:
        raise ValueError("Historical rows do not reconcile with request/passenger totals")
    if sum(day["source_rows"] for day in audit["daily"]) != len(rows) + sum(audit["exclusions"].values()):
        raise ValueError("Historical source rows do not reconcile with retained rows and exclusions")
    if sum(day["retained_requests"] for day in audit["daily"]) != len(rows):
        raise ValueError("Historical daily request totals do not reconcile")


def _sha256(filename):
    hasher = hashlib.sha256()
    with Path(filename).open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            hasher.update(block)
    return hasher.hexdigest()


def prepare(data_root=DEFAULT_DATA_ROOT, output=DEFAULT_OUTPUT, start_date=DEFAULT_START):
    from openpyxl import load_workbook

    source = find_workbook(data_root)
    source_hash = _sha256(source)
    workbook = load_workbook(source, read_only=True, data_only=True)
    try:
        sheet = workbook[SHEET]
        iterator = sheet.iter_rows(values_only=True)
        headers = next(iterator)
        missing = REQUIRED_FIELDS - set(headers)
        if missing:
            raise ValueError(f"Original source is missing fields: {', '.join(sorted(missing))}")
        payload, audit = extract_rows(((row_number, dict(zip(headers, values)))
                                     for row_number, values in enumerate(iterator, 2)), start_date=start_date)
    finally:
        workbook.close()
    validate_payload(payload, audit)
    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)
    target = output / "historical_trips.json"
    target.write_text(json.dumps(payload, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    reread = json.loads(target.read_text(encoding="utf-8"))
    validate_payload(reread, audit)
    if reread != payload:
        raise ValueError("Saved historical trips differ from the typed extraction")
    manifest = {"schema_version": 1, "generator_version": GENERATOR_VERSION,
                "source": {"path": str(source.resolve()), "filename": source.name, "sheet": SHEET,
                           "sha256": source_hash, "rows": audit["counts"]["workbook_rows"],
                           "columns": len(headers), "date_start": audit["source_date_start"],
                           "date_end": audit["source_date_end"]},
                "generator": {"module": "demo.transit_dashboard.prepare_historical_matching_week",
                              "sha256": _sha256(__file__)},
                "selection": {"date_start": payload["date_start"], "date_end": payload["date_end"],
                              "days": 7, "status": "completed", "passenger_capacity": 6,
                              "default_week_rationale": "July 11-17, 2022 lies inside the annual workbook and includes source records and completed trips on all seven calendar days, including the only positive-demand Saturday and Sunday in that annual source. It is a complete extract of those dates, not a claim of typical weekend operations or unrecorded-demand coverage."},
                "artifact": {"filename": target.name, "sha256": _sha256(target)}, **audit,
                "definitions": {
                    "historical": "One row per retained completed source trip. No annual-model resampling, 15-minute bin expansion, demand multiplier, or synthetic 900-request experiment is used.",
                    "identity": "Stable local IDs use Excel row numbers; source_row is the original one-based worksheet row including its header. Original trip, customer, run and vehicle IDs are not exported.",
                    "time": "Exact source clocks, including available fractional seconds, are preserved. desired_pickup_at combines Trip Date with Requested Pick-up Time, otherwise Earliest Pick-up, otherwise Promised Pick-up Time. These are local service clocks without timezone; reported clock-only fields are not assigned invented dates.",
                    "coordinates": "Original unrounded longitude/latitude values; no zone aggregation, road snapping, route query or reachability exclusions have been applied.",
                    "distance": "Optional source_reported_mileage, source_actual_trip_distance and source_direct_estimated_distance preserve numeric values under their original source labels. They are not native shortest-path measurements and are not used as direct/connecting road-mileage inputs; the source does not supply an independently verified unit dictionary.",
                    "fleet": "Counts of distinct nonblank source Vehicle ID and Run ID among retained completed rows, computed separately; they do not establish simultaneous fleet availability.",
                },
                "limitations": ["Completed trips omit canceled, no-show and unrecorded unmet demand; all selected-day status counts and exclusions remain explicit.",
                                "All seven dates contain records; this does not establish complete real-world demand coverage or representative weekend demand.",
                                "Exact coordinates and source row references retain geographic/linkage information. The local artifact removes direct identity fields but is not a guarantee of geographic anonymity.",
                                "The observed trips are from July 2022. Later GTFS/GPS schedules and the current road network must be labeled as a modeled comparison supply, not simultaneous historical observations."],
                "validation": {"typed_source_reader": "openpyxl read_only=True, data_only=True", "saved_roundtrip_equal": True,
                               "source_request_reconciliation": True, "source_untouched": _sha256(source) == source_hash}}
    if not manifest["validation"]["source_untouched"]:
        raise ValueError("Source workbook changed while extraction was in progress")
    (output / "source_manifest.json").write_text(json.dumps(manifest, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    return manifest


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-root", type=Path, default=DEFAULT_DATA_ROOT)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--start-date", default=DEFAULT_START)
    args = parser.parse_args()
    manifest = prepare(args.data_root, args.output, args.start_date)
    print(json.dumps({"output": str(args.output), "requests": manifest["retained_requests"],
                      "passengers": manifest["retained_passengers"], "selection": manifest["selection"]}, indent=2))


if __name__ == "__main__":
    main()
