"""Reproducible latent passenger patience, shared by all legs of one journey.

This module specifies a model, not an empirical identification claim. A caller
must separately document which observations/assumptions calibrated its values.
One party draws one budget, so companions leave together. Hash-based draws do
not change when the connecting policy creates additional taxi or bus legs.
"""
from __future__ import annotations

import hashlib
import json
import math
from statistics import NormalDist


MODEL_VERSION = "original_journey_cumulative_wait_v1"
DISABLED_PATIENCE = {"family": "disabled", "seed": 42}


def _positive(value, name):
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        raise ValueError(f"{name} must be a positive finite number") from None
    if isinstance(value, bool) or not math.isfinite(number) or number <= 0:
        raise ValueError(f"{name} must be a positive finite number")
    return number


def validate_patience(value=None):
    """Return a canonical policy without accepting unknown/unused parameters."""
    if value is None:
        return dict(DISABLED_PATIENCE)
    if not isinstance(value, dict):
        raise ValueError("Passenger patience must be a settings object")
    family = value.get("family", "disabled")
    fields = {
        "disabled": set(), "fixed": {"seconds"},
        "weibull": {"scale_seconds", "shape"},
        "lognormal": {"median_seconds", "sigma"},
    }
    if family not in fields:
        raise ValueError("Patience family must be disabled, fixed, weibull or lognormal")
    unknown = set(value) - {"family", "seed"} - fields[family]
    if unknown:
        raise ValueError("Unknown or unused passenger-patience settings: " + ", ".join(sorted(unknown)))
    seed = value.get("seed", 42)
    if isinstance(seed, bool) or not isinstance(seed, int) or not 0 <= seed < 2**63:
        raise ValueError("Patience seed must be an integer between 0 and 2^63-1")
    result = {"family": family, "seed": seed}
    for name in fields[family]:
        if name not in value:
            raise ValueError(f"Passenger patience {family} requires {name}")
        result[name] = _positive(value[name], name)
    # Avoid pathologically ill-conditioned tails and finite-number overflow.
    if family == "weibull" and not .1 <= result["shape"] <= 20:
        raise ValueError("Patience Weibull shape must be between 0.1 and 20")
    if family == "lognormal" and result["sigma"] > 4:
        raise ValueError("Patience lognormal sigma must not exceed 4")
    return result


def patience_quantile(policy, probability):
    """Budget in seconds, using an open-interval probability."""
    settings = validate_patience(policy)
    if isinstance(probability, bool) or not 0 < probability < 1:
        raise ValueError("Patience quantile requires 0 < probability < 1")
    family = settings["family"]
    if family == "disabled":
        return None
    if family == "fixed":
        seconds = settings["seconds"]
    elif family == "weibull":
        seconds = settings["scale_seconds"] * (-math.log1p(-probability)) ** (1 / settings["shape"])
    else:
        seconds = settings["median_seconds"] * math.exp(settings["sigma"] * NormalDist().inv_cdf(probability))
    if not math.isfinite(seconds) or seconds <= 0:
        raise ValueError("Sampled passenger patience is outside the positive finite range")
    return seconds


def patience_cdf(policy, seconds):
    """Model probability of exhaustion by a cumulative waiting duration."""
    settings = validate_patience(policy)
    if isinstance(seconds, bool) or not isinstance(seconds, (int, float)) or not math.isfinite(seconds):
        raise ValueError("Waiting duration must be finite seconds")
    family = settings["family"]
    if seconds <= 0 or family == "disabled":
        return 0.0
    if family == "fixed":
        return float(seconds >= settings["seconds"])
    if family == "weibull":
        try:
            hazard = (seconds / settings["scale_seconds"]) ** settings["shape"]
        except OverflowError:
            return 1.0
        return -math.expm1(-hazard)
    return NormalDist().cdf(math.log(seconds / settings["median_seconds"]) / settings["sigma"])


def sample_patience(policy, journey_key):
    """Draw without shared RNG state; demand identity fixes the paired draw.

    ``journey_key`` normally uses the original request ordinal, which is stable
    across strategies given identical ordered demand. Explicit demand keys may
    be supplied by a historical-trace experiment.
    """
    settings = validate_patience(policy)
    if settings["family"] == "disabled":
        return {"model_version": MODEL_VERSION, "key": str(journey_key),
                "uniform_draw": None, "budget_seconds": None}
    payload = json.dumps([MODEL_VERSION, settings["seed"], str(journey_key)],
                         separators=(",", ":"), ensure_ascii=True).encode("ascii")
    integer = int.from_bytes(hashlib.sha256(payload).digest()[:8], "big") >> 11
    uniform = (integer + 1) / (2**53 + 2)
    return {"model_version": MODEL_VERSION, "key": str(journey_key),
            "uniform_draw": uniform,
            "budget_seconds": patience_quantile(settings, uniform)}


def cumulative_wait_ticks(journey, tick):
    """Count all pre-pickup exposure, including transfers, never onboard time."""
    if journey["stage"] == "abandoned" and "abandonment_wait_ticks" in journey:
        return journey["abandonment_wait_ticks"]
    abandoned = journey.get("abandoned_tick")
    end = min(tick, abandoned) if abandoned is not None else tick
    waited = 0
    for leg in journey["legs"]:
        pickup = leg.get("pickup_tick")
        if pickup is not None:
            waited += max(0, pickup - leg["ready_tick"])
        elif leg is journey["legs"][-1] and journey["stage"] not in {"completed"}:
            waited += max(0, end - leg["ready_tick"])
    if journey["stage"] in {"transfer_to_bus", "transfer_to_egress"}:
        waited += max(0, end - journey["legs"][-1]["completion_tick"])
    elif not journey["legs"] and journey["stage"] != "completed":
        waited += max(0, end - journey["generation_tick"])
    return waited


def waiting_deadline_tick(journey, step_size):
    """Exact next model deadline, or None while onboard/terminal/disabled.

    Native pickup observed at the same tick wins the tie. The controller must
    refresh native lifecycle journals before acting on this deadline.
    """
    budget = journey.get("patience", {}).get("budget_seconds")
    if budget is None or journey["stage"] in {"completed", "abandoned"}:
        return None
    legs = journey["legs"]
    if journey["stage"] in {"transfer_to_bus", "transfer_to_egress"}:
        ready = legs[-1]["completion_tick"]
        prior = sum(leg["pickup_tick"] - leg["ready_tick"] for leg in legs)
    elif not legs:
        ready, prior = journey["generation_tick"], 0
    elif legs[-1]["pickup_tick"] is None:
        ready = legs[-1]["ready_tick"]
        prior = sum(leg["pickup_tick"] - leg["ready_tick"] for leg in legs[:-1])
    else:
        return None
    # A continuous duration is enforced on the first native tick at/after it.
    return ready + max(0, math.ceil(budget / step_size - prior - 1e-10))
