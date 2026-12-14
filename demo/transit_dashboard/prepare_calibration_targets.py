"""Prepare a separate empirical calibration cohort and exact lateness targets.

Reads the original workbook without modification. No source identifiers, free
text, addresses or individual coordinates enter the target file. The demand
model uses anonymous joint OD/time/party groups like the ordinary annual model.
"""
from __future__ import annotations

import argparse
from collections import Counter
import hashlib
import json
import math
from pathlib import Path
from demo import HPC_ROOT
import statistics

from demo.transit_dashboard.prepare_baseline_data import (
    SHEET_NAME, SOURCE_FIELDS, _date, _seconds, aggregate_annual_rows, find_workbook,
    normalize_request, status_group,
)

DEFAULT_OUTPUT = Path(__file__).resolve().parent / "baseline_data" / "calibration"
DEFAULT_MODEL = DEFAULT_OUTPUT.parent / "paratransit_process" / "calibration_demand_model.json"
DEFAULT_NETWORK = HPC_ROOT / "data/Birmingham/facility/road/birmingham_transit_connected.net.xml"


def calibration_status(row):
    """A request-attempt proxy, not a classification of all actual unmet demand."""
    status = status_group(row.get("Trip Status"))
    if status == "completed":
        return "completed"
    if status == "cancel" and str(row.get("Cancel Type") or "").strip() == "Denial":
        return "supply_issue"
    return status if status in {"cancel", "no_show"} else "unknown"


def _valid_record(record):
    if record is None or not record["pickup_time"] or not 0 <= _seconds(record["pickup_time"]) < 86400:
        return False
    if record["passengers"] is None:
        return False
    for prefix in ("pickup", "dropoff"):
        lon, lat = record[f"{prefix}_lon"], record[f"{prefix}_lat"]
        if lon is None or lat is None or not -180 <= lon <= 180 or not -90 <= lat <= 90:
            return False
    return True


