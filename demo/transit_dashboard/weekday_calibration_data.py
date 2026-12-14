"""Audit weekday service denominators and exact pickup-lateness references.

This is read-only processing of the original Ecolane workbook. The optional
all-status demand artifact is an explicit reduced-form demand assumption: an
administrative cancellation is not thereby identified as queue abandonment.
Only aggregate groups, dates and anonymous OD coordinates are exported.
"""
from __future__ import annotations

import argparse
import copy
from collections import Counter, defaultdict
from datetime import datetime, time, timedelta
import hashlib
import json
import math
from pathlib import Path
import statistics

from .prepare_baseline_data import (
    SOURCE_FIELDS, SHEET_NAME, _date, _seconds, aggregate_annual_rows,
    find_workbook, normalize_request, status_group, _distribution,
)
from .prepare_calibration_targets import network_mapper, DEFAULT_NETWORK

DEFAULT_DATA = Path(r"D:\OneDrive\OneDrive - purdue.edu\1_Project\Co-E3T\Transit_data")
DEFAULT_OUTPUT = Path("output/transit_weekday_calibration_20261206/data_audit.json")


def sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def frequency(counter):
    vals = sorted(counter)
    n = sum(counter.values())
    c = 0
    cdf = []
    for value in vals:
        c += counter[value]
        cdf.append(c / n if n else 0)
    return {"unit": "seconds", "values_seconds": vals,
            "counts": [counter[v] for v in vals], "cdf": cdf,
            "n": n, "mean_seconds": sum(v * counter[v] for v in vals) / n if n else None}


