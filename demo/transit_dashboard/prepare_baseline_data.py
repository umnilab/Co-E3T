"""Prepare portable, nonidentifying Ecolane inputs from the original workbook.

Only this optional preparation command needs openpyxl. Running the dashboard
uses the resulting JSON/CSV with the standard library. No passenger identifiers,
addresses, telephone numbers, notes, or original run/vehicle IDs are exported.
"""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
import csv
from datetime import date, datetime, time, timedelta
import hashlib
import json
import math
from pathlib import Path
import statistics


WORKBOOK_NAME = "Ecolane Reservation and Trip Data July 2022 - June 2023.xlsx"
SHEET_NAME = "SMART Trip Data"
WORKBOOK_RELATIVE = Path("Code-Data-Analyses/ClasTran SMART Data/ClasTran SMART Data/Ecolane Data") / WORKBOOK_NAME
FIELDS = ["request_id", "trip_date", "pickup_time", "dropoff_time", "pickup_lat", "pickup_lon",
          "dropoff_lat", "dropoff_lon", "data_source", "run_id", "passengers", "trip_status",
          "status_group", "pickup_time_basis", "requested_pickup_time", "earliest_pickup_time",
          "promised_pickup_time", "actual_pickup_arrival_time", "actual_pickup_time", "actual_dropoff_time",
          "actual_trip_minutes", "actual_trip_duration_minutes", "direct_estimated_minutes", "detour_ratio",
          "pickup_lateness_minutes", "source_pickup_otp_minutes"]
SOURCE_FIELDS = ["Trip ID", "Trip Date", "Trip Status", "Run ID", "Total Passengers",
                 "Pick-up Latitude", "Pick-up Longitude", "Drop-off Latitude", "Drop-off Longitude",
                 "Requested Pick-up Time", "Earliest Pick-up", "Promised Pick-up Time",
                 "Reported Pick-up Arrival Time", "Reported Pick-up Departure Time",
                 "Reported Drop-Off Arrival Time", "Trip Act. OB-time (minutes)", "Actual Trip Duration",
                 "Direct Estimated Duration", "Pick-up OTP (minutes)"]


def _number(value, positive=False):
    if isinstance(value, bool):
        return None
    try:
        result = float(value)
    except (ValueError, TypeError, OverflowError):
        return None
    if not math.isfinite(result) or (positive and result <= 0):
        return None
    return result


def _date(value):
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
    """Return a service clock from a typed Excel time, preserving seconds."""
    if isinstance(value, datetime):
        value = value.time()
    if isinstance(value, time):
        return value.strftime("%H:%M:%S")
    if isinstance(value, timedelta):
        seconds = round(value.total_seconds())
        if 0 <= seconds < 48 * 3600:
            return f"{seconds // 3600:02d}:{seconds // 60 % 60:02d}:{seconds % 60:02d}"
    if isinstance(value, str):
        for pattern in ("%H:%M:%S", "%H:%M", "%I:%M:%S %p", "%I:%M %p"):
            try:
                return datetime.strptime(value.strip(), pattern).strftime("%H:%M:%S")
            except ValueError:
                pass
    return ""


def _seconds(clock):
    hour, minute, second = (int(v) for v in clock.split(":"))
    return hour * 3600 + minute * 60 + second


def status_group(status):
    status = str(status or "").strip().lower().replace("_", " ").replace("-", " ")
    status = " ".join(status.split())
    if status in {"comp", "complete", "completed"}:
        return "completed"
    if status in {"cancel", "cancelled", "canceled"}:
        return "cancel"
    if status in {"noshow", "no show"}:
        return "no_show"
    if status in {"unaccepted proposal", "seat unavailable", "other error", "invalid", "booked"}:
        return "supply_issue"
    return "unknown"