def _signature(record, bin_seconds, decimals):
    return (round(record["pickup_lon"], decimals), round(record["pickup_lat"], decimals),
            round(record["dropoff_lon"], decimals), round(record["dropoff_lat"], decimals),
            _seconds(record["pickup_time"]) // bin_seconds, record["passengers"])


def _frequencies(values):
    ordered = sorted(values)
    return {"values_seconds": ordered, "counts": [values[value] for value in ordered],
            "sample_count": sum(values.values())}


def _mean(counter):
    n = sum(counter.values())
    return sum(value * count for value, count in counter.items()) / n if n else None


def aggregate_calibration_rows(rows, map_location, *, bin_seconds=900, coordinate_decimals=5):
    """Return portable model/targets using the exact runtime mapping predicate.

    Source IDs are used transiently for duplicate-ID checks only. Distinct IDs
    remain distinct request attempts even if a customer rebooks the same trip.
    """
    observations, raw_statuses, cancel_types, seen = [], Counter(), Counter(), set()

    def source_rows():
        for ordinal, row in enumerate(rows, 1):
            raw_statuses[str(row.get("Trip Status") or "")] += 1
            if status_group(row.get("Trip Status")) == "cancel":
                cancel_types[str(row.get("Cancel Type") or "")] += 1
            identifier = row.get("Trip ID")
            valid_date = _date(row.get("Trip Date")) is not None
            duplicate = valid_date and identifier is not None and identifier in seen
            if valid_date and identifier is not None:
                seen.add(identifier)
            classification = calibration_status(row)
            if not duplicate and classification in {"completed", "supply_issue"}:
                record = normalize_request(row, ordinal)
                if _valid_record(record):
                    late = record["pickup_lateness_minutes"]
                    observations.append((_signature(record, bin_seconds, coordinate_decimals), classification,
                                         None if late is None else round(late * 60)))
            yield row

    model = aggregate_annual_rows(source_rows(), bin_seconds=bin_seconds,
                                  coordinate_decimals=coordinate_decimals,
                                  classify_status=calibration_status)
    model["kind"] = "ecolane_annual_calibration_empirical"
    model["definitions"]["eligible_demand"] = (
        "Original completed records plus original canceled records whose Cancel Type is exactly Denial. "
        "Unit: distinct source Trip-ID request attempts, not unique journeys. Other cancellations, "
        "External Reject and no-shows are excluded. No source IDs are exported.")
    model["source_audit"] = {"original_status_counts": dict(raw_statuses),
                             "original_cancel_type_counts": dict(cancel_types)}
    model["limitations"] = [text for text in model["limitations"] if "no supply-side failure category" not in text]
    model["limitations"].extend([
        "The observed service reference is a narrow recorded completion/Denial proxy, not a population-wide true service rate or a census of all provider failures.",
        "Distinct source IDs can represent revised or rebooked travel. No deduplication by customer, OD or requested time is inferred; only repeated original Trip IDs are removed.",
        "Nonnegative pickup lateness is a user-authorized calibration proxy. Early pickups are clipped to zero, with their count and signed empirical distribution retained; this is not booking-to-pickup waiting time.",
    ])
    # Apply the runtime's capacity, mapping and same-zone predicates to source
    # groups. prepare() verifies totals and day moments against the shared loader.
    mapped = []
    for location in model["locations"]:
        try:
            mapped.append(map_location(*location))
        except (TypeError, ValueError, OverflowError):
            mapped.append(None)
    accepted, filters = {}, Counter()
    from demo.transit_dashboard.annual_demand import PARATRANSIT_CAPACITY
    for index, (origin, destination, time_bin, passengers, n) in enumerate(model["atoms"]):
        if passengers > PARATRANSIT_CAPACITY:
            filters["excluded_party_over_capacity"] += n
            continue
        points = [mapped[origin], mapped[destination]]
        if any(point is None for point in points):
            filters["excluded_unmapped_or_invalid_od"] += n
            continue
        keys = [(point["road_id"], round(point["x"] / 20), round(point["y"] / 20)) for point in points]
        if keys[0] == keys[1]:
            filters["excluded_same_zone"] += n
            continue
        signature = (*model["locations"][origin], *model["locations"][destination], time_bin, passengers)
        accepted[signature] = index
    signed, nonnegative, passenger_nonnegative = Counter(), Counter(), Counter()
    outcome, outcome_passengers, retained_by_atom = Counter(), Counter(), Counter()
    for signature, classification, lateness in observations:
        if signature not in accepted:
            continue
        retained_by_atom[accepted[signature]] += 1
        outcome[classification] += 1
        outcome_passengers[classification] += signature[-1]
        if classification == "completed" and lateness is not None:
            signed[lateness] += 1
            nonnegative[max(0, lateness)] += 1
            passenger_nonnegative[max(0, lateness)] += signature[-1]
    expected = {index: model["atoms"][index][4] for index in accepted.values()}
    if dict(retained_by_atom) != expected:
        raise ValueError("Mapped target observations do not reconcile with calibration demand atoms")
    total, completed = sum(outcome.values()), outcome["completed"]
    if not total or not completed or not nonnegative:
        raise ValueError("The mapped cohort has no usable completed pickup-lateness observations")
    daily = [sum(n for index, n in model["day_atoms"][day] if index in expected)
             for day in model["training_day_indices"]]
    mean = statistics.mean(daily)
    target = {
        "schema_version": 1, "status": "ready", "source": {},
        "cohort": {"unit": "request_attempt", "eligible_source_requests": model["counts"]["valid_requests"],
                   "retained_requests": total, "retained_completed": completed,
                   "retained_explicit_denials": outcome["supply_issue"],
                   "retained_passengers": sum(outcome_passengers.values()),
                   "outcome_passengers": dict(outcome_passengers), "filters": dict(filters),
                   "vehicle_capacity": PARATRANSIT_CAPACITY, "training_day_count": len(daily),
                   "mean_requests_per_day": mean, "daily_cv": statistics.pstdev(daily) / mean,
                   "eligibility_definition": model["definitions"]["eligible_demand"]},
        "waiting_reference": {"metric": "nonnegative_pickup_lateness_seconds", "weighting": "request",
                              **_frequencies(nonnegative), "mean_seconds": _mean(nonnegative),
                              "early_pickup_count": sum(n for value, n in signed.items() if value < 0),
                              "zero_or_early_pickup_count": nonnegative[0],
                              "missing_completed_lateness": completed - sum(nonnegative.values()),
                              "definition": "max(0, reported pickup arrival minus desired pickup), seconds, completed request attempts. Desired pickup is requested, otherwise earliest, otherwise promised. Signed differences crossing midnight are adjusted only when their absolute gap exceeds 12 hours. Early pickups are clipped to zero. This is pickup lateness, not booking-to-pickup waiting time.",
                              "signed_reference": {**_frequencies(signed), "mean_seconds": _mean(signed)},
                              "passenger_weighted_reference": {**_frequencies(passenger_nonnegative),
                                                                "mean_seconds": _mean(passenger_nonnegative)}},
        "service_reference": {"metric": "recorded_completion_denial_rate", "rate": completed / total,
                              "weighting": "request", "numerator": "completed",
                              "denominator": "completed_plus_explicit_denial", "completed": completed,
                              "denied": outcome["supply_issue"], "eligible": total,
                              "definition": "Mapped completed request-attempt records / (mapped completed + canceled records explicitly coded Denial). Distinct original Trip IDs count separately. This narrow recorded proxy is not a population-wide true service rate."},
        "recommended_tolerances": {"waiting_wasserstein_seconds": 180,
                                   "service_rate_absolute_gap": .05, "diagnostic_cdf_max_gap": .15,
                                   "basis": "Declared engineering thresholds chosen before parameter trials: exact Wasserstein-1 <= 180 seconds (three minutes mean absolute quantile gap), and recorded service-rate absolute gap <= 0.05. Exact CDF maximum gap is a reported diagnostic, not an acceptance gate. No smoothing removes the observed zero mass or tail; thresholds are not estimates derived from the source data."},
        "limitations": model["limitations"],
    }
    return model, target


def network_mapper(network_file, max_snap_m=500):
    from demo.transit_dashboard.baseline import _main_component, _projector, _RoadSnapper
    from demo.transit_dashboard.helpers.transit import load_network
    if not math.isfinite(max_snap_m) or max_snap_m <= 0:
        raise ValueError("max_snap_m must be positive and finite")
    roads = {road["id"]: road for road in load_network(network_file)}
    transform, snapper = _projector(network_file), _RoadSnapper(_main_component(roads), max_snap_m)

    def mapped(lon, lat):
        if not math.isfinite(lon) or not math.isfinite(lat) or not -180 <= lon <= 180 or not -90 <= lat <= 90:
            raise ValueError("Invalid geographic coordinate")
        x, y = transform.transform(lon, lat, errcheck=True)
        point = snapper.snap(x, y)
        if point["distance_m"] > max_snap_m:
            raise ValueError("Outside the mapped network")
        return {**point, "snap_distance_m": point["distance_m"]}
    return mapped


def _write_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".preparing")
    temporary.write_text(json.dumps(value, separators=(",", ":"), ensure_ascii=False), encoding="utf-8")
    temporary.replace(path)


