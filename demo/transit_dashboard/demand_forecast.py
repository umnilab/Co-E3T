"""Forecast later daily request volumes from strictly earlier observations.

This calendar regression is separate from the annual joint-trip sampler. Its
target is the recorded, eligible request population, not latent unmet demand.
Missing dates are excluded rather than imputed as zero. A chronological holdout
evaluates a fixed model against a weekday-mean baseline before the final model
is refit on all available observations preceding the requested forecast date.
"""
from __future__ import annotations

import argparse
from datetime import date, timedelta
import hashlib
import json
import math
from pathlib import Path

import numpy as np


MODEL_VERSION = "calendar_ridge_v1"
BASELINES = [
    {"id": "historical_mean", "label": "Historical mean", "definition": "Mean of all observed active days in the same pre-origin training window."},
    {"id": "weekday_mean", "label": "Weekday mean", "definition": "Mean of observed matching weekdays in the same pre-origin training window."},
    {"id": "last_weekday", "label": "Last observed weekday", "definition": "Most recent observed matching weekday before the origin, repeated through the fixed forecast horizon."},
    {"id": "recent_weekday", "label": "Recent 4 weekday mean", "definition": "Mean of the last four observed matching weekdays before the origin, or all available if fewer than four."},
]
WEEKDAY_NAMES = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
MIN_OBSERVATIONS = 14
DEFAULT_SOURCE = Path(__file__).parent / "baseline_data/weekday/data_audit.json"


def _integer(value, name, minimum=0, maximum=None):
    if (isinstance(value, bool) or not isinstance(value, (int, float))
            or not math.isfinite(value) or int(value) != value or value < minimum
            or (maximum is not None and value > maximum)):
        limit = f" between {minimum} and {maximum}" if maximum is not None else f" of at least {minimum}"
        raise ValueError(f"{name} must be an integer{limit}")
    return int(value)


def _date(value, name):
    if not isinstance(value, str) or len(value) != 10:
        raise ValueError(f"{name} must be YYYY-MM-DD")
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise ValueError(f"{name} must be YYYY-MM-DD") from None


