"""Screen latent patience laws against a native unlimited-patience pilot.

This is an initializer, not a simulator or behavioral identification. It freezes
the pilot dispatch/pickup trajectory. Cancelling customers changes subsequent
queues, vehicle availability and routes, so every proposed law needs a new
native run. The target is administrative noncompletion plus pickup lateness,
which is a proxy rather than an observed request-to-pickup waiting distribution.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
from pathlib import Path

import numpy as np
from scipy.stats import wasserstein_distance

from demo.transit_dashboard.helpers.transit_patience import sample_patience, validate_patience


WEIBULL_SHAPES = (.1, .15, .25, .5, 1, 2, 5)
LOGNORMAL_SIGMAS = (.25, .5, 1, 1.5, 2, 3, 4)
CDF_POINTS_SECONDS = (0, 60, 300, 900, 1800, 3600)


def extract_pilot(result):
    """One row per original journey; retain unfinished parties in denominator."""
    configuration = result.get("configuration", {})
    report = result.get("journeys") or {}
    if configuration.get("service_strategy", result.get("service_strategy", {})).get("mode") != "door_to_door":
        raise ValueError("Patience initialization requires a door-to-door pilot")
    if configuration.get("patience_policy", report.get("patience_model", {})).get("family", "disabled") != "disabled":
        raise ValueError("Pilot must have patience disabled; censored pickup times cannot initialize this screen")
    step = float(configuration["step_size"])
    if not math.isfinite(step) or step <= 0:
        raise ValueError("Pilot step_size must be positive and finite")
    rows = []
    for journey in report["journeys"]:
        legs = journey["legs"]
        if len(legs) != 1 or legs[0]["kind"] != "direct":
            raise ValueError("Pilot must have exactly one direct taxi leg per original journey")
        leg = legs[0]
        pickup = leg.get("pickup_tick")
        completed = journey["stage"] == "completed"
        if completed and (pickup is None or journey.get("completion_tick") is None):
            raise ValueError("Completed pilot journey omitted its native pickup/completion evidence")
        waiting = None if pickup is None else (pickup - leg["ready_tick"]) * step
        if waiting is not None and (not math.isfinite(waiting) or waiting < 0):
            raise ValueError("Pilot contains invalid native waiting times")
        passengers = journey["passengers"]
        if not isinstance(passengers, (int, float)) or passengers <= 0 or not math.isfinite(passengers):
            raise ValueError("Pilot contains invalid party weights")
        rows.append({"journey_id": journey["journey_id"],
                     "key": journey.get("patience", {}).get("key", str(journey["journey_id"])),
                     "passengers": passengers, "waiting_seconds": waiting,
                     "completed": completed, "stage": journey["stage"]})
    if not rows or not any(row["completed"] for row in rows):
        raise ValueError("Pilot needs at least one completed original journey")
    return rows, step


def weighted_cdf(values, weights, points):
    values, weights, points = np.asarray(values), np.asarray(weights), np.asarray(points)
    order = np.argsort(values)
    ordered, cumulative = values[order], np.r_[0., np.cumsum(weights[order])]
    return cumulative[np.searchsorted(ordered, points, side="right")] / cumulative[-1]


def distribution_score(values, weights, reference):
    observed, counts = reference["values_seconds"], reference["counts"]
    support = np.unique(np.r_[values, observed])
    expected = weighted_cdf(observed, counts, support)
    actual = weighted_cdf(values, weights, support)
    return {"mean_seconds": float(np.average(values, weights=weights)),
            "waiting_wasserstein_seconds": float(wasserstein_distance(observed, values, counts, weights)),
            "waiting_ks_gap": float(np.max(np.abs(expected-actual))),
            "cdf": dict(zip(map(str, CDF_POINTS_SECONDS),
                            map(float, weighted_cdf(values, weights, CDF_POINTS_SECONDS))))}


def frozen_outcomes(rows, policy, step_size):
    """Apply the exact hash draws and same-tick pickup priority to frozen waits."""
    result = []
    for row in rows:
        budget = sample_patience(policy, row["key"])["budget_seconds"]
        wait = row["waiting_seconds"]
        native_deadline_seconds = math.ceil(budget / step_size - 1e-10) * step_size
        survived = wait is not None and wait <= native_deadline_seconds + 1e-8
        result.append({**row, "budget_seconds": budget,
                       "would_complete_in_frozen_pilot": row["completed"] and survived})
    return result


def screen_patience(rows, step_size, reference, target_service_rate, *, seed=42,
                    weibull_shapes=WEIBULL_SHAPES, lognormal_sigmas=LOGNORMAL_SIGMAS,
                    service_tolerance=.03, wasserstein_tolerance_seconds=300):
    """Jointly screen weighted service and waiting W1 with common random draws.

    Each family/shape is profiled over scale at its actual frozen outcome-change
    thresholds. Large pilots use 401 evenly spaced outcome sets plus the 21
    sets nearest the target service rate; a <=500-completion pilot is exhaustive.
    A frozen completion upper bound is not a bound on a newly simulated run.
    """
    if not 0 < target_service_rate <= 1:
        raise ValueError("Target service rate must be in (0, 1]")
    if service_tolerance <= 0 or wasserstein_tolerance_seconds <= 0:
        raise ValueError("Fitting tolerances must be positive")
    completed = [row for row in rows if row["completed"]]
    if not completed:
        raise ValueError("At least one completed pilot journey is required")
    total = sum(row["passengers"] for row in rows)
    waits = np.array([row["waiting_seconds"] for row in completed], dtype=float)
    weights = np.array([row["passengers"] for row in completed], dtype=float)
    templates = [{"family": "fixed", "seconds": 1., "seed": seed}]
    templates += [{"family": "weibull", "shape": float(shape), "scale_seconds": 1., "seed": seed}
                  for shape in weibull_shapes]
    templates += [{"family": "lognormal", "sigma": float(sigma), "median_seconds": 1., "seed": seed}
                  for sigma in lognormal_sigmas]
    candidates, profiled = [], []
    for template in templates:
        validate_patience(template)
        unit = np.array([sample_patience(template, row["key"])["budget_seconds"] for row in completed])
        # For integer-tick W, ceil(T / dt) >= W/dt iff T > W-dt.
        # A small margin handles the controller's 1e-10 rounding guard.
        threshold = (np.maximum(0, waits-step_size) + step_size*1e-8) / unit
        scales = np.unique(np.maximum(threshold, np.finfo(float).tiny))
        exhaustive = len(scales) <= 500
        if not exhaustive:
            order = np.argsort(threshold)
            cumulative = np.cumsum(weights[order]) / total
            closest = int(np.argmin(np.abs(cumulative-target_service_rate)))
            indices = np.unique(np.r_[np.linspace(0, len(order)-1, 401).astype(int),
                                     np.arange(max(0, closest-10), min(len(order), closest+11))])
            scales = np.unique(threshold[order[indices]])
        scale_field = {"fixed": "seconds", "weibull": "scale_seconds", "lognormal": "median_seconds"}[template["family"]]
        local = []
        for scale in scales:
            if not math.isfinite(scale) or scale <= 0:
                continue
            deadline = np.ceil(scale*unit/step_size - 1e-10)*step_size
            selected = waits <= deadline+1e-8
            served = float(weights[selected].sum())
            if served <= 0:
                continue
            policy = {**template, scale_field: float(scale)}
            rate = served/total
            score = distribution_score(waits[selected], weights[selected], reference)
            score.update(service_rate=rate, service_absolute_gap=abs(rate-target_service_rate),
                         selected_passengers=served, policy=policy,
                         objective=(abs(rate-target_service_rate)/service_tolerance)**2 +
                             (score["waiting_wasserstein_seconds"]/wasserstein_tolerance_seconds)**2)
            score["passes_frozen_screen"] = (score["service_absolute_gap"] <= service_tolerance and
                score["waiting_wasserstein_seconds"] <= wasserstein_tolerance_seconds)
            local.append(score)
        local.sort(key=lambda score: score["objective"])
        if local:
            candidates.extend(local)
            profiled.append({"template": template, "scale_sets_evaluated": len(local),
                             "scale_scan_exhaustive": exhaustive, "best": local[0]})
    candidates.sort(key=lambda score: score["objective"])
    best_by_family = {family: next(row for row in candidates if row["policy"]["family"] == family)
                      for family in dict.fromkeys(row["policy"]["family"] for row in candidates)}
    return {"schema_version": 1, "status": "screened_not_native_validated",
            "method": "Common hash-uniform original-party draws; fixed pilot native waits; profile family/shape scale against joint passenger service and W1 objective.",
            "limitations": ["Abandonment changes queues and vehicle availability; frozen outcomes are initial guesses, never comparison results.",
                            "Observed nonnegative scheduled-pickup lateness is a proxy, not measured request-to-pickup waiting.",
                            "Administrative cancellations and no-shows do not identify a behavioral patience distribution.",
                            "Unfinished pilot journeys remain in the denominator and cannot complete in the frozen screen; new native runs may resolve them.",
                            "Native positive pickup waits cannot reproduce an exact observed zero-lateness point mass."],
            "seed": seed, "step_size": step_size, "pilot_requests": len(rows),
            "pilot_passengers": total, "pilot_completed_passengers": float(weights.sum()),
            "pilot_unfinished_passengers": total-float(weights.sum()),
            "pilot_waiting_distribution": distribution_score(waits, weights, reference),
            "target_service_rate": target_service_rate,
            "target_waiting_mean_seconds": float(np.average(reference["values_seconds"], weights=reference["counts"])),
            "target_cdf": dict(zip(map(str, CDF_POINTS_SECONDS), map(float,
                weighted_cdf(reference["values_seconds"], reference["counts"], CDF_POINTS_SECONDS)))),
            "objective_tolerances": {"service_absolute_gap": service_tolerance,
                                     "waiting_wasserstein_seconds": wasserstein_tolerance_seconds},
            "profiled_shapes": profiled, "best_by_family": best_by_family,
            "top_candidates": candidates[:30]}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pilot", type=Path, required=True, help="Native unlimited-patience metrics.json")
    parser.add_argument("--audit", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--seed", type=int, default=42)
    args = parser.parse_args(argv)
    pilot = json.loads(args.pilot.read_text(encoding="utf-8"))
    audit = json.loads(args.audit.read_text(encoding="utf-8"))
    target = audit["retrospective_split"]["train"]
    rows, step = extract_pilot(pilot)
    screen = screen_patience(rows, step, target["completed_lateness_passenger_weighted"],
                             target["passenger_service_rate"], seed=args.seed)
    screen["provenance"] = {"pilot": str(args.pilot.resolve()), "audit": str(args.audit.resolve()),
        "pilot_sha256": hashlib.sha256(args.pilot.read_bytes()).hexdigest(),
        "audit_sha256": hashlib.sha256(args.audit.read_bytes()).hexdigest(),
        "target_split": "train", "pilot_configuration": pilot.get("configuration")}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(screen, indent=2, allow_nan=False), encoding="utf-8")
    print(json.dumps({"status": screen["status"], "best_by_family": screen["best_by_family"]}, indent=2))
    return screen


if __name__ == "__main__":
    main()
