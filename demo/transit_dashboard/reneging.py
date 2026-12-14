"""Exploratory patience fits to an explicitly labelled cancellation-time proxy.

Nothing in this module enables abandonment in the simulator. The event label
and passenger-ready time cannot be established from this source workbook.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

import numpy as np
from scipy.optimize import minimize

from .prepare_observations import OUTPUT

HORIZON_MINUTES = 180.0
HOLDOUT_START = "2023-04-01"


def cohort_arrays(cohort, broad=False, horizon=HORIZON_MINUTES):
    allowed = {"pickup", "late_cancel"}
    if broad:
        allowed.update({"advanced_cancel", "refusal"})
    rows = [row for row in cohort["rows"] if row[2] in allowed]
    dates = np.array([row[0] for row in rows])
    raw = np.array([row[1] / 60 for row in rows], dtype=float)
    event = np.array([row[2] != "pickup" for row in rows]) & (raw <= horizon)
    counts = np.array([row[3] for row in rows], dtype=float)
    return dates, np.minimum(raw, horizon), event, counts


def leaving_probability(wait_minutes, shape, scale_minutes):
    wait = np.maximum(np.asarray(wait_minutes, dtype=float), 0)
    return -np.expm1(-(wait / scale_minutes) ** shape)


def conditional_leaving_probability(wait_minutes, interval_minutes, shape, scale_minutes):
    """P(T <= w + dt | T > w), for a future simulation policy, not applied here."""
    if shape <= 0 or scale_minutes <= 0 or interval_minutes < 0 or wait_minutes < 0:
        raise ValueError("Invalid patience parameters or time interval")
    return float(-np.expm1(-(((wait_minutes + interval_minutes) / scale_minutes) ** shape
                            - (wait_minutes / scale_minutes) ** shape)))


def negative_log_likelihood(shape, scale, times, events, counts):
    # Event timestamps are rounded to one second. Use their one-second
    # intervals, including [0, 0.5s] for recorded zero, instead of log f(0).
    lo, hi = np.maximum(0, times - 1 / 120), times + 1 / 120
    h = (times / scale) ** shape
    hlo, hhi = (lo / scale) ** shape, (hi / scale) ** shape
    with np.errstate(divide="ignore", invalid="ignore", over="ignore"):
        event_log_probability = -hlo + np.log(-np.expm1(-(hhi - hlo)))
    log_probability = np.where(events, event_log_probability, -h)
    value = -np.sum(counts * log_probability)
    return float(value) if np.isfinite(value) else 1e100


def fit_model(times, events, counts, family):
    n_events = int(counts[events].sum())
    if n_events < 2 or np.sum(times * counts) <= 0:
        raise ValueError("At least two events and positive exposure are required")
    scale0 = max(1, float(np.sum(times * counts) / n_events))
    if family == "exponential":
        unpack = lambda x: (1.0, float(np.exp(x[0])))
        starts, bounds, parameters = [[np.log(scale0)]], [(-8, 20)], 1
    elif family == "weibull":
        unpack = lambda x: tuple(np.exp(x))
        starts = [[np.log(k), np.log(scale0)] for k in (.5, 1, 2)]
        bounds, parameters = [(-3, 3), (-8, 20)], 2
    else:
        raise ValueError(f"Unknown family: {family}")
    objective = lambda x: negative_log_likelihood(*unpack(x), times, events, counts)
    results = [minimize(objective, start, method="L-BFGS-B", bounds=bounds) for start in starts]
    valid = [r for r in results if r.success and np.isfinite(r.fun) and r.fun < 1e99]
    if not valid:
        raise ValueError(f"{family} fit did not converge")
    best = min(valid, key=lambda r: r.fun)
    if any(abs(x - low) < 1e-4 or abs(x - high) < 1e-4 for x, (low, high) in zip(best.x, bounds)):
        raise ValueError(f"{family} fit reached a parameter bound")
    shape, scale = unpack(best.x)
    return {"family": family, "shape": float(shape), "scale_minutes": float(scale),
            "negative_log_likelihood": float(best.fun), "aic": float(2 * parameters + 2 * best.fun),
            "records": int(counts.sum()), "events": n_events, "converged": True}


def kaplan_meier(times, events, counts):
    risk, survival = float(counts.sum()), 1.0
    curve = []
    # Event removals occur before censor removals at tied recorded times.
    for t in np.unique(times):
        mask = times == t
        d = float(counts[mask & events].sum())
        c = float(counts[mask & ~events].sum())
        before = risk
        if risk:
            survival *= 1 - d / risk
        curve.append({"minutes": float(t), "at_risk": int(before), "events": int(d),
                      "censored": int(c), "cdf": 1 - survival})
        risk -= d + c
    return curve


def calibrate(cohort, bootstrap=100, seed=42):
    dates, times, events, counts = cohort_arrays(cohort)
    train, test = dates < HOLDOUT_START, dates >= HOLDOUT_START
    if not train.any() or not test.any() or counts[test & events].sum() < 2:
        raise ValueError("Chronological train/holdout sets need observed events")
    candidates = []
    for family in ("exponential", "weibull"):
        model = fit_model(times[train], events[train], counts[train], family)
        model["holdout_nll_per_record"] = negative_log_likelihood(model["shape"], model["scale_minutes"], times[test], events[test], counts[test]) / counts[test].sum()
        candidates.append(model)
    selected_family = min(candidates, key=lambda row: row["aic"])["family"]
    # Select family using training AIC; report holdout without tuning on it,
    # then refit the chosen family on all data for the exploratory proxy.
    selected = fit_model(times, events, counts, selected_family)
    grid = np.array([0, 5, 10, 15, 30, 60, 120, 180], dtype=float)
    rng = np.random.default_rng(seed)
    unique_dates, day_indices = np.unique(dates, return_inverse=True)
    draws, failures = [], 0
    for _ in range(bootstrap):
        weights = rng.multinomial(len(unique_dates), np.full(len(unique_dates), 1 / len(unique_dates)))[day_indices]
        positive = weights > 0
        try:
            model = fit_model(times[positive], events[positive], counts[positive] * weights[positive], selected_family)
            draws.append(leaving_probability(grid, model["shape"], model["scale_minutes"]))
        except ValueError:
            failures += 1
    bands = np.quantile(draws, [.025, .975], axis=0) if draws else None
    empirical = kaplan_meier(times, events, counts)
    curve = []
    for index, minute in enumerate(grid):
        before = [r for r in empirical if r["minutes"] <= minute]
        curve.append({"minutes": float(minute), "fitted_probability": float(leaving_probability(minute, selected["shape"], selected["scale_minutes"])),
                      "km_probability": before[-1]["cdf"] if before else 0.0,
                      "at_risk": int(counts[times >= minute].sum()),
                      "lower_95": float(bands[0, index]) if bands is not None else None,
                      "upper_95": float(bands[1, index]) if bands is not None else None})
    sensitivity = []
    for broad, horizon in ((False, 60.0), (False, 120.0), (False, 180.0), (True, 180.0)):
        _, t, e, c = cohort_arrays(cohort, broad=broad, horizon=horizon)
        model = fit_model(t, e, c, selected_family)
        sensitivity.append({"definition": "Late + Advanced Cancel + Refusal" if broad else "Late Cancel only",
                            "horizon_minutes": horizon, **model,
                            "p_leave_by_30_minutes": float(leaving_probability(30, model["shape"], model["scale_minutes"]))})
    return {"schema_version": 1, "status": "exploratory_proxy_fit", "simulation_ready": False,
            "source_sha256": cohort["source_sha256"], "selected": selected,
            "identification": "True waiting-time reneging is not identified: passenger-ready time and verified abandonment reason/time are absent. This is a fit to post-pickup Late Cancel timestamps, excluding recorded vehicle arrival before cancellation.",
            "definition": "Requested pickup, then earliest/promised fallback, defines proxy time zero. Completed pickups right-censor patience; early pickups censor at zero. Eligible post-start Late Cancel is an event. Other outcomes are excluded. Follow-up is capped at 180 minutes.",
            "censoring_assumption": "Pickup censoring must be independent of latent patience for a patience interpretation; this is unverified and may fail. Cancellation logging delay and selection can bias this fit.",
            "formula": "F(w) = 1 - exp(-(w / scale_minutes)^shape); P(leave in dt | still waiting at w) = 1 - exp(-(((w+dt)/scale_minutes)^shape - (w/scale_minutes)^shape)).",
            "selection": "Lowest training AIC, July 2022–March 2023; April–June 2023 held out. Selected family refit on the full cohort. Predictive comparison does not validate abandonment labels.",
            "train_candidates": candidates,
            "holdout": {"start": HOLDOUT_START, "records": int(counts[test].sum()), "events": int(counts[test & events].sum())},
            "bootstrap": {"unit": "service date", "requested": bootstrap, "successful": len(draws), "failed": failures, "seed": seed,
                          "meaning": "95% percentile bands conditional on the proxy definition and selected family; do not cover identification error or cross-day repeated-passenger correlation."},
            "curve": curve, "sensitivity": sensitivity,
            "limits": ["Do not interpret the raw cancellation fraction as a reneging probability.",
                       "Do not extrapolate beyond 180 minutes or interpret fitted mean patience: the tail is weakly identified with many censored records.",
                       "No-show passengers may never have entered the waiting population; they are not abandonment events here.",
                       "Proxy fit is not enabled in the simulator and does not certify the baseline as calibrated."]}


def run(directory=OUTPUT, bootstrap=100, seed=42):
    directory = Path(directory)
    cohort = json.loads((directory / "reneging_cohort.json").read_text(encoding="utf-8"))
    result = calibrate(cohort, bootstrap, seed)
    (directory / "reneging_fit.json").write_text(json.dumps(result, indent=2, allow_nan=False), encoding="utf-8")
    print(json.dumps({"status": result["status"], "selected": result["selected"], "holdout": result["holdout"], "bootstrap": result["bootstrap"]}))
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--directory", type=Path, default=OUTPUT)
    parser.add_argument("--bootstrap", type=int, default=100)
    parser.add_argument("--seed", type=int, default=42)
    args = parser.parse_args()
    run(args.directory, args.bootstrap, args.seed)