def _history(model_or_path):
    """Normalize mapped daily counts or a prepared, unmapped annual artifact."""
    source_file = Path(model_or_path) if isinstance(model_or_path, (str, Path)) else None
    source_bytes = source_file.read_bytes() if source_file else None
    payload = json.loads(source_bytes) if source_bytes is not None else model_or_path
    if not isinstance(payload, dict):
        raise ValueError("Demand history must be an annual model, audit, or JSON path")
    if "model" in payload and isinstance(payload["model"], dict):
        payload = payload["model"]
    audit = payload if "mapped_six_seat" in payload else payload.get("audit", payload)
    source = audit.get("source", {})
    active = payload.get("active_weekdays", audit.get("active_weekdays"))
    if active is None:
        weekday_only = payload.get("weekday_only", audit.get("weekday_only", source.get("weekday_only", False)))
        active = list(range(5 if weekday_only else 7))
    if not isinstance(active, (list, tuple)) or not active:
        raise ValueError("active_weekdays must be a nonempty list of weekdays")
    active = [_integer(day, "Active weekday", 0, 6) for day in active]
    if len(set(active)) != len(active):
        raise ValueError("active_weekdays must be unique")
    active = sorted(active)
    if "mapped_six_seat" in payload:
        mapped_rows = payload["mapped_six_seat"].get("daily", [])
        mapped_dates = [row.get("date") for row in mapped_rows]
        if len(set(mapped_dates)) != len(mapped_dates):
            raise ValueError("Historical dates must be unique")
        mapped_counts = {row["date"]: sum(_integer(count, "Status requests")
                                         for count in row["request_counts"].values()) for row in mapped_rows}
        # The full source establishes observation coverage even if every
        # request on a source-present date was removed by mapping filters.
        full_rows = payload.get("full_source", {}).get("daily", mapped_rows)
        rows = [{"date": row["date"], "requests": mapped_counts.get(row["date"], 0)} for row in full_rows]
        if not set(mapped_dates).issubset({row["date"] for row in full_rows}):
            raise ValueError("Mapped dates must lie within source-present dates")
        source = dict(payload.get("source", {}))
        source["date_start"] = source.get("date_start", source.get("start"))
        source["date_end"] = source.get("date_end", source.get("end"))
        target_scope = "Network-mapped, six-seat eligible weekday recorded request attempts across all statuses (completed, canceled and no-show); same cohort as the published all-attempts demand model."
        calendar_dates = []
    elif "daily_training_counts" in audit:
        rows = audit["daily_training_counts"]
        target_scope = "Network-mapped, six-seat eligible recorded requests; same cohort as the annual demand sampler."
        calendar_dates = []
    elif "days" in payload and "day_atoms" in payload:
        if payload.get("schema_version") != 1:
            raise ValueError("Unsupported annual demand model schema")
        days, daily_atoms, atoms = payload["days"], payload["day_atoms"], payload.get("atoms", [])
        if len(days) != len(daily_atoms):
            raise ValueError("Annual days and daily atom counts must align")
        calendar_dates = [_date(day["date"], "Historical date") for day in days]
        if len(set(calendar_dates)) != len(calendar_dates):
            raise ValueError("Historical dates must be unique")
        indices = payload.get("training_day_indices", [])
        if not indices or len(set(indices)) != len(indices):
            raise ValueError("Annual history needs unique source-present training-day indices")
        eligible_atoms = []
        for atom in atoms:
            if not isinstance(atom, list) or len(atom) != 5:
                raise ValueError("Annual atoms must contain origin, destination, bin, passengers and count")
            passengers = _integer(atom[3], "Party size", 1)
            eligible_atoms.append(passengers <= 6)
        rows = []
        for value in indices:
            index = _integer(value, "Training-day index")
            if index >= len(days) or _integer(days[index].get("source_rows", 0), "Source rows") == 0:
                raise ValueError("Training days must refer to dates with source records")
            count = 0
            for atom_index, atom_count in daily_atoms[index]:
                atom_index = _integer(atom_index, "Daily atom index")
                atom_count = _integer(atom_count, "Daily atom count", 1)
                if atom_index >= len(atoms):
                    raise ValueError("Daily count references an unknown annual atom")
                if eligible_atoms[atom_index]:
                    count += atom_count
            rows.append({"date": days[index]["date"], "requests": count})
        target_scope = "Prepared six-seat eligible recorded requests before road mapping; volumes can differ from the mapped simulator cohort."
    else:
        raise ValueError("Demand history has no daily training counts or prepared annual observations")
    normalized, seen = [], set()
    for row in rows:
        day = _date(row.get("date"), "Historical date")
        count = _integer(row.get("requests"), "Daily requests")
        if day in seen:
            raise ValueError("Historical dates must be unique")
        if day.weekday() not in active:
            raise ValueError("Historical training dates cannot include excluded weekdays")
        seen.add(day)
        normalized.append((day, count))
    if not normalized:
        raise ValueError("Demand history has no observed days")
    normalized.sort()
    first = min(calendar_dates) if calendar_dates else normalized[0][0]
    last = max(calendar_dates) if calendar_dates else normalized[-1][0]
    if source.get("date_start"):
        first = _date(source["date_start"], "Source start date")
    if source.get("date_end"):
        last = _date(source["date_end"], "Source end date")
    if first > normalized[0][0] or last < normalized[-1][0]:
        raise ValueError("Observed dates must lie within source coverage")
    provenance = {key: source[key] for key in ("sha256", "filename", "workbook", "sheet") if source.get(key)}
    if source_file:
        provenance.update(artifact_name=source_file.name, artifact_sha256=hashlib.sha256(source_bytes).hexdigest())
    return normalized, active, {"first_date": first.isoformat(), "last_date": last.isoformat(),
                                "observed_days": len(normalized), "provenance": provenance}, target_scope


def _training(rows, cutoff, history_days, active):
    if cutoff.toordinal() <= history_days:
        raise ValueError("Forecast date cannot support the requested historical window")
    start = cutoff - timedelta(days=history_days)
    selected = [(day, count) for day, count in rows if start <= day < cutoff]
    active_days = sum((start + timedelta(days=i)).weekday() in active for i in range(history_days))
    return selected, {
        "window_start": start.isoformat(), "window_end": (cutoff - timedelta(days=1)).isoformat(),
        "first_observed_date": selected[0][0].isoformat() if selected else None,
        "last_observed_date": selected[-1][0].isoformat() if selected else None,
        "observed_days": len(selected), "calendar_days": history_days,
        "active_calendar_days": active_days, "missing_active_days": active_days - len(selected),
        "excluded_calendar_days": history_days - active_days, "history_days": history_days,
    }


