"""Aggregate the original Ecolane workbook without exporting personal identifiers.

Read-only source processing; output is independent of the road-mapped simulation
cohort. Vehicle IDs and trip IDs exist only transiently for distinct counts.
"""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from datetime import datetime, time, timedelta
import hashlib
import json
import math
from pathlib import Path
import statistics

from .prepare_baseline_data import SHEET_NAME, _date, _clock, _seconds, find_workbook, status_group

OUTPUT = Path(__file__).parent / "baseline_data" / "observations"
FIELDS = ("Trip ID", "Trip Date", "Trip Status", "Vehicle ID", "Run ID", "Total Passengers",
          "Requested Pick-up Time", "Earliest Pick-up", "Promised Pick-up Time",
          "Reported Pick-up Arrival Time", "Order Time", "Cancel Time", "Cancel Type")


def clock_seconds(value):
    clock = _clock(value)
    return _seconds(clock) if clock else None


def quantile(values, p):
    if not values:
        return None
    ordered = sorted(values)
    index = (len(ordered) - 1) * p
    lo = int(index)
    return ordered[lo] + (ordered[min(lo + 1, len(ordered) - 1)] - ordered[lo]) * (index - lo)


def moments(values):
    return {"n": len(values), "mean": statistics.mean(values) if values else None,
            "std": statistics.pstdev(values) if values else None,
            "p50": quantile(values, .5), "p90": quantile(values, .9), "p95": quantile(values, .95),
            "max": max(values) if values else None}


def histogram(values, boundaries):
    bins = [0] * (len(boundaries) + 1)
    for value in values:
        index = next((i for i, limit in enumerate(boundaries) if value < limit), len(boundaries))
        bins[index] += 1
    labels = [f"< {boundaries[0]:g}"] + [f"{a:g}–< {b:g}" for a, b in zip(boundaries, boundaries[1:])] + [f"≥ {boundaries[-1]:g}"]
    return [{"label": label, "count": n} for label, n in zip(labels, bins)]