def normalize_request(source, ordinal, run_token=""):
    """Normalize a typed source row; callers provide anonymous identifiers."""
    day = _date(source.get("Trip Date"))
    if day is None:
        return None
    group = status_group(source.get("Trip Status"))
    clocks = {"requested_pickup_time": _clock(source.get("Requested Pick-up Time")),
              "earliest_pickup_time": _clock(source.get("Earliest Pick-up")),
              "promised_pickup_time": _clock(source.get("Promised Pick-up Time")),
              "actual_pickup_arrival_time": _clock(source.get("Reported Pick-up Arrival Time")),
              "actual_pickup_time": _clock(source.get("Reported Pick-up Departure Time")),
              "actual_dropoff_time": _clock(source.get("Reported Drop-Off Arrival Time"))}
    pickup, basis = "", "unavailable"
    for name, label in (("requested_pickup_time", "requested_pickup"),
                        ("earliest_pickup_time", "earliest_pickup"),
                        ("promised_pickup_time", "promised_pickup")):
        if clocks[name]:
            pickup, basis = clocks[name], label
            break
    passenger_number = _number(source.get("Total Passengers"), positive=True)
    passengers = int(passenger_number) if passenger_number is not None and passenger_number.is_integer() else None
    onboard = _number(source.get("Trip Act. OB-time (minutes)"), positive=True) if group == "completed" else None
    duration = _number(source.get("Actual Trip Duration"), positive=True) if group == "completed" else None
    direct = _number(source.get("Direct Estimated Duration"), positive=True)
    delay = None
    if group == "completed" and pickup and clocks["actual_pickup_arrival_time"]:
        seconds = _seconds(clocks["actual_pickup_arrival_time"]) - _seconds(pickup)
        # A large negative gap can cross midnight. Ordinary early pickups retain
        # their negative sign; no clipping turns punctuality into waiting time.
        if seconds < -12 * 3600:
            seconds += 24 * 3600
        elif seconds > 12 * 3600:
            seconds -= 24 * 3600
        delay = seconds / 60
    result = {"request_id": f"ecolane-{ordinal:06d}", "trip_date": day.isoformat(),
              "pickup_time": pickup, "dropoff_time": clocks["actual_dropoff_time"],
              "pickup_lat": _number(source.get("Pick-up Latitude")),
              "pickup_lon": _number(source.get("Pick-up Longitude")),
              "dropoff_lat": _number(source.get("Drop-off Latitude")),
              "dropoff_lon": _number(source.get("Drop-off Longitude")),
              "data_source": "ecolane", "run_id": run_token, "passengers": passengers,
              "trip_status": str(source.get("Trip Status") or "").strip().lower(),
              "status_group": group, "pickup_time_basis": basis, **clocks,
              "actual_trip_minutes": onboard, "actual_trip_duration_minutes": duration,
              "direct_estimated_minutes": direct, "detour_ratio": onboard / direct if onboard is not None and direct else None,
              "pickup_lateness_minutes": delay,
              "source_pickup_otp_minutes": _number(source.get("Pick-up OTP (minutes)")) if group == "completed" else None}
    # CSV numbers retain sufficient precision for summary checks without writing
    # unwieldy binary floating-point expansions for derived ratios.
    return {k: round(v, 8) if isinstance(v, float) else v for k, v in result.items()}


def find_workbook(data_root):
    root = Path(data_root)
    for candidate in (root / "Transit/Transit" / WORKBOOK_RELATIVE,
                      root / "Data/Data/Transit" / WORKBOOK_RELATIVE,
                      root / WORKBOOK_NAME):
        if candidate.is_file():
            return candidate
    raise FileNotFoundError(f"Original Ecolane workbook is unavailable beneath {root}")


def _distribution(values):
    values = list(values)
    if not values:
        return {"n": 0, "mean": None, "median": None, "std": None, "cv": None}
    mean, std = statistics.mean(values), statistics.pstdev(values)
    return {"n": len(values), "mean": mean, "median": statistics.median(values),
            "std": std, "cv": std / mean if mean > 0 else None}