def _design(days, origin, trend, seasonal):
    matrix = []
    for day in days:
        row = [float(day.weekday() == weekday) for weekday in range(7)]
        if trend:
            row.append((day.toordinal() - origin) / 365.25)
        if seasonal:
            angle = 2 * math.pi * (day.toordinal() - date(2000, 1, 1).toordinal()) / 365.25
            row.extend((math.sin(angle), math.cos(angle)))
        matrix.append(row)
    return np.asarray(matrix, dtype=float)


def _fit(rows):
    if len(rows) < MIN_OBSERVATIONS:
        raise ValueError(f"Demand forecasting needs at least {MIN_OBSERVATIONS} observed training days")
    days, values = zip(*rows)
    span = (days[-1] - days[0]).days + 1
    trend = span >= 56 and len(rows) >= 28
    seasonal = span >= 270 and len(rows) >= 120
    origin = float(np.mean([day.toordinal() for day in days]))
    design = _design(days, origin, trend, seasonal)
    # Weekday levels are unpenalized; calendar slopes shrink toward zero. The
    # fixed penalty and feature coverage gates are never tuned on the holdout.
    penalty = np.diag([0.0] * 7 + ([10.0] if trend else []) + ([10.0, 10.0] if seasonal else []))
    coefficients = np.linalg.lstsq(np.vstack((design, np.sqrt(penalty))),
                                   np.concatenate((values, np.zeros(design.shape[1]))), rcond=None)[0]
    pooled = float(np.mean(values))
    baseline, last_weekday, recent_weekday, unseen = [], [], [], []
    for weekday in range(7):
        counts = [count for day, count in rows if day.weekday() == weekday]
        baseline.append(float(np.mean(counts)) if counts else pooled)
        last_weekday.append(float(counts[-1]) if counts else pooled)
        recent_weekday.append(float(np.mean(counts[-4:])) if counts else pooled)
        if not counts:
            unseen.append(weekday)
            # A missing weekday cannot have its own fitted level. Preserve the
            # explicit pooled fallback rather than treating it as a zero day.
            coefficients[weekday] = pooled
    return {"coefficients": coefficients, "origin": origin, "trend": trend, "seasonal": seasonal,
            "baseline": baseline, "unseen_weekdays": unseen,
            "baselines": {"historical_mean": [pooled] * 7, "weekday_mean": baseline,
                          "last_weekday": last_weekday, "recent_weekday": recent_weekday},
            "features": ["weekday"] + (["linear_trend"] if trend else []) + (["annual_seasonality"] if seasonal else [])}


def _predict(fitted, days, active):
    estimates = _design(days, fitted["origin"], fitted["trend"], fitted["seasonal"]) @ fitted["coefficients"]
    return [{"date": day.isoformat(), "weekday": day.weekday(), "weekday_name": WEEKDAY_NAMES[day.weekday()],
             "active": day.weekday() in active,
             "predicted_requests": round(max(0.0, float(value)), 4) if day.weekday() in active else 0.0,
             "baseline_requests": round(fitted["baseline"][day.weekday()], 4) if day.weekday() in active else 0.0,
             "baselines": {key: round(values[day.weekday()], 4) if day.weekday() in active else 0.0
                           for key, values in fitted["baselines"].items()}}
            for day, value in zip(days, estimates)]


def _metrics(predictions, key):
    actual = np.asarray([row["actual_requests"] for row in predictions], dtype=float)
    errors = np.asarray([row[key] if key in row else row["baselines"][key] for row in predictions], dtype=float) - actual
    absolute_error = float(np.abs(errors).sum())
    total = float(actual.sum())
    return {"mae": round(float(np.abs(errors).mean()), 4),
            "rmse": round(float(np.sqrt(np.square(errors).mean())), 4),
            "wape_pct": round(100 * absolute_error / total, 4) if total else None,
            "bias": round(float(errors.mean()), 4)}


def _evaluate_window(rows, start, end, history_days, active):
    training_rows, training = _training(rows, start, history_days, active)
    observed = [(day, count) for day, count in rows if start <= day <= end]
    result = {"status": "unavailable", "start_date": start.isoformat(), "end_date": end.isoformat(),
              "observed_days": len(observed), "training": training, "metrics": None, "predictions": []}
    if len(training_rows) < MIN_OBSERVATIONS or not observed:
        result["reason"] = "Chronological validation requires at least 14 earlier observed training days and one observed holdout day."
        return result
    fitted = _fit(training_rows)
    predictions = _predict(fitted, [day for day, _ in observed], active)
    for row, (_, actual) in zip(predictions, observed):
        row["actual_requests"] = actual
    metrics = {"model": _metrics(predictions, "predicted_requests"),
               "baseline": _metrics(predictions, "baseline_requests")}
    metrics.update({baseline["id"]: _metrics(predictions, baseline["id"]) for baseline in BASELINES})
    result.update(status="ready", predictions=predictions, model_features=fitted["features"], metrics=metrics)
    return result


