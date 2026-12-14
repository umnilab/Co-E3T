"""Exact waiting-distribution comparison and evidence-checked calibration profiles.

Observed nonnegative pickup lateness is a declared proxy for native waiting
from desired-time demand injection to pickup. Zero mass is retained exactly.
Wasserstein-1 is the acceptance measure; the exact CDF/KS gap is diagnostic.
"""
from __future__ import annotations

from collections import Counter
from datetime import date, datetime, timezone
import hashlib
import json
import math
from pathlib import Path


def canonical_hash(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"),
                                     allow_nan=False).encode()).hexdigest()


def file_hash(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def number(value, name, low=0, high=math.inf, integer=False):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError(f"{name} must be finite numeric data")
    if value < low or value > high or (integer and value != int(value)):
        raise ValueError(f"{name} is outside its allowed range")
    return int(value) if integer else float(value)


def empirical_distances(reference_values, reference_counts, simulated_values):
    """Return exact integral |F-G| (seconds) and maximum |F-G|, without bins."""
    if len(reference_values) != len(reference_counts) or not reference_values or not simulated_values:
        raise ValueError("Both waiting distributions need nonempty samples")
    reference, simulated = Counter(), Counter()
    for value, count in zip(reference_values, reference_counts):
        reference[number(value, "reference wait")] += number(count, "reference count", 1, integer=True)
    for value in simulated_values:
        simulated[number(value, "simulated wait")] += 1
    total_reference, total_simulated = sum(reference.values()), sum(simulated.values())
    reference_cdf = simulated_cdf = area = gap = 0.0
    previous = min(min(reference), min(simulated))
    for value in sorted(reference.keys() | simulated.keys()):
        area += abs(reference_cdf - simulated_cdf) * (value - previous)
        reference_cdf += reference[value] / total_reference
        simulated_cdf += simulated[value] / total_simulated
        gap = max(gap, abs(reference_cdf - simulated_cdf))
        previous = value
    return {"wasserstein_seconds": area, "cdf_max_gap": gap,
            "reference_requests": total_reference, "simulated_completed_requests": total_simulated}


def validate_targets(targets):
    if not isinstance(targets, dict):
        raise ValueError("Calibration targets must be a JSON object")
    if targets.get("schema_version") != 1 or targets.get("status") != "ready":
        raise ValueError("Calibration targets are not ready schema version 1")
    waiting = targets.get("waiting_reference") or {}
    service = targets.get("service_reference") or {}
    if waiting.get("weighting") != "request" or waiting.get("metric") != "nonnegative_pickup_lateness_seconds":
        raise ValueError("Waiting target must be request-weighted nonnegative pickup lateness")
    if service.get("weighting") != "request" or service.get("denominator") != "completed_plus_explicit_denial":
        raise ValueError("Service target must use completed / (completed + explicit denials), weighted by request")
    number(service.get("rate"), "reference service rate", 0, 1)
    empirical_distances(waiting.get("values_seconds", []), waiting.get("counts", []), [0])
    for name in ("network", "demand_model"):
        digest = (targets.get(name) or {}).get("sha256", "")
        if len(digest) != 64 or any(character not in "0123456789abcdef" for character in digest):
            raise ValueError(f"Targets need a valid {name} SHA-256")
    return targets


def tolerances_from_targets(targets, waiting_seconds=None, service_gap=None):
    recommended = targets.get("recommended_tolerances", {})
    return {
        "waiting_wasserstein_seconds": number(waiting_seconds if waiting_seconds is not None else
            recommended.get("waiting_wasserstein_seconds", 180), "waiting tolerance", 0.000001),
        "service_rate_absolute_gap": number(service_gap if service_gap is not None else
            recommended.get("service_rate_absolute_gap", .05), "service tolerance", 0.000001, 1),
    }


def evaluate_trial(results, targets, tolerances):
    """Compare completed request waits and completed/generated request share.

Unfinished requests remain in the service denominator. No pending wait or
passenger-weighted aggregate is substituted for completed-request samples.
"""
    validate_targets(targets)
    tolerances = tolerances_from_targets(targets, tolerances["waiting_wasserstein_seconds"],
                                         tolerances["service_rate_absolute_gap"])
    metrics = results.get("microtransit") or {}
    reasons = []
    if results.get("mode") != "live":
        reasons.append("A live simulation is required")
    if results.get("at_horizon") is not True:
        reasons.append("The simulation did not reach its requested horizon")
    if metrics.get("available") is not True or metrics.get("native_metrics_version") != 1:
        reasons.append("Native taxi lifecycle metrics version 1 are unavailable")
    try:
        generated = number(metrics.get("generated_requests"), "generated requests", 1, integer=True)
        completed = number(metrics.get("completed_requests"), "completed requests", 0, generated, integer=True)
        samples = metrics.get("waiting_time_samples")
        if not isinstance(samples, list):
            raise ValueError("The native waiting sample journal is missing")
        selected, seen = [], set()
        for sample in samples:
            if sample.get("status") != "completed":
                continue
            if sample.get("completion_tick") is None:
                raise ValueError("Completed waiting sample lacks a completion tick")
            identity = (sample.get("taxi_id"), sample.get("request_id"))
            if None in identity or identity in seen:
                raise ValueError("Completed waiting journal has missing or duplicate request IDs")
            seen.add(identity)
            selected.append(number(sample.get("waiting_seconds"), "completed wait"))
        if len(selected) != completed:
            raise ValueError("Completed waiting samples do not match completed request counters")
        waiting = targets["waiting_reference"]
        distances = empirical_distances(waiting["values_seconds"], waiting["counts"], selected)
        rate = completed / generated
        service_gap = abs(rate - targets["service_reference"]["rate"])
    except (ValueError, TypeError, KeyError) as error:
        reasons.append(str(error))
        distances, rate, service_gap = {}, None, None
    available = not reasons
    wait_pass = available and distances["wasserstein_seconds"] <= tolerances["waiting_wasserstein_seconds"] + 1e-9
    service_pass = available and service_gap <= tolerances["service_rate_absolute_gap"] + 1e-12
    return {"passed": bool(wait_pass and service_pass), "available": available, "reasons": reasons,
            **distances, "simulated_request_service_rate": rate,
            "reference_request_service_rate": targets["service_reference"]["rate"],
            "service_rate_absolute_gap": service_gap,
            "objective": (distances["wasserstein_seconds"] / tolerances["waiting_wasserstein_seconds"] +
                          service_gap / tolerances["service_rate_absolute_gap"]) if available else None,
            "checks": [
                {"label": "Completed-request waiting distribution", "target": f"Wasserstein-1 <= {tolerances['waiting_wasserstein_seconds']:g} s",
                 "simulated": distances.get("wasserstein_seconds"), "passed": bool(wait_pass),
                 "note": "Exact empirical distribution distance; observed nonnegative pickup lateness is a declared waiting proxy."},
                {"label": "Request service rate", "target": f"Absolute rate gap <= {tolerances['service_rate_absolute_gap']:g}",
                 "simulated": service_gap, "passed": bool(service_pass),
                 "note": "Simulation completed/generated requests versus observed completed/(completed+explicit denials)."},
            ]}


def validate_parameters(parameters):
    if not isinstance(parameters, dict):
        raise ValueError("Calibration parameters must be a JSON object")
    bounds = {"taxi_count": (1, 1000, True), "max_wait_seconds": (1, 86400, False),
              "demand_seed": (0, 4294967295, True), "dispatch_interval_seconds": (0.1, 3600, False),
              "demand_multiplier": (0.000001, 3, False), "reservation_lookahead_seconds": (0, 3600, False)}
    for key, (low, high, integer) in bounds.items():
        number(parameters.get(key), key, low, high, integer)
    if parameters.get("fleet_placement_policy") != "annual_origin_weighted":
        raise ValueError("Calibration fleet placement must match annual_origin_weighted")
    if parameters.get("dispatch_policy") != "oldest_request_nearest_available":
        raise ValueError("Calibration dispatch policy must match oldest_request_nearest_available")
    if set(parameters) != set(bounds) | {"fleet_placement_policy", "dispatch_policy"}:
        raise ValueError("Calibration profile contains unsupported operating parameters")
    return parameters


def validate_period(period):
    if not isinstance(period, dict) or not isinstance(period.get("start_time"), str):
        raise ValueError("Calibration period needs a local start time")
    number(period.get("duration_seconds"), "calibration period", 1, 604800)
    date.fromisoformat(period.get("service_date", ""))
    parts = period.get("start_time", "").split(":")
    if len(parts) not in (2, 3) or any(not part.isdigit() for part in parts):
        raise ValueError("Calibration start_time must be HH:MM or HH:MM:SS")
    if not 0 <= int(parts[0]) < 24 or not 0 <= int(parts[1]) < 60 or (len(parts) == 3 and not 0 <= int(parts[2]) < 60):
        raise ValueError("Calibration start_time is outside the local calendar day")
    return {**period, "start_time": ":".join(f"{int(part):02}" for part in (parts + ["0"])[:3])}


def validate_profile(profile, *, source_hashes=None, native_version=1):
    if not isinstance(profile, dict):
        raise ValueError("Calibration profile must be a JSON object")
    if profile.get("schema_version") != 1 or profile.get("status") != "calibrated":
        raise ValueError("Profile does not contain a completed calibration")
    if type(profile.get("native_version")) is not int or profile.get("native_version") != native_version or native_version != 1:
        raise ValueError("Native metrics version does not match the calibrated runtime")
    targets = validate_targets(profile.get("targets") or {})
    if canonical_hash(targets) != profile.get("target_payload_sha256"):
        raise ValueError("Embedded calibration targets changed")
    hashes = profile.get("source_hashes") or {}
    for name in ("network", "demand_model"):
        if hashes.get(name) != targets[name]["sha256"]:
            raise ValueError(f"Calibrated {name} does not match the target cohort")
    for name, expected in (source_hashes or {}).items():
        if hashes.get(name) != expected:
            raise ValueError(f"Calibrated {name} source hash is stale")
    parameters = validate_parameters(profile.get("parameters") or {})
    period = validate_period(profile.get("period") or {})
    tolerances = profile.get("tolerances") or {}
    calibration_seeds = profile.get("calibration_seeds") or []
    validation_seeds = profile.get("validation_seeds") or []
    for seed in calibration_seeds + validation_seeds:
        number(seed, "simulation seed", 0, 2147483647, True)
    if not calibration_seeds or len(validation_seeds) < 2 or len(set(validation_seeds)) != len(validation_seeds):
        raise ValueError("At least one calibration seed and two distinct validation seeds are required")
    if len(set(calibration_seeds)) != len(calibration_seeds) or set(calibration_seeds) & set(validation_seeds):
        raise ValueError("Calibration and validation simulation seeds must be unique and disjoint")
    proof = profile.get("proof") or []
    if not isinstance(proof, list):
        raise ValueError("Calibration trial proof must be a list")
    expected = {(phase, seed) for phase, seeds in (("calibration", calibration_seeds), ("validation", validation_seeds)) for seed in seeds}
    found, checks = set(), []
    for trial in proof:
        if not isinstance(trial, dict) or not isinstance(trial.get("results"), dict):
            raise ValueError("Calibration trial proof needs a results object")
        results = trial.get("results") or {}
        if canonical_hash(results) != trial.get("results_sha256"):
            raise ValueError("Calibration trial evidence changed")
        config = results.get("configuration") or {}
        identity = trial.get("phase"), config.get("simulation_seed")
        if identity not in expected or identity in found:
            raise ValueError("Calibration proof has unexpected or duplicate trials")
        found.add(identity)
        if results.get("source_hashes", {}) != {key: value for key, value in hashes.items() if key != "targets"}:
            raise ValueError("Trial evidence uses different demand or network sources")
        if results.get("native_version") != native_version:
            raise ValueError("Trial evidence uses an unsupported native version")
        for key, value in parameters.items():
            if config.get(key) != value:
                raise ValueError(f"Trial evidence parameter mismatch: {key}")
        if any(config.get(key) != value for key, value in period.items()):
            raise ValueError("Calibration and validation periods differ")
        if number(results.get("elapsed_seconds"), "trial elapsed seconds", 0) + 1e-7 < period["duration_seconds"]:
            raise ValueError("Trial elapsed time is shorter than the declared calibration period")
        evaluation = evaluate_trial(results, targets, tolerances)
        if not evaluation["passed"]:
            raise ValueError(f"{identity[0]} seed {identity[1]} did not pass the recorded criteria")
        checks.extend({**check, "label": f"{identity[0].title()} seed {identity[1]}: {check['label']}"} for check in evaluation["checks"])
    if found != expected:
        raise ValueError("Required calibration/validation trial proof is missing")
    return {**profile, "checks": checks, "message": "Recorded calibration and independent simulation-seed validation checks passed."}


def make_profile(*, targets, source_hashes, native_version, parameters, tolerances,
                 calibration_trials, validation_trials):
    proof = [{"phase": phase, "results": results, "results_sha256": canonical_hash(results)}
             for phase, rows in (("calibration", calibration_trials), ("validation", validation_trials)) for results in rows]
    profile = {"schema_version": 1, "status": "calibrated", "created_at": datetime.now(timezone.utc).isoformat(),
               "source_label": targets.get("source", {}).get("filename", "Observed service targets"),
               "source_hashes": source_hashes, "native_version": native_version,
               "parameters": parameters, "tolerances": tolerances,
               "period": {key: calibration_trials[0]["configuration"][key]
                          for key in ("duration_seconds", "service_date", "start_time")},
               "calibration_seeds": [row["configuration"]["simulation_seed"] for row in calibration_trials],
               "validation_seeds": [row["configuration"]["simulation_seed"] for row in validation_trials],
               "targets": targets, "target_payload_sha256": canonical_hash(targets), "proof": proof,
               "limitations": ["Validation holds out simulator seeds, not historical dates or a separate observed population.",
                   "Observed nonnegative pickup lateness is a proxy for native request-to-pickup wait; early arrivals retain their zero mass.",
                   "CDF maximum gap is diagnostic only; acceptance uses exact Wasserstein-1 and request service-rate gap.",
                   "Evidence covers the recorded simulation period; longer periods and different service dates require separate validation.",
                   "The service-rate reference includes explicit Denial attempts and excludes other cancellation codes and no-shows. Simulation unfinished requests remain in its generated denominator."]}
    return validate_profile(profile, source_hashes=source_hashes, native_version=native_version)


def load_calibrated_profile(path, *, source_hashes=None, native_version=1):
    path = Path(path)
    if not path.is_file():
        return {"status": "pending_targets", "message": "No validated calibration profile has been promoted."}
    try:
        return validate_profile(json.loads(path.read_text(encoding="utf-8")), source_hashes=source_hashes,
                                native_version=native_version)
    except (OSError, ValueError, TypeError, KeyError, AttributeError) as error:
        return {"status": "unvalidated", "message": f"Calibration profile rejected: {error}"}