def aggregate_annual_rows(rows, *, bin_seconds=900, coordinate_decimals=5, classify_status=None):
    """Aggregate typed original rows without retaining request or run identity.

    The joint atoms keep OD, time-of-day bin and party size together. Sparse
    daily atom counts let the runtime recompute empirical daily count moments
    after its road-mapping and vehicle-capacity filters. A source-present day
    with no eligible requests remains an observed zero; an absent date does not.
    """
    if isinstance(bin_seconds, bool) or not isinstance(bin_seconds, int) or bin_seconds <= 0 or 86400 % bin_seconds:
        raise ValueError("bin_seconds must be a positive whole-number divisor of 86400")
    if not isinstance(coordinate_decimals, int) or not 3 <= coordinate_decimals <= 8:
        raise ValueError("coordinate_decimals must be an integer from 3 to 8")
    counts, statuses, basis_counts = Counter(), Counter(), Counter()
    daily_status, daily_atoms, daily_eligible = defaultdict(Counter), defaultdict(Counter), Counter()
    locations, location_indices, atoms, atom_indices = [], {}, [], {}
    atom_metrics, metric_values = [], defaultdict(list)
    metric_fields = {"in_vehicle_minutes": "actual_trip_minutes", "detour_ratio": "detour_ratio",
                     "pickup_lateness_minutes": "pickup_lateness_minutes"}
    seen_ids, source_dates = set(), set()
    for ordinal, row in enumerate(rows, 1):
        counts["source_rows"] += 1
        day = _date(row.get("Trip Date"))
        status = classify_status(row) if classify_status else status_group(row.get("Trip Status"))
        statuses[status] += 1
        if day is None:
            counts["excluded_invalid_date"] += 1
            continue
        source_dates.add(day)
        daily_status[day][status] += 1
        original_id = row.get("Trip ID")
        if original_id is not None:
            if original_id in seen_ids:
                counts["excluded_duplicate_trip_id"] += 1
                continue
            seen_ids.add(original_id)
        if status not in {"completed", "supply_issue"}:
            counts[f"excluded_status_{status}"] += 1
            continue
        counts["eligible_source_requests"] += 1
        daily_eligible[day] += 1
        record = normalize_request(row, ordinal)
        if not record["pickup_time"] or not 0 <= _seconds(record["pickup_time"]) < 86400:
            counts["excluded_invalid_time"] += 1
            continue
        if record["passengers"] is None:
            counts["excluded_invalid_passengers"] += 1
            continue
        points = [(record[f"{prefix}_lon"], record[f"{prefix}_lat"]) for prefix in ("pickup", "dropoff")]
        if any(lon is None or lat is None or not -180 <= lon <= 180 or not -90 <= lat <= 90 for lon, lat in points):
            counts["excluded_invalid_coordinates"] += 1
            continue
        indices = []
        for lon, lat in points:
            key = (round(lon, coordinate_decimals), round(lat, coordinate_decimals))
            if key not in location_indices:
                location_indices[key] = len(locations)
                locations.append(list(key))
            indices.append(location_indices[key])
        time_bin = _seconds(record["pickup_time"]) // bin_seconds
        key = (*indices, time_bin, record["passengers"])
        if key not in atom_indices:
            atom_indices[key] = len(atoms)
            atoms.append([*key, 0])
            atom_metrics.append({})
        index = atom_indices[key]
        atoms[index][4] += 1
        daily_atoms[day][index] += 1
        counts["valid_requests"] += 1
        counts["valid_passengers"] += record["passengers"]
        basis_counts[record["pickup_time_basis"]] += 1
        for metric, field in metric_fields.items():
            value = record[field]
            if value is not None:
                aggregate = atom_metrics[index].setdefault(metric, {"n": 0, "sum": 0.0})
                aggregate["n"] += 1
                aggregate["sum"] += value
                metric_values[metric].append(value)
    if not source_dates:
        raise ValueError("Annual source has no valid service dates")
    if not atoms:
        raise ValueError("Annual source has no valid eligible demand")
    first, last = min(source_dates), max(source_dates)
    dates = [first + timedelta(days=offset) for offset in range((last - first).days + 1)]
    days, day_atoms, training_indices = [], [], []
    for index, day in enumerate(dates):
        incidence = daily_atoms[day]
        total = sum(incidence.values())
        source_rows = sum(daily_status[day].values())
        days.append({"date": day.isoformat(), "weekday": day.weekday(), "source_rows": source_rows,
                     "status_counts": dict(daily_status[day]), "eligible_requests": daily_eligible[day],
                     "valid_requests": total,
                     "valid_passengers": sum(atoms[atom][3] * n for atom, n in incidence.items()),
                     "coverage": "records_present" if source_rows else "no_source_rows"})
        day_atoms.append([[atom, n] for atom, n in sorted(incidence.items())])
        if source_rows:
            training_indices.append(index)
    by_weekday = []
    for weekday in range(7):
        calendar = [d for d in days if d["weekday"] == weekday]
        observed = [d for d in calendar if d["source_rows"]]
        by_weekday.append({"weekday": weekday, "calendar_days": len(calendar),
                           "source_present_days": len(observed),
                           "positive_demand_days": sum(d["valid_requests"] > 0 for d in observed),
                           "source_rows": sum(d["source_rows"] for d in calendar),
                           "eligible_requests": sum(d["eligible_requests"] for d in calendar),
                           "valid_requests": sum(d["valid_requests"] for d in calendar),
                           "observed_day_request_distribution": _distribution(d["valid_requests"] for d in observed)})
    party_counts, bin_counts = Counter(), Counter()
    for origin, destination, time_bin, passengers, n in atoms:
        party_counts[passengers] += n
        bin_counts[time_bin] += n
    counts.update(unique_locations=len(locations), joint_atoms=len(atoms), calendar_days=len(days),
                  source_present_days=len(training_indices),
                  positive_demand_days=sum(day["valid_requests"] > 0 for day in days))
    return {
        "schema_version": 1, "kind": "ecolane_annual_empirical", "bin_seconds": bin_seconds,
        "coordinate_decimals": coordinate_decimals,
        "source": {"date_start": first.isoformat(), "date_end": last.isoformat()},
        "counts": dict(counts), "source_status_counts": dict(statuses), "pickup_time_basis_counts": dict(basis_counts),
        "locations": locations, "atoms": atoms, "atom_metrics": atom_metrics,
        "days": days, "day_atoms": day_atoms, "training_day_indices": training_indices,
        "summary": {
            "observed_day_requests": _distribution(days[i]["valid_requests"] for i in training_indices),
            "positive_day_requests": _distribution(day["valid_requests"] for day in days if day["valid_requests"] > 0),
            "calendar_day_requests": _distribution(day["valid_requests"] for day in days),
            "observed_day_passengers": _distribution(days[i]["valid_passengers"] for i in training_indices),
            "weekday_coverage": by_weekday,
            "party_size_counts": [[party, n] for party, n in sorted(party_counts.items())],
            "time_bin_counts": [[time_bin, n] for time_bin, n in sorted(bin_counts.items())],
            "source_calibration": {metric: _distribution(values) for metric, values in metric_values.items()}},
        "definitions": {
            "locations": "Index-addressed [longitude, latitude] pairs rounded to coordinate_decimals; no addresses or location names.",
            "atoms": "Each [origin_index, destination_index, time_bin, passengers, count] is a joint empirical OD/time-of-day/party-size group. The bin represents [bin*bin_seconds, (bin+1)*bin_seconds).",
            "day_atoms": "Sparse [atom_index, count] pairs for each calendar day, aligned with days. Recompute retained daily totals after road/capacity filters.",
            "training_day_indices": "Calendar-day indices with at least one original source record, including observed days with zero eligible requests. Absent dates are not inserted as observed zero demand.",
            "daily_moments": "Empirical population standard deviation and CV (std / mean), with separate observed-day, positive-day and whole-calendar denominators.",
            "atom_metrics": "Per-joint-group n and sum for completed-trip source measures. These support mapped-cohort means, not mapped medians or invented simulated outcomes.",
            "time_basis": "Requested pickup, otherwise earliest pickup, otherwise promised pickup; booking Order Time is not used.",
            "capacity": "Prepared atoms retain every valid positive source party size. Runtime applies the configured vehicle capacity and reports exclusions.",
            "generation": "A pooled annual joint profile can generate every simulation day. Original source dates describe training coverage, not a calendar replay."},
        "limitations": [
            "Completed and documented supply-issue records form eligible demand. The workbook contains no supply-side failure category, so unmet demand is not reconstructed.",
            "Source days without records are missing coverage, not proven zero demand. Weekends are sparse; generating all simulation days from a pooled profile is an explicit modeling assumption.",
            "Within-bin sampling introduces time jitter. Spatial/time/party correlations between joint groups are preserved; exact individual schedules and sequence dependencies are not.",
            "Locations are rounded geographic coordinates needed for mapping. The artifact omits original customer/request/run/vehicle IDs, addresses, notes and telephone numbers; it is not a guarantee of geographic anonymity.",
            "Annual measurements span July 2022-June 2023, whereas the supplied fixed-service timetable represents a specific GTFS version. The generated scenario is not a simultaneous historical replay.",
            "Mapping and vehicle-capacity filters change the retained mean and variability; recompute them from day_atoms and training_day_indices before generating demand."]}