def _backtest(rows, end, history_days, validation_days, active):
    """Evaluate the last six nonoverlapping horizons without selecting winners."""
    folds, skipped = [], []
    for offset in range(5, -1, -1):
        fold_end = end - timedelta(days=offset * validation_days)
        fold_start = fold_end - timedelta(days=validation_days - 1)
        if fold_start.toordinal() <= history_days:
            skipped.append({"start_date": fold_start.isoformat(), "reason": "Date cannot support requested history window."})
            continue
        fold = _evaluate_window(rows, fold_start, fold_end, history_days, active)
        if fold["status"] == "ready":
            folds.append(fold)
        else:
            skipped.append({"start_date": fold["start_date"], "reason": fold["reason"]})
    protocol = {"requested_folds": 6, "horizon_days": validation_days, "stride_days": validation_days,
                "origin_policy": "Six nonoverlapping windows counting backward from the selected validation end; insufficient-history windows are reported as skipped.",
                "training_policy": "All methods use the same observed pre-origin history window; later folds may use observations that preceded their own origin. No updates within a horizon.",
                "selection_policy": "Features, ridge penalty, four-observation baseline and fold schedule are fixed, not selected on held-out errors.",
                "coverage_note": "Available prehistory varies by origin. The coverage-based seasonal feature gate is applied separately at every origin; this is not six independent full-year training samples."}
    result = {"status": "ready" if folds else "unavailable", "protocol": protocol, "folds": folds,
              "skipped_folds": skipped, "fold_count": len(folds), "observed_days": 0,
              "metrics": None, "ranking": [], "comparisons": {}}
    if not folds:
        return result
    predictions = [row for fold in folds for row in fold["predictions"]]
    metrics = {"model": _metrics(predictions, "predicted_requests")}
    metrics.update({baseline["id"]: _metrics(predictions, baseline["id"]) for baseline in BASELINES})
    labels = {"model": "Calendar ridge regression", **{baseline["id"]: baseline["label"] for baseline in BASELINES}}
    ranking = sorted(({"id": key, "label": labels[key], **values} for key, values in metrics.items()), key=lambda row: (row["mae"], row["id"]))
    comparisons = {}
    for baseline in BASELINES:
        key = baseline["id"]
        errors = [(fold["metrics"]["model"]["mae"], fold["metrics"][key]["mae"]) for fold in folds]
        baseline_mae = metrics[key]["mae"]
        comparisons[key] = {"mae_improvement_pct": round(100 * (baseline_mae - metrics["model"]["mae"]) / baseline_mae, 4) if baseline_mae else None,
                            "fold_wins": sum(model < reference for model, reference in errors),
                            "fold_losses": sum(model > reference for model, reference in errors),
                            "fold_ties": sum(model == reference for model, reference in errors)}
    result.update(observed_days=len(predictions), start_date=folds[0]["start_date"], end_date=folds[-1]["end_date"],
                  metrics=metrics, ranking=ranking, comparisons=comparisons)
    return result