def summarize(records):
    outcomes, passengers, reasons = Counter(), Counter(), Counter()
    daily = defaultdict(lambda: {"requests": Counter(), "passengers": Counter()})
    waits, p_waits = Counter(), Counter()
    cancel_clock = defaultdict(Counter)
    hourly = defaultdict(Counter)
    for r in records:
        outcome, party, day = r["status"], r["passengers"], r["date"]
        outcomes[outcome] += 1
        if party is not None:
            passengers[outcome] += party
        daily[day]["requests"][outcome] += 1
        if party is not None:
            daily[day]["passengers"][outcome] += party
        if outcome == "completed" and r["lateness_seconds"] is not None:
            waits[max(0, r["lateness_seconds"])] += 1
            if party is not None:
                p_waits[max(0, r["lateness_seconds"])] += party
        if r["pickup_seconds"] is not None:
            hourly[datetime.fromisoformat(day).weekday()][r["pickup_seconds"] // 3600] += 1
        if outcome == "cancel":
            reason = r["cancel_reason"]
            reasons[reason] += 1
            dt = r["cancel_elapsed_seconds"]
            label = "missing_timestamp" if dt is None else "before_desired_pickup" if dt < 0 else "at_or_after_desired_pickup"
            cancel_clock[reason][label] += 1
            if r["arrival_precedes_cancel"]:
                cancel_clock[reason]["arrival_precedes_cancel"] += 1
    total, total_p = sum(outcomes.values()), sum(passengers.values())
    dates = sorted(daily)
    daily_rows = [{"date": d, "weekday": datetime.fromisoformat(d).weekday(),
                   "request_counts": dict(daily[d]["requests"]),
                   "passenger_counts": dict(daily[d]["passengers"])} for d in dates]
    weekdays = []
    for wd in range(5):
        dd = [r for r in daily_rows if r["weekday"] == wd]
        rq = [sum(r["request_counts"].values()) for r in dd]
        pp = [sum(r["passenger_counts"].values()) for r in dd]
        completed = sum(r["request_counts"].get("completed", 0) for r in dd)
        cp = sum(r["passenger_counts"].get("completed", 0) for r in dd)
        weekdays.append({"weekday": wd, "name": ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday"][wd],
                         "source_present_days": len(dd), "requests": sum(rq), "passengers": sum(pp),
                         "mean_requests_per_day": statistics.mean(rq) if rq else None,
                         "std_requests_per_day": statistics.pstdev(rq) if rq else None,
                         "request_service_rate": completed / sum(rq) if sum(rq) else None,
                         "passenger_service_rate": cp / sum(pp) if sum(pp) else None,
                         "hourly_requests": [hourly[wd][h] for h in range(24)]})
    return {"requests": total, "passengers_with_valid_party_size": total_p,
            "missing_party_size_requests": sum(r["passengers"] is None for r in records),
            "request_status_counts": dict(outcomes), "passenger_status_counts": dict(passengers),
            "request_service_rate": outcomes["completed"] / total if total else None,
            "request_unserved_rate": 1 - outcomes["completed"] / total if total else None,
            "passenger_service_rate": passengers["completed"] / total_p if total_p else None,
            "passenger_unserved_rate": 1 - passengers["completed"] / total_p if total_p else None,
            "completed_lateness": frequency(waits), "completed_lateness_passenger_weighted": frequency(p_waits),
            "cancel_reasons": dict(reasons), "cancel_timing": {k: dict(v) for k, v in cancel_clock.items()},
            "daily": daily_rows, "weekdays": weekdays}


def date_subset(model, start, end):
    """Rebuild OD, clock-time and volume weights from only the selected dates.

    Source atom metrics are pooled across the original year and cannot be
    divided without the raw workbook; omit them rather than leak other dates.
    Exact split-specific lateness CDFs remain in the separate data audit.
    """
    result = copy.deepcopy(model)
    indices = [i for i, day in enumerate(model["days"]) if start <= day["date"] <= end]
    days = [copy.deepcopy(model["days"][i]) for i in indices]
    if not days:
        raise ValueError("Date subset contains no calendar days")
    weights = Counter()
    for i in indices:
        weights.update(dict(model["day_atoms"][i]))
    active_atoms = sorted(weights)
    atom_ids = {old: new for new, old in enumerate(active_atoms)}
    active_locations = sorted({loc for i in active_atoms for loc in model["atoms"][i][:2]})
    location_ids = {old: new for new, old in enumerate(active_locations)}
    atoms = [[location_ids[model["atoms"][i][0]], location_ids[model["atoms"][i][1]],
              *model["atoms"][i][2:4], weights[i]] for i in active_atoms]
    result.update(locations=[model["locations"][i] for i in active_locations], atoms=atoms,
                  days=days, day_atoms=[[[atom_ids[a], n] for a, n in model["day_atoms"][i]] for i in indices],
                  training_day_indices=[i for i, day in enumerate(days) if day["source_rows"]],
                  atom_metrics=[{} for _ in atoms], pickup_time_basis_counts={})
    source_status = Counter()
    for day in days:
        source_status.update(day["status_counts"])
    result["source_status_counts"] = dict(source_status)
    result["source"].update(date_start=days[0]["date"], date_end=days[-1]["date"],
                            start=days[0]["date"], end=days[-1]["date"],
                            temporal_subset={"start": start, "end": end,
                                             "weight_basis": "Only source records inside this inclusive date interval"})
    observed = [day for day in days if day["source_rows"]]
    result["counts"] = {"source_rows": sum(d["source_rows"] for d in days),
                        "eligible_source_requests": sum(d["eligible_requests"] for d in days),
                        "valid_requests": sum(a[4] for a in atoms),
                        "valid_passengers": sum(a[3] * a[4] for a in atoms),
                        "unique_locations": len(active_locations), "joint_atoms": len(atoms),
                        "calendar_days": len(days), "source_present_days": len(observed),
                        "positive_demand_days": sum(d["valid_requests"] > 0 for d in days)}
    party, bins = Counter(), Counter()
    for _, _, time_bin, passengers, count in atoms:
        party[passengers] += count
        bins[time_bin] += count
    weekday_coverage = []
    for weekday in range(7):
        calendar = [d for d in days if d["weekday"] == weekday]
        present = [d for d in calendar if d["source_rows"]]
        weekday_coverage.append({"weekday": weekday, "calendar_days": len(calendar),
            "source_present_days": len(present),
            "positive_demand_days": sum(d["valid_requests"] > 0 for d in present),
            **{key: sum(d[key] for d in calendar) for key in ("source_rows", "eligible_requests", "valid_requests")},
            "observed_day_request_distribution": _distribution(d["valid_requests"] for d in present)})
    result["summary"] = {
        "observed_day_requests": _distribution(d["valid_requests"] for d in observed),
        "positive_day_requests": _distribution(d["valid_requests"] for d in days if d["valid_requests"] > 0),
        "calendar_day_requests": _distribution(d["valid_requests"] for d in days),
        "observed_day_passengers": _distribution(d["valid_passengers"] for d in observed),
        "weekday_coverage": weekday_coverage,
        "party_size_counts": sorted([key, value] for key, value in party.items()),
        "time_bin_counts": sorted([key, value] for key, value in bins.items()),
        "source_calibration": {},
        "split_metrics_note": "Pooled annual atom metrics and pickup-time basis counts are omitted. Exact source-date-specific completed lateness CDFs are supplied by data_audit.json."}
    assert sum(sum(n for _, n in row) for row in result["day_atoms"]) == sum(a[4] for a in atoms)
    return result


def write_subsets(model, output):
    paths = {}
    for name, start, end in (("train", "2022-07-01", "2023-03-31"),
                             ("holdout", "2023-04-01", "2023-06-30")):
        subset = date_subset(model, start, end)
        path = Path(output).with_name(Path(output).stem + f".demand_model.{name}.json")
        path.write_text(json.dumps(subset, separators=(",", ":")), encoding="utf-8")
        paths[name] = {"path": str(path), "sha256": sha256(path), "source": subset["source"],
                       "counts": subset["counts"]}
    return paths


def prepare(data_root, network_file, output):
    from openpyxl import load_workbook
    workbook = find_workbook(data_root)
    print("Reading weekday Ecolane source", flush=True)
    book = load_workbook(workbook, read_only=True, data_only=True)
    records, seen = [], set()
    audit = Counter()
    fields = list(dict.fromkeys([*SOURCE_FIELDS, "Cancel Type", "Cancel Time"]))
    try:
        rows = book[SHEET_NAME].iter_rows(values_only=True)
        header = next(rows)
        positions = {k: header.index(k) for k in fields}

        def source_rows():
            for ordinal, values in enumerate(rows, 1):
                row = {k: values[i] for k, i in positions.items()}
                audit["raw_rows"] += 1
                day = _date(row.get("Trip Date"))
                if day is None:
                    audit["invalid_date"] += 1
                    continue
                if day.weekday() >= 5:
                    audit["weekend_rows"] += 1
                    continue
                trip_id = row.get("Trip ID")
                if trip_id is None or trip_id in seen:
                    audit["missing_or_duplicate_trip_id"] += 1
                    continue
                seen.add(trip_id)
                r = normalize_request(row, ordinal)
                group = status_group(row.get("Trip Status"))
                if group not in {"completed", "cancel", "no_show"}:
                    audit["other_status"] += 1
                    continue
                pickup = _seconds(r["pickup_time"]) if r["pickup_time"] else None
                late = r["pickup_lateness_minutes"]
                timestamp = row.get("Cancel Time")
                elapsed = ((timestamp - datetime.combine(day, time()) - timedelta(seconds=pickup)).total_seconds()
                           if isinstance(timestamp, datetime) and pickup is not None else None)
                actual = _seconds(r["actual_pickup_arrival_time"]) if r["actual_pickup_arrival_time"] else None
                signature = None
                coords = [r[k] for k in ("pickup_lon", "pickup_lat", "dropoff_lon", "dropoff_lat")]
                if pickup is not None and r["passengers"] is not None and all(x is not None and math.isfinite(x) for x in coords):
                    signature = (*[round(x, 5) for x in coords], pickup // 900, r["passengers"])
                records.append({"date": day.isoformat(), "status": group, "passengers": r["passengers"],
                                "pickup_seconds": pickup, "signature": signature,
                                "lateness_seconds": round(late * 60) if late is not None else None,
                                "cancel_reason": str(row.get("Cancel Type") or "Unspecified").strip(),
                                "cancel_elapsed_seconds": elapsed,
                                "arrival_precedes_cancel": bool(elapsed is not None and actual is not None and actual <= pickup + elapsed)})
                yield row

        model = aggregate_annual_rows(source_rows(), classify_status=lambda r:
                                      "completed" if status_group(r.get("Trip Status")) == "completed" else "supply_issue")
    finally:
        book.close()
    print(f"Mapping {len(model['locations'])} anonymous source locations", flush=True)
    mapper = network_mapper(network_file)
    mapped = []
    for lon, lat in model["locations"]:
        try:
            mapped.append(mapper(lon, lat))
        except (TypeError, ValueError, OverflowError):
            mapped.append(None)
    accepted = {}
    filters = Counter()
    for i, (origin, dest, time_bin, party, n) in enumerate(model["atoms"]):
        if party > 6:
            filters["over_six_seats"] += n
            continue
        points = [mapped[origin], mapped[dest]]
        if any(p is None for p in points):
            filters["unmapped_od"] += n
            continue
        keys = [(p["road_id"], round(p["x"] / 20), round(p["y"] / 20)) for p in points]
        if keys[0] == keys[1]:
            filters["same_zone"] += n
            continue
        accepted[(*model["locations"][origin], *model["locations"][dest], time_bin, party)] = i
    retained = [r for r in records if r["signature"] in accepted]
    assert len(retained) == sum(model["atoms"][i][4] for i in accepted.values())
    full, mapped_summary = summarize(records), summarize(retained)
    models = {}
    for key, rr in (("full_source", records), ("mapped_six_seat", retained)):
        variants = {
            "all_recorded_attempts": rr,
            "exclude_correction_and_modified": [r for r in rr if r["status"] != "cancel" or r["cancel_reason"] not in {"Trip correction", "Modified"}],
            "exclude_correction_modified_renegotiation": [r for r in rr if r["status"] != "cancel" or r["cancel_reason"] not in {"Trip correction", "Modified", "Renegotiation"}],
            "completed_plus_explicit_denial": [r for r in rr if r["status"] == "completed" or (r["status"] == "cancel" and r["cancel_reason"] == "Denial")],
        }
        models[key] = {}
        for name, rr2 in variants.items():
            v = summarize(rr2)
            models[key][name] = {k: v[k] for k in ("requests", "passengers_with_valid_party_size", "request_service_rate", "request_unserved_rate", "passenger_service_rate", "passenger_unserved_rate", "request_status_counts", "passenger_status_counts")}
    source = {"workbook": workbook.name, "sheet": SHEET_NAME, "sha256": sha256(workbook),
              "start": "2022-07-01", "end": "2023-06-30", "weekday_only": True}
    result = {"schema_version": 1, "status": "audited", "source": source,
              "network": {"path": str(network_file), "sha256": sha256(network_file), "max_snap_m": 500, "capacity": 6},
              "audit": dict(audit), "mapping_filters": dict(filters), "full_source": full,
              "mapped_six_seat": mapped_summary, "denominator_sensitivity": models,
              "retrospective_split": {"train": summarize([r for r in retained if r["date"] < "2023-04-01"]),
                                      "holdout": summarize([r for r in retained if r["date"] >= "2023-04-01"]),
                                      "qualification": "Retrospective date split; these dates have already informed prior analyses and are not untouched confirmatory validation."},
              "identification": "All-status noncompletion is an administrative request-attempt outcome, not a measured waiting-time abandonment event. An effective patience law may match that aggregate only under an explicit reduced-form assumption.",
              "recommended_use": "Report exact mapped weekday request and passenger rates. Fit one cumulative waiting/patience process jointly to service rate and completed pickup-lateness distribution, freeze the fit, then apply the same law across all waiting stages of both policies. Distinguish fit quality from behavioral identification.",
              "waiting_definition": "max(0, reported pickup arrival minus desired pickup), with requested/earliest/promised precedence and existing >12-hour overnight adjustment. Request and passenger weights provided separately.",
              "censoring": "Completed pickups censor latent patience only under an unverified independent-censoring assumption. Pre-service cancellations cannot be assigned positive queue waiting times from these records.",
              "limits": ["Original Trip IDs identify attempts. Corrections or rebookings may duplicate a real journey, and no customer-linked deduplication is inferred.",
                         "Demand includes completed, canceled and no-show records only as a declared effective all-attempt scenario. Their cancel timestamps are not physical abandonment clocks.",
                         "The full source period has all 261 weekdays. Weekend records are excluded, not replayed as zero demand.",
                         "The 2025 bus supply and 2022–23 demand observations are not contemporaneous."]}
    output = Path(output)
    output.parent.mkdir(parents=True, exist_ok=True)
    model_path = output.with_name(output.stem + ".demand_model.json")
    model["kind"] = "ecolane_weekday_all_attempts_empirical"
    model["source"].update(source)
    model["definitions"]["eligible_demand"] = result["identification"]
    model["limitations"] = result["limits"]
    model["definitions"]["status_reclassification"] = "Completed source records retain completed; canceled and no-show records enter anonymous atoms as supply_issue so the runtime can sample all recorded attempts. Outcomes are not replayed or attached to sampled requests."
    model_path.write_text(json.dumps(model, separators=(",", ":")), encoding="utf-8")
    result["demand_model"] = {"path": str(model_path), "sha256": sha256(model_path), "mapping_count_checked": len(retained)}
    result["demand_model_subsets"] = write_subsets(model, output)
    output.write_text(json.dumps(result, indent=2), encoding="utf-8")
    return result


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--transit-data", type=Path, default=DEFAULT_DATA)
    p.add_argument("--network-file", type=Path, default=DEFAULT_NETWORK)
    p.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    p.add_argument("--split-existing", action="store_true", help="Rebuild date-only demand subsets from an existing audit without rereading the workbook")
    a = p.parse_args(argv)
    if a.split_existing:
        result = json.loads(a.output.read_text(encoding="utf-8"))
        model = json.loads(Path(result["demand_model"]["path"]).read_text(encoding="utf-8"))
        result["demand_model_subsets"] = write_subsets(model, a.output)
        a.output.write_text(json.dumps(result, indent=2), encoding="utf-8")
    else:
        result = prepare(a.transit_data, a.network_file, a.output)
    print(json.dumps({"output": str(a.output), "denominators": result["denominator_sensitivity"]}, indent=2))


if __name__ == "__main__":
    main()