def prepare_annual(workbook, output, *, bin_seconds=900, coordinate_decimals=5):
    """Write the complete original year's aggregated model and integrity manifest."""
    try:
        import openpyxl
    except ImportError as exc:
        raise RuntimeError("Annual preparation requires openpyxl; runtime uses the prepared JSON") from exc
    workbook, output = Path(workbook), Path(output)
    book = openpyxl.load_workbook(workbook, read_only=True, data_only=True)
    try:
        iterator = book[SHEET_NAME].iter_rows(values_only=True)
        header = next(iterator)
        missing = set(SOURCE_FIELDS) - set(header)
        if missing:
            raise ValueError(f"Original workbook is missing columns: {sorted(missing)}")
        indexes = {name: header.index(name) for name in SOURCE_FIELDS}
        rows = ({name: values[index] for name, index in indexes.items()} for values in iterator)
        model = aggregate_annual_rows(rows, bin_seconds=bin_seconds, coordinate_decimals=coordinate_decimals)
    finally:
        book.close()
    with workbook.open("rb") as source:
        source_hash = hashlib.file_digest(source, "sha256").hexdigest()
    model["source"].update(filename=workbook.name, sheet=SHEET_NAME, sha256=source_hash, selected_columns=SOURCE_FIELDS)
    output.parent.mkdir(parents=True, exist_ok=True)
    temporary = output.with_suffix(output.suffix + ".preparing")
    temporary.write_text(json.dumps(model, separators=(",", ":"), allow_nan=False) + "\n", encoding="utf-8")
    with temporary.open("rb") as prepared:
        output_hash = hashlib.file_digest(prepared, "sha256").hexdigest()
    temporary.replace(output)
    manifest = {"schema_version": 1, "kind": model["kind"], "source": model["source"],
                "output": {"filename": output.name, "sha256": output_hash, "bytes": output.stat().st_size},
                "counts": model["counts"], "source_status_counts": model["source_status_counts"],
                "summary": model["summary"], "definitions": model["definitions"], "limitations": model["limitations"]}
    output.with_suffix(".manifest.json").write_text(json.dumps(manifest, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    return manifest


def prepare(workbook, output, start_date="2023-05-15", end_date="2023-06-30"):
    """Read one original workbook, write one normalized CSV and an audit manifest."""
    try:
        import openpyxl
    except ImportError as exc:
        raise RuntimeError("Preparation requires openpyxl; the dashboard itself reads only the bundled CSV") from exc
    workbook, output = Path(workbook), Path(output)
    start, end = date.fromisoformat(start_date), date.fromisoformat(end_date)
    if end < start:
        raise ValueError("end_date must be on or after start_date")
    output.parent.mkdir(parents=True, exist_ok=True)
    temporary_output = output.with_suffix(output.suffix + ".preparing")
    book = openpyxl.load_workbook(workbook, read_only=True, data_only=True)
    try:
        sheet = book[SHEET_NAME]
        iterator = sheet.iter_rows(values_only=True)
        header = next(iterator)
        missing = set(SOURCE_FIELDS) - set(header)
        if missing:
            raise ValueError(f"Original workbook is missing columns: {sorted(missing)}")
        indexes = {name: header.index(name) for name in SOURCE_FIELDS}
        counts, statuses, selected_statuses, basis_counts, quality = Counter(), Counter(), Counter(), Counter(), Counter()
        source_daily, retained_daily = defaultdict(Counter), defaultdict(Counter)
        source_dates, seen_ids, run_tokens = set(), set(), {}
        with temporary_output.open("w", encoding="utf-8", newline="") as target:
            writer = csv.DictWriter(target, fieldnames=FIELDS)
            writer.writeheader()
            for source_row in iterator:
                counts["source_rows"] += 1
                row = {name: source_row[index] for name, index in indexes.items()}
                day = _date(row["Trip Date"])
                group = status_group(row["Trip Status"])
                statuses[group] += 1
                if day is None:
                    counts["excluded_invalid_date"] += 1
                    continue
                source_dates.add(day)
                source_daily[day.isoformat()][group] += 1
                source_id = row["Trip ID"]
                if source_id is not None:
                    if source_id in seen_ids:
                        counts["excluded_duplicate_trip_id"] += 1
                        continue
                    seen_ids.add(source_id)
                if not start <= day <= end:
                    counts["excluded_outside_extract_dates"] += 1
                    continue
                raw_run = row.get("Run ID")
                token = ""
                if raw_run is not None:
                    if raw_run not in run_tokens:
                        run_tokens[raw_run] = f"run-{len(run_tokens) + 1:04d}"
                    token = run_tokens[raw_run]
                normalized = normalize_request(row, counts["source_rows"], token)
                writer.writerow(normalized)
                counts["exported_rows"] += 1
                selected_statuses[group] += 1
                retained_daily[day.isoformat()][group] += 1
                basis_counts[normalized["pickup_time_basis"]] += 1
                for key in ("pickup_time", "passengers", "actual_trip_minutes", "direct_estimated_minutes",
                            "detour_ratio", "pickup_lateness_minutes", "source_pickup_otp_minutes"):
                    if normalized[key] not in (None, ""):
                        quality[f"{key}_available"] += 1
    finally:
        book.close()
    with workbook.open("rb") as source:
        source_hash = hashlib.file_digest(source, "sha256").hexdigest()
    with temporary_output.open("rb") as prepared:
        output_hash = hashlib.file_digest(prepared, "sha256").hexdigest()
    temporary_output.replace(output)
    dates = [start + timedelta(days=offset) for offset in range((end - start).days + 1)]
    manifest = {
        "schema_version": 1, "source": {"filename": workbook.name, "sheet": SHEET_NAME,
                                            "sha256": source_hash, "selected_columns": SOURCE_FIELDS,
                                            "date_start": min(source_dates).isoformat(),
                                            "date_end": max(source_dates).isoformat()},
        "output": {"filename": output.name, "sha256": output_hash, "bytes": output.stat().st_size,
                   "date_start": start.isoformat(), "date_end": end.isoformat()},
        "counts": dict(counts), "source_status_counts": dict(statuses),
        "exported_status_counts": dict(selected_statuses), "pickup_time_basis_counts": dict(basis_counts),
        "quality": dict(quality),
        "daily": [{"service_date": day.isoformat(), "source_rows": sum(source_daily[day.isoformat()].values()),
                   "source_status_counts": dict(source_daily[day.isoformat()]),
                   "exported_rows": sum(retained_daily[day.isoformat()].values()),
                   "exported_status_counts": dict(retained_daily[day.isoformat()])} for day in dates],
        "definitions": {
            "pickup_time": "Requested Pick-up Time, else Earliest Pick-up, else Promised Pick-up Time; desired service clock, not booking Order Time.",
            "passengers": "Total Passengers, a positive source integer. Missing/invalid values remain blank; no invented passenger count.",
            "actual_trip_minutes": "Positive Trip Act. OB-time (minutes), completed trips only; explicitly reported onboard time.",
            "actual_trip_duration_minutes": "Positive Actual Trip Duration, completed trips only; retained separately from onboard time.",
            "direct_estimated_minutes": "Positive Direct Estimated Duration from the workbook.",
            "detour_ratio": "Reported onboard minutes / source direct estimated minutes, completed trips with both values.",
            "pickup_lateness_minutes": "Reported pickup arrival minus selected desired service clock, signed minutes; NOT booking-to-pickup waiting time.",
            "source_pickup_otp_minutes": "Workbook Pick-up OTP (minutes), kept separately because its reference window differs from desired pickup.",
            "status_group": "Completed and supply_issue are potential replay demand; cancel/no_show are excluded by the simulator importer. Unknown statuses are not inferred.",
            "request_id": "Anonymous source-row token; original Trip ID is used only for duplicate detection and is never exported.",
            "run_id": "Anonymous sequential token used for fleet-starting assumptions; original Run ID is never exported."},
        "limitations": [
            "The original workbook contains completed, canceled and no-show records; no supply-side failure category is present. Completed-only replay does not measure unmet demand.",
            "A date with zero source rows means no recorded demand in this workbook; it does not prove that real demand was zero.",
            "Booking Order Time can precede travel by days and is not used as a same-day request arrival.",
            "Requested and earliest pickup times differ from the previous derived CSV's actual/scheduled departure proxy.",
            "Selected fields omit customer IDs, addresses, phone numbers, notes and original run/vehicle IDs. Locations are retained for simulation mapping.",
            "One canonical workbook is read. Identical Data/Data and Transit/Transit mirrors and their archives are not concatenated."]}
    output.with_suffix(".manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    return manifest


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--transit-data", type=Path, required=True)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--annual", action="store_true", help="Prepare the entire original year's joint empirical model")
    parser.add_argument("--bin-seconds", type=int, default=900, help="Time-of-day bin width for annual aggregation")
    parser.add_argument("--start-date", default="2023-05-15")
    parser.add_argument("--end-date", default="2023-06-30")
    args = parser.parse_args()
    output = args.output or Path(__file__).with_name("baseline_data") / "paratransit_process" / (
        "annual_demand_model.json" if args.annual else "ecolane_requests.csv")
    if args.annual:
        result = prepare_annual(find_workbook(args.transit_data), output, bin_seconds=args.bin_seconds)
    else:
        result = prepare(find_workbook(args.transit_data), output, args.start_date, args.end_date)
    print(json.dumps({"output": result["output"], "counts": result["counts"]}, indent=2))


if __name__ == "__main__":
    main()