def build_demand_forecast(model_or_path, *, forecast_start=None, horizon_days=7,
                          history_days=365, validation_days=28):
    """Return predictions, coverage and an untouched later-period holdout.

    ``model_or_path`` accepts the mapped annual model, its ``audit``, a
    lightweight ``{audit, active_weekdays}`` dict, or a prepared annual JSON/path.
    The default forecast begins after the source calendar's last day. All
    training and validation observations must precede ``forecast_start``.
    Requests are expected daily counts, not integer sampled trips.
    """
    horizon_days = _integer(horizon_days, "Forecast horizon", 1, 90)
    history_days = _integer(history_days, "History days", 28, 3660)
    validation_days = _integer(validation_days, "Validation days", 7, 90)
    rows, active, source, target_scope = _history(model_or_path)
    source_end = _date(source["last_date"], "Source end")
    if forecast_start is None and source_end == date.max:
        raise ValueError("Source end leaves no later forecast date")
    start = (_date(forecast_start, "Forecast start") if forecast_start is not None
             else source_end + timedelta(days=1))
    if (start.toordinal() <= history_days + validation_days
            or start.toordinal() + horizon_days - 1 > date.max.toordinal()):
        raise ValueError("Forecast date cannot support the requested history, validation and horizon")
    training_rows, training = _training(rows, start, history_days, active)
    fitted = _fit(training_rows)
    days = [start + timedelta(days=offset) for offset in range(horizon_days)]
    warnings = [
        "Forecasts describe recorded eligible requests, not total latent demand, unique travelers or passengers.",
        "Missing dates are excluded; source-present zero eligible-request dates remain observed zeros.",
        "Calendar effects assume historical patterns continue; holidays, weather and service changes are not modeled.",
    ]
    if training["missing_active_days"]:
        warnings.append(f"The {history_days}-day training window has {training['missing_active_days']} active dates without observations; these are not zero-demand days.")
    unobserved = [WEEKDAY_NAMES[weekday] for weekday in fitted["unseen_weekdays"] if weekday in active]
    if unobserved:
        warnings.append("No observations for " + ", ".join(unobserved) + "; pooled volume is the explicit weekday fallback.")
    if fitted["seasonal"]:
        warnings.append("Annual seasonality is estimated from limited historical coverage; a single annual cycle does not establish repeatable year-over-year seasonality.")
    if (start - training_rows[-1][0]).days > 7:
        warnings.append("The forecast begins more than seven days after the latest training observation; calendar extrapolation is less reliable.")
    validation_end = min(start - timedelta(days=1), source_end)
    if validation_end.toordinal() <= 6 * validation_days:
        raise ValueError("Source coverage cannot support the requested validation window")
    validation_start = validation_end - timedelta(days=validation_days - 1)
    validation = _evaluate_window(rows, validation_start, validation_end, history_days, active)
    if validation["status"] != "ready":
        warnings.append(validation["reason"])
    else:
        source_start = _date(source["first_date"], "Source start")
        if validation_start - timedelta(days=history_days) < source_start:
            warnings.append("The source cannot provide a full requested history window plus an independent later holdout; validation uses only the available earlier observations. The final forecast is refit through its own cutoff.")
        if validation["metrics"]["model"]["mae"] >= validation["metrics"]["baseline"]["mae"]:
            warnings.append("Calendar regression does not improve MAE over the weekday-mean baseline on this holdout.")
    backtest = _backtest(rows, validation_end, history_days, validation_days, active)
    if backtest["status"] == "ready":
        better = [row["label"] for row in backtest["ranking"] if row["id"] != "model" and row["mae"] < backtest["metrics"]["model"]["mae"]]
        if better:
            warnings.append("Across the predeclared chronological windows, calendar regression has higher MAE than: " + ", ".join(better) + ".")
        warnings.append("Multiple-origin results are descriptive, not evidence of statistical significance; the same source year supplies varying amounts of earlier training history.")
    return {"schema_version": 1, "status": "ready",
            "model": {"name": "Calendar ridge regression", "version": MODEL_VERSION,
                      "features": fitted["features"], "target": "daily_requests", "target_scope": target_scope,
                      "coefficients": [float(value) for value in fitted["coefficients"]],
                      "coefficient_names": list(WEEKDAY_NAMES) + (["linear_trend"] if fitted["trend"] else []) + (["annual_sin", "annual_cos"] if fitted["seasonal"] else []),
                      "trend_origin_ordinal": fitted["origin"],
                      "ridge_penalty": 10.0, "selection": "Fixed features and penalty; holdout is evaluation only."},
            "source": source, "active_weekdays": active, "training": training, "baselines": [dict(baseline) for baseline in BASELINES],
            "forecast_start": start.isoformat(), "horizon_days": horizon_days,
            "forecast": _predict(fitted, days, active), "validation": validation, "backtest": backtest, "warnings": warnings}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=DEFAULT_SOURCE, help="Prepared annual model or mapped demand audit JSON")
    parser.add_argument("--forecast-start", help="First prediction date (default: day after source coverage)")
    parser.add_argument("--horizon-days", type=int, default=7)
    parser.add_argument("--history-days", type=int, default=365)
    parser.add_argument("--validation-days", type=int, default=28)
    parser.add_argument("--output", type=Path, help="Write report JSON (otherwise print it)")
    args = parser.parse_args(argv)
    try:
        report = build_demand_forecast(args.source, forecast_start=args.forecast_start,
                                       horizon_days=args.horizon_days, history_days=args.history_days,
                                       validation_days=args.validation_days)
    except (ValueError, OSError) as exc:
        parser.error(str(exc))
    rendered = json.dumps(report, indent=2, allow_nan=False) + "\n"
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(rendered, encoding="utf-8")
    else:
        print(rendered, end="")
    return report


if __name__ == "__main__":
    main()