def aggregate_rows(rows):
    seen = set()
    status = Counter()
    audit = Counter()
    dates = defaultdict(Counter)
    vehicles, completed_vehicles = set(), set()
    daily_vehicles, daily_completed_vehicles, daily_runs = defaultdict(set), defaultdict(set), defaultdict(set)
    monthly_vehicles = defaultdict(set)
    cancel = defaultdict(Counter)
    starts = Counter()
    hourly = Counter()
    signed_waits = []
    cohort = Counter()
    completed_passengers = 0
    for row in rows:
        audit["source_rows"] += 1
        day = _date(row.get("Trip Date"))
        if day is None:
            audit["invalid_date"] += 1
            continue
        identifier = row.get("Trip ID")
        if identifier is None:
            audit["missing_trip_id"] += 1
            continue
        if identifier in seen:
            audit["duplicate_trip_id"] += 1
            continue
        seen.add(identifier)
        day_key = day.isoformat()
        group = status_group(row.get("Trip Status"))
        status[group] += 1
        dates[day_key][group] += 1
        vehicle = str(row.get("Vehicle ID") or "").strip()
        if vehicle:
            vehicles.add(vehicle)
            daily_vehicles[day_key].add(vehicle)
            monthly_vehicles[day_key[:7]].add(vehicle)
            if group == "completed":
                completed_vehicles.add(vehicle)
                daily_completed_vehicles[day_key].add(vehicle)
        else:
            audit[f"{group}_missing_vehicle_id"] += 1
        desired = None
        for field in ("Requested Pick-up Time", "Earliest Pick-up", "Promised Pick-up Time"):
            desired = clock_seconds(row.get(field))
            if desired is not None:
                starts[field] += 1
                break
        actual = clock_seconds(row.get("Reported Pick-up Arrival Time"))
        if group == "completed":
            run = str(row.get("Run ID") or "").strip()
            if run:
                daily_runs[day_key].add(run)
            passengers = row.get("Total Passengers")
            if isinstance(passengers, (float, int)) and math.isfinite(passengers) and passengers > 0 and float(passengers).is_integer():
                completed_passengers += int(passengers)
            else:
                audit["completed_invalid_passengers"] += 1
            if desired is not None:
                hourly[(day.weekday(), int(desired // 3600))] += 1
            if desired is None or actual is None:
                audit["completed_missing_pickup_time"] += 1
            else:
                # Same service-day clock difference. Never wrap a negative
                # difference into a fabricated next-day wait.
                late = actual - desired
                signed_waits.append(late / 60)
                cohort[(day_key, max(0, late), "pickup")] += 1
                if late < 0:
                    audit["completed_early_pickup"] += 1
            continue
        if group != "cancel":
            continue
        reason = str(row.get("Cancel Type") or "Unspecified").strip()
        cancel[reason]["total"] += 1
        timestamp = row.get("Cancel Time")
        if not isinstance(timestamp, datetime) or desired is None:
            cancel[reason]["unusable_time"] += 1
            continue
        delta = (timestamp - datetime.combine(day, time()) - timedelta(seconds=desired)).total_seconds()
        cancel[reason]["before_pickup" if delta < 0 else "after_pickup"] += 1
        if delta < 0:
            continue
        if reason not in {"Late Cancel", "Advanced Cancel", "Refusal"}:
            continue
        # Cancellation recorded after a reported vehicle arrival is not an
        # observed departure while awaiting that vehicle.
        if actual is not None and actual <= desired + delta:
            cancel[reason]["excluded_arrival_before_cancel"] += 1
            continue
        order = row.get("Order Time")
        if isinstance(order, datetime) and timestamp < order:
            cancel[reason]["excluded_cancel_before_order"] += 1
            continue
        outcome = {"Late Cancel": "late_cancel", "Advanced Cancel": "advanced_cancel", "Refusal": "refusal"}[reason]
        cohort[(day_key, max(0, round(delta)), outcome)] += 1
        cancel[reason]["proxy_candidates"] += 1
    if not dates:
        raise ValueError("No dated unique trip records")
    first, last = min(dates), max(dates)
    calendar_days = (_date(last) - _date(first)).days + 1
    daily = [{"date": day, "source_rows": sum(counts.values()), "status_counts": dict(counts),
              "assigned_vehicles": len(daily_vehicles[day]),
              "vehicles_with_completed_trips": len(daily_completed_vehicles[day]),
              "completed_runs": len(daily_runs[day])} for day, counts in sorted(dates.items())]
    active = [d["vehicles_with_completed_trips"] for d in daily if d["status_counts"].get("completed", 0)]
    conditional_days = [sum(_date(day).weekday() == weekday for day in dates) for weekday in range(7)]
    weekdays = [{"weekday": weekday, "name": name, "observed_days": conditional_days[weekday],
                 "completed_requests": moments([d["status_counts"].get("completed", 0) for d in daily if _date(d["date"]).weekday() == weekday]),
                 "vehicles_with_completed_trips": moments([d["vehicles_with_completed_trips"] for d in daily if _date(d["date"]).weekday() == weekday]),
                 "hourly_completed_requests": [hourly[weekday, hour] for hour in range(24)]}
                for weekday, name in enumerate(("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"))]
    nonnegative = [max(0, w) for w in signed_waits]
    completed, denied = status["completed"], cancel["Denial"]["total"]
    summary = {
        "schema_version": 1, "status": "ready", "source": {},
        "population": "Entire Ecolane source, before road mapping and six-seat filtering; request attempts, not unique journeys.",
        "period": {"start": first, "end": last, "calendar_days": calendar_days,
                   "source_present_days": len(dates), "missing_source_days": calendar_days - len(dates)},
        "demand": {"status_counts": dict(status), "unique_trip_records": sum(status.values()),
                   "completed_passengers": completed_passengers,
                   "completed_fraction_all_records": completed / sum(status.values()),
                   "completion_denial_proxy": completed / (completed + denied),
                   "completion_denial_denominator": completed + denied},
        "supply": {"distinct_assigned_vehicle_ids": len(vehicles), "distinct_completed_vehicle_ids": len(completed_vehicles),
                   "daily_completed_vehicles_on_service_days": moments(active),
                   "peak_daily_assigned_vehicles": max(map(len, daily_vehicles.values()), default=0),
                   "monthly_assigned_vehicles": [{"month": key, "vehicles": len(value)} for key, value in sorted(monthly_vehicles.items())]},
        "pickup_lateness": {"unit": "minutes", "signed": moments(signed_waits), "nonnegative": moments(nonnegative),
                            "histogram": histogram(nonnegative, [1, 5, 10, 15, 30, 60, 120]),
                            "early_pickups": audit["completed_early_pickup"]},
        "cancel_types": [{"reason": key, **dict(value)} for key, value in sorted(cancel.items())],
        "daily": daily, "weekdays": weekdays, "audit": dict(audit), "pickup_time_bases": dict(starts),
        "limitations": [
            "Distinct Vehicle IDs measure vehicles appearing in records, not vehicles simultaneously available or the owned fleet; IDs may change or be reused. Run IDs are not Vehicle IDs.",
            "Daily vehicle counts include only vehicles linked to completed trips. Idle vehicles, shifts, availability and vehicle capacity are not observed here.",
            "Pickup lateness is reported arrival minus requested pickup (then earliest/promised fallback), clipped at zero for the waiting proxy. Booking time is not passenger-ready time; true waiting is unobserved.",
            "Cancel Time is a recorded administrative timestamp, not a verified abandonment time. Late Cancel is a proxy label. No-shows, denials, corrections, and advance cancellations are not automatically reneging.",
            "The completion/Denial rate excludes other cancellations and no-shows; it is a narrow request-attempt reference, not the simulator's passenger service rate.",
            "Missing source days are not zeros. Source-present days with zero completed trips remain in weekday summaries. These full-source summaries differ from the mapped simulation cohort.",
            "Pickup and cancellation clocks use local service time without timezone/DST inference or assumed overnight rollover.",
        ],
    }
    data = {"schema_version": 1, "unit": "seconds", "columns": ["date", "elapsed_seconds", "outcome", "count"],
            "rows": [[*key, count] for key, count in sorted(cohort.items())]}
    return summary, data


def prepare(source, output=OUTPUT):
    from openpyxl import load_workbook
    workbook = Path(source)
    if workbook.is_dir():
        workbook = find_workbook(workbook)
    print(f"Reading {workbook.name} / {SHEET_NAME}", flush=True)
    book = load_workbook(workbook, read_only=True, data_only=True)
    try:
        sheet = book[SHEET_NAME]
        iterator = sheet.iter_rows(values_only=True)
        header = next(iterator)
        missing = set(FIELDS) - set(header)
        if missing:
            raise ValueError(f"Missing source fields: {sorted(missing)}")
        positions = [(key, header.index(key)) for key in FIELDS]
        summary, cohort = aggregate_rows({key: values[index] for key, index in positions} for values in iterator)
        summary["source"] = {"workbook": workbook.name, "sheet": SHEET_NAME,
                             "range": f"A1:CW{sheet.max_row}",
                             "sha256": hashlib.sha256(workbook.read_bytes()).hexdigest(),
                             "fields": list(FIELDS)}
    finally:
        book.close()
    cohort["source_sha256"] = summary["source"]["sha256"]
    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)
    for name, value in (("summary.json", summary), ("reneging_cohort.json", cohort)):
        (output / name).write_text(json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":")), encoding="utf-8")
    print(json.dumps({"records": summary["demand"]["unique_trip_records"], "vehicles": summary["supply"],
                      "cancellation_candidates": {r["reason"]: r.get("proxy_candidates", 0) for r in summary["cancel_types"]}}), flush=True)
    return summary, cohort


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("--output", type=Path, default=OUTPUT)
    args = parser.parse_args()
    prepare(args.source, args.output)
