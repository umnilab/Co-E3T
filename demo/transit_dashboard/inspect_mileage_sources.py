"""Read-only, aggregate-only mileage/cohort audit of two explicitly named XLSX files.

Run from the repository root with ``python -m demo.transit_dashboard.inspect_mileage_sources``.
Original IDs, passenger records, coordinates, and addresses are never exported.
This does not prepare or change simulation inputs.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from datetime import datetime, timezone
import hashlib
import json
import math
from pathlib import Path
from demo import HPC_ROOT
import statistics
import time

from openpyxl import load_workbook
from openpyxl.utils import get_column_letter

from demo.transit_dashboard.prepare_baseline_data import (
    SOURCE_FIELDS, _clock, _date, _number, _seconds, normalize_request, status_group,
)
from demo.transit_dashboard.prepare_calibration_targets import _signature, _valid_record, network_mapper


ROOT = Path(__file__).resolve().parents[2]
SOURCE = Path(r"D:\OneDrive\OneDrive - purdue.edu\1_Project\Co-E3T\Transit_data\Transit\Transit\Code-Data-Analyses\ClasTran SMART Data\ClasTran SMART Data")
AZUGA = SOURCE / "Azuga Data/Azuga Trip Report July 2022 - June 2023.xlsx"
ECOLANE = SOURCE / "Ecolane Data/Ecolane Reservation and Trip Data July 2022 - June 2023.xlsx"
NETWORK = HPC_ROOT / "data/Birmingham/facility/road/birmingham_transit_connected.net.xml"
ANNUAL = ROOT / "demo/transit_dashboard/baseline_data/paratransit_process/annual_demand_model.json"
OUTPUT = ROOT / "output/transit-alpha05-azuga-mileage-review.json"
DISTANCE_FIELDS = (
    "Direct Estimated Distance", "Pick-up Stop Odometer", "Drop-off Stop Odometer",
    "Trip Reported Mileage", "Fare Distance", "Fare Distance Rounded Miles", "Actual Trip Distance",
)
TIME_FIELDS = ("Trip Act. OB-time (minutes)", "Actual Trip Duration", "Direct Estimated Duration")
ORG_FIELDS = ("Run Company", "Vehicle Company", "Transportation Provider", "Vehicle Requirement", "Trip Group Name")


def sha256(path):
    result = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            result.update(block)
    return result.hexdigest()


def identifier(value):
    if value is None:
        return ""
    if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) and int(value) == value:
        return str(int(value))
    return str(value).strip()


def summary(values):
    values = sorted(values)
    def quantile(p):
        index = p * (len(values) - 1)
        lo, hi = math.floor(index), math.ceil(index)
        return values[lo] + (values[hi] - values[lo]) * (index - lo)
    return {"count": len(values), "positive": sum(v > 0 for v in values), "zero": values.count(0),
            "negative": sum(v < 0 for v in values), "sum": sum(values),
            **({"min": values[0], "mean": statistics.mean(values), "median": quantile(.5),
                "p90": quantile(.9), "p95": quantile(.95), "max": values[-1]} if values else {})}


def date_range(days):
    return {"distinct_dates": len(days), "start": min(days).isoformat() if days else None,
            "end": max(days).isoformat() if days else None}


def azuga_read():
    workbook = load_workbook(AZUGA, read_only=True, data_only=False)
    vehicle_dates, vehicles, dates, sheet_results = set(), set(), set(), []
    totals_by_vehicle_date = defaultdict(float)
    for sheet in workbook:
        rows = sheet.iter_rows()
        headers = [cell.value for cell in next(rows)]
        h = {name: i for i, name in enumerate(headers)}
        distances, invalid_dates, sheet_dates, sheet_vehicles = [], 0, set(), set()
        groups, types, formats, labels = Counter(), Counter(), Counter(), Counter()
        count = 0
        for row in rows:
            count += 1
            value = row[h["Date/Time"]].value
            try:
                stamp = value if isinstance(value, datetime) else datetime.strptime(str(value), "%b-%d-%Y %H:%M:%S")
            except (TypeError, ValueError):
                invalid_dates += 1
                stamp = None
            vehicle = identifier(row[h["Vehicle"]].value)
            cell = row[h["Distance Travelled"]]
            distance = _number(cell.value)
            types[type(cell.value).__name__] += 1
            formats[cell.number_format] += 1
            groups[str(row[h["Group"]].value)] += 1
            labels["four_ascii_digits" if len(vehicle) == 4 and vehicle.isascii() and vehicle.isdigit() else "other_or_missing"] += 1
            if distance is not None:
                distances.append(distance)
            if vehicle:
                sheet_vehicles.add(vehicle)
                vehicles.add(vehicle)
            if stamp:
                day = stamp.date()
                sheet_dates.add(day)
                dates.add(day)
                if vehicle:
                    vehicle_dates.add((vehicle, day))
                    if distance is not None:
                        totals_by_vehicle_date[vehicle, day] += distance
        sheet_results.append({"sheet": sheet.title, "range": sheet.calculate_dimension(), "rows": count,
                              "headers": headers, "date_range": date_range(sheet_dates), "invalid_dates": invalid_dates,
                              "distinct_vehicles": len(sheet_vehicles), "groups": dict(groups),
                              "vehicle_label_shapes": dict(labels), "distance_numeric": summary(distances),
                              "distance_cell_types": dict(types), "distance_number_formats": dict(formats)})
    workbook.close()
    return {"sheets": sheet_results, "date_range": date_range(dates), "distinct_vehicles": len(vehicles),
            "vehicle_date_keys": len(vehicle_dates), "distance_units": "Not declared in inspected headers or number formats; do not assume miles.",
            "vehicle_day_distance_unknown_units": summary(totals_by_vehicle_date.values())}, vehicles, vehicle_dates, dates


def accepted_signatures():
    source = json.loads(ANNUAL.read_text(encoding="utf-8"))
    mapper = network_mapper(NETWORK, 500)
    mapped = []
    for location in source["locations"]:
        try:
            mapped.append(mapper(*location))
        except (ValueError, TypeError, OverflowError):
            mapped.append(None)
    accepted, count = set(), 0
    for origin, destination, time_bin, passengers, n in source["atoms"]:
        if passengers > 6:
            continue
        points = [mapped[origin], mapped[destination]]
        if any(point is None for point in points):
            continue
        keys = [(point["road_id"], round(point["x"] / 20), round(point["y"] / 20)) for point in points]
        if keys[0] == keys[1]:
            continue
        accepted.add((*source["locations"][origin], *source["locations"][destination], time_bin, passengers))
        count += n
    if count != 45526:
        raise ValueError(f"Expected the frozen 45,526 completion cohort, found {count}")
    return accepted, source["bin_seconds"], source["coordinate_decimals"]


def overlap_summary(groups):
    all_counts, mapped_counts = Counter(), Counter()
    peak, overlapping_vehicle_dates = 0, 0
    for intervals in groups.values():
        intervals.sort()
        max_previous_end = -1
        has_overlap = False
        events = []
        for i, (start, end, is_mapped) in enumerate(intervals):
            all_counts["valid_intervals"] += 1
            mapped_counts["valid_intervals"] += int(is_mapped)
            # This is the maximum overlap length with any single other interval.
            previous = min(end, max_previous_end) - start
            following = -1
            for other_start, other_end, _ in intervals[i + 1:]:
                if other_start >= end:
                    break
                following = max(following, min(end, other_end) - other_start)
            overlap = max(previous, following, 0)
            for threshold in (0, 60, 300):
                if overlap > threshold:
                    all_counts[f"overlaps_another_more_than_{threshold}_seconds"] += 1
                    mapped_counts[f"overlaps_another_more_than_{threshold}_seconds"] += int(is_mapped)
            has_overlap |= overlap > 0
            max_previous_end = max(max_previous_end, end)
            events.extend(((start, 1), (end, -1)))
        active = 0
        for _, delta in sorted(events):
            active += delta
            peak = max(peak, active)
        overlapping_vehicle_dates += int(has_overlap)
    return {"all_completed": dict(all_counts), "mapped_completed": dict(mapped_counts),
            "vehicle_dates_with_overlap": overlapping_vehicle_dates, "max_simultaneous_trip_intervals": peak,
            "definition": "Intervals are same service-date Vehicle ID, reported pickup departure to reported dropoff arrival. Positive same-day durations only; no midnight inference. Distinct source Trip IDs only. Per-row overlap is maximum overlap with another interval (strictly greater than stated seconds). Mapped rows may overlap unmapped rows. This is evidence consistent with shared service, not proof of actual simultaneous riders; source timestamp validity and vehicle identity need operational verification."}


def ecolane_read(accepted, bin_seconds, decimals, azuga_vehicles, azuga_vehicle_dates, azuga_dates):
    workbook = load_workbook(ECOLANE, read_only=True, data_only=False)
    sheet = workbook["SMART Trip Data"]
    rows = sheet.iter_rows()
    headers = [cell.value for cell in next(rows)]
    wanted = set(SOURCE_FIELDS) | set(DISTANCE_FIELDS) | set(TIME_FIELDS) | set(ORG_FIELDS) | {"Vehicle ID"}
    h = {name: i for i, name in enumerate(headers) if name in wanted}
    cohorts = {name: {"rows": 0, "values": defaultdict(list), "formats": defaultdict(Counter), "types": defaultdict(Counter),
                      "relationships": defaultdict(lambda: {"pairs": 0, "equal_within_0_01": 0, "ratios": [], "differences": []}),
                      "organizations": defaultdict(Counter), "match_counts": Counter()} for name in ("all_completed", "mapped_completed")}
    total, duplicate_ids, seen, vehicles, dates, vehicle_dates = 0, 0, set(), set(), set(), set()
    intervals, time_issues = defaultdict(list), Counter()
    matched_orgs = defaultdict(Counter)
    for ordinal, cells in enumerate(rows, 1):
        total += 1
        row = {name: cells[i].value for name, i in h.items()}
        trip_id = row.get("Trip ID")
        if trip_id is not None and trip_id in seen:
            duplicate_ids += 1
            continue
        if trip_id is not None:
            seen.add(trip_id)
        if status_group(row.get("Trip Status")) != "completed":
            continue
        record = normalize_request(row, ordinal)
        mapped = _valid_record(record) and _signature(record, bin_seconds, decimals) in accepted
        vehicle, day = identifier(row.get("Vehicle ID")), _date(row.get("Trip Date"))
        if vehicle:
            vehicles.add(vehicle)
        if day:
            dates.add(day)
            if vehicle:
                vehicle_dates.add((vehicle, day))
        match_vehicle = bool(vehicle and vehicle in azuga_vehicles)
        match_vehicle_date = bool(vehicle and day and (vehicle, day) in azuga_vehicle_dates)
        if match_vehicle:
            for field in ORG_FIELDS:
                matched_orgs[field][str(row.get(field) or "[missing]")] += 1
        values = {field: _number(row.get(field)) for field in (*DISTANCE_FIELDS, *TIME_FIELDS)}
        pickup_odo, dropoff_odo = values["Pick-up Stop Odometer"], values["Drop-off Stop Odometer"]
        values["dropoff_minus_pickup_odometer"] = dropoff_odo - pickup_odo if dropoff_odo is not None and pickup_odo is not None else None
        relationships = (("Actual Trip Distance", "Trip Reported Mileage"),
                         ("Actual Trip Distance", "dropoff_minus_pickup_odometer"),
                         ("Trip Reported Mileage", "dropoff_minus_pickup_odometer"),
                         ("Fare Distance", "Fare Distance Rounded Miles"),
                         ("Actual Trip Distance", "Fare Distance Rounded Miles"),
                         ("Actual Trip Duration", "Trip Act. OB-time (minutes)"))
        for name in ("all_completed", "mapped_completed") if mapped else ("all_completed",):
            cohort = cohorts[name]
            cohort["rows"] += 1
            for field, value in values.items():
                if value is not None:
                    cohort["values"][field].append(value)
                if field in h:
                    cohort["formats"][field][cells[h[field]].number_format] += 1
                    cohort["types"][field][type(row.get(field)).__name__] += 1
            for field in ORG_FIELDS:
                cohort["organizations"][field][str(row.get(field) or "[missing]")] += 1
            for key, yes in (("vehicle_id_present", bool(vehicle)), ("azuga_vehicle_id_match", match_vehicle),
                             ("azuga_vehicle_date_match", match_vehicle_date), ("date_present_in_azuga", day in azuga_dates)):
                cohort["match_counts"][key] += int(yes)
            for left, right in relationships:
                a, b = values[left], values[right]
                if a is not None and b is not None:
                    pair = cohort["relationships"][f"{left} / {right}"]
                    pair["pairs"] += 1
                    pair["equal_within_0_01"] += int(abs(a - b) <= .010000001)
                    pair["differences"].append(a - b)
                    if b > 0:
                        pair["ratios"].append(a / b)
        pickup, dropoff = _clock(row.get("Reported Pick-up Departure Time")), _clock(row.get("Reported Drop-Off Arrival Time"))
        if not vehicle or not day or not pickup or not dropoff:
            time_issues["missing_vehicle_date_or_clock"] += 1
        else:
            start, end = _seconds(pickup), _seconds(dropoff)
            if end <= start:
                time_issues["nonpositive_or_cross_midnight_interval"] += 1
            else:
                intervals[vehicle, day].append((start, end, mapped))
        if ordinal % 25000 == 0:
            print(f"Read {ordinal} source rows; completed={cohorts['all_completed']['rows']}; mapped={cohorts['mapped_completed']['rows']}", flush=True)
    workbook.close()
    if cohorts["all_completed"]["rows"] != 63841 or cohorts["mapped_completed"]["rows"] != 45526:
        raise ValueError("Raw completed cohorts do not reconcile with prepared observations")
    for cohort in cohorts.values():
        cohort["values"] = {field: {**summary(cohort["values"][field]), "missing_or_nonnumeric": cohort["rows"] - len(cohort["values"][field])} for field in (*DISTANCE_FIELDS, *TIME_FIELDS, "dropoff_minus_pickup_odometer")}
        for pair in cohort["relationships"].values():
            pair["ratios"] = summary(pair["ratios"])
            pair["differences"] = summary(pair["differences"])
    return {"sheet": sheet.title, "range": sheet.calculate_dimension(), "source_rows": total,
            "duplicate_trip_ids": duplicate_ids, "selected_columns": {name: get_column_letter(i + 1) for name, i in h.items()},
            "completed_distinct_vehicles": len(vehicles), "completed_date_range": date_range(dates),
            "completed_vehicle_date_keys": len(vehicle_dates), "shared_exact_vehicle_ids": len(vehicles & azuga_vehicles),
            "shared_exact_vehicle_date_keys": len(vehicle_dates & azuga_vehicle_dates),
            "shared_service_dates": len(dates & azuga_dates), "azuga_matched_completed_organizations": matched_orgs,
            "cohorts": cohorts, "onboard_interval_quality": dict(time_issues), "overlap_diagnostic": overlap_summary(intervals)}


def main():
    start = time.perf_counter()
    print("Reading identified Azuga workbook", flush=True)
    azuga, vehicles, vehicle_dates, dates = azuga_read()
    print("Reconstructing frozen mapped cohort from shared mapping predicate", flush=True)
    accepted, bin_seconds, decimals = accepted_signatures()
    print("Streaming identified Ecolane workbook once", flush=True)
    ecolane = ecolane_read(accepted, bin_seconds, decimals, vehicles, vehicle_dates, dates)
    result = {"schema_version": 1, "created_at_utc": datetime.now(timezone.utc).isoformat(),
              "status": "read_only_aggregate_review_not_calibration_target",
              "sources": {name: {"path": str(path), "bytes": path.stat().st_size, "sha256": sha256(path)}
                          for name, path in (("azuga", AZUGA), ("ecolane", ECOLANE), ("network", NETWORK), ("annual_model", ANNUAL))},
              "azuga": azuga, "ecolane": ecolane,
              "method": {"units": "No distance unit inferred from numeric magnitude or numeric agreement. Only Fare Distance Rounded Miles explicitly names miles; fare distance is not automatically actual traveled distance.",
                         "id_matching": "Trim text; typed finite integer numerics render without decimal suffix. No prefix or leading-zero removal; no inferred crosswalk. Exact same labels and dates support linkage but do not independently certify persistent vehicle identity.",
                         "mapped_cohort": "Same prepared annual atoms, five-decimal source coordinates, largest strongly connected eligible road component, max 500 m snap, distinct mapped 20 m zones, positive integer party <=6, valid desired time and distinct source Trip IDs. Count reconciled exactly to 45,526.",
                         "numeric_summaries": "Finite numeric values including zeros; positive/zero/negative reported separately. Quantiles use linear interpolation. Relationships are numeric diagnostics, not unit validation.",
                         "privacy": "Identifiers exist only transiently for distinct counts and linkage; no original IDs, passenger names, addresses or individual coordinates exported. Source workbooks opened read-only and never saved.",
                         "timing": "Azuga Date/Time parsed with explicit %b-%d-%Y %H:%M:%S format; Ecolane typed service dates/clocks use existing normalization; time zones are not inferred."},
              "wall_seconds": time.perf_counter() - start}
    OUTPUT.write_text(json.dumps(result, indent=2, ensure_ascii=False, allow_nan=False) + "\n", encoding="utf-8")
    print(json.dumps({"output": str(OUTPUT), "wall_seconds": result["wall_seconds"],
                      "azuga_distinct_vehicles": azuga["distinct_vehicles"],
                      "shared_exact_vehicle_ids": ecolane["shared_exact_vehicle_ids"],
                      "shared_vehicle_dates": ecolane["shared_exact_vehicle_date_keys"],
                      "cohort_counts": {key: value["rows"] for key, value in ecolane["cohorts"].items()}}), flush=True)


if __name__ == "__main__":
    main()