def prepare(workbook, network_file, target_path=DEFAULT_OUTPUT / "targets.json",
            model_path=DEFAULT_MODEL, max_snap_m=500):
    from openpyxl import load_workbook
    workbook, network_file = Path(workbook), Path(network_file)
    fields = [*SOURCE_FIELDS, "Cancel Type"]
    book = load_workbook(workbook, read_only=True, data_only=True)
    try:
        rows = book[SHEET_NAME].iter_rows(values_only=True)
        header = list(next(rows))
        missing = set(fields) - set(header)
        if missing:
            raise ValueError("Missing source fields: " + ", ".join(sorted(missing)))
        indices = {field: header.index(field) for field in fields}
        model, target = aggregate_calibration_rows(
            ({field: values[index] for field, index in indices.items()} for values in rows),
            network_mapper(network_file, max_snap_m))
    finally:
        book.close()
    source = {"filename": workbook.name, "sheet": SHEET_NAME,
              "sha256": hashlib.sha256(workbook.read_bytes()).hexdigest(),
              "date_start": model["source"]["date_start"], "date_end": model["source"]["date_end"],
              "selected_columns": fields}
    model["source"] = source
    target["source"] = source
    target["source_audit"] = model["source_audit"]
    target["network"] = {"filename": network_file.name,
                         "sha256": hashlib.sha256(network_file.read_bytes()).hexdigest(),
                         "max_snap_m": max_snap_m, "road_component": "largest strongly connected stop-eligible component",
                         "coordinate_decimals": model["coordinate_decimals"]}
    _write_json(model_path, model)
    target["demand_model"] = {"filename": Path(model_path).name,
                              "path": "paratransit_process/" + Path(model_path).name,
                              "sha256": hashlib.sha256(Path(model_path).read_bytes()).hexdigest()}
    # Verify the independent target selection against the shared runtime loader.
    from demo.transit_dashboard.annual_demand import load_annual_model
    runtime = load_annual_model(model_path, network_mapper(network_file, max_snap_m))["audit"]
    if runtime["retained_requests"] != target["cohort"]["retained_requests"]:
        raise ValueError("Target cohort does not match the runtime demand cohort")
    if not math.isclose(runtime["empirical_mean_requests_per_day"], target["cohort"]["mean_requests_per_day"]):
        raise ValueError("Target daily denominator does not match the runtime demand model")
    _write_json(target_path, target)
    return target


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--transit-data", required=True)
    parser.add_argument("--network-file", type=Path, default=DEFAULT_NETWORK)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT / "targets.json")
    parser.add_argument("--demand-model-output", type=Path, default=DEFAULT_MODEL)
    parser.add_argument("--max-snap-m", type=float, default=500)
    args = parser.parse_args(argv)
    target = prepare(find_workbook(args.transit_data), args.network_file, args.output,
                     args.demand_model_output, args.max_snap_m)
    print(json.dumps({"target_path": str(args.output), "demand_model_path": str(args.demand_model_output),
                      "cohort": target["cohort"], "service_rate": target["service_reference"]["rate"],
                      "lateness_mean_seconds": target["waiting_reference"]["mean_seconds"],
                      "early_pickups": target["waiting_reference"]["early_pickup_count"]}, indent=2))


if __name__ == "__main__":
    main()
