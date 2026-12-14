"""Analytic implications of the selected lognormal operational patience law.

These are latent-budget probabilities, not observed behavioral estimates or
realized service outcomes. Native pickup competes with patience exhaustion.
"""
from __future__ import annotations

import argparse
import json
import math
from pathlib import Path

from demo.transit_dashboard.helpers.transit_patience import patience_quantile, validate_patience


def _policy(policy):
    result = validate_patience(policy)
    if result["family"] != "lognormal":
        raise ValueError("This analytic report describes a lognormal patience law")
    return result


def _duration(value):
    if isinstance(value, bool) or not isinstance(value, (float, int)) or not math.isfinite(value) or value < 0:
        raise ValueError("Waiting duration must be finite and nonnegative")
    return float(value)


def survival(policy, waiting_seconds):
    """P(T > w), using erfc to retain precision in the upper tail."""
    p, w = _policy(policy), _duration(waiting_seconds)
    if w == 0:
        return 1.0
    z = math.log(w / p["median_seconds"]) / p["sigma"]
    return 0.5 * math.erfc(z / math.sqrt(2))


def hazard_per_second(policy, waiting_seconds):
    """Instantaneous latent exhaustion hazard f(w)/S(w), per waiting second."""
    p, w = _policy(policy), _duration(waiting_seconds)
    if w == 0:
        return 0.0
    z = math.log(w / p["median_seconds"]) / p["sigma"]
    density = math.exp(-z*z/2) / (w * p["sigma"] * math.sqrt(2*math.pi))
    s = survival(p, w)
    if not s:
        raise ValueError("Waiting duration exceeds the numerically resolved survival tail")
    return density / s


def conditional_departure(policy, waiting_seconds, interval_seconds):
    """P(w < T <= w+delta | T > w), assuming continued waiting (no pickup)."""
    w, delta = _duration(waiting_seconds), _duration(interval_seconds)
    s = survival(policy, w)
    if not s:
        raise ValueError("Cannot condition on a numerically zero survival probability")
    return min(1.0, max(0.0, 1-survival(policy, w+delta)/s))


def bounded_support_wasserstein_lower_bound(values, weights, upper_seconds):
    """E[(X-c)+] bounds W1(X,Y) below for every Y supported at or below c.

    This is the observed right-tail area beyond c. It does not bound the fit of
    a different, longer threshold or make any claim about service-rate fit.
    """
    upper = _duration(upper_seconds)
    values, weights = list(values), list(weights)
    if not values or len(values) != len(weights):
        raise ValueError("Observed values and weights must have matching nonempty lengths")
    if any(isinstance(v, bool) or not isinstance(v, (float, int)) or not math.isfinite(v) for v in values):
        raise ValueError("Observed values must be finite")
    if any(isinstance(w, bool) or not isinstance(w, (float, int)) or not math.isfinite(w) or w < 0 for w in weights) or sum(weights) <= 0:
        raise ValueError("Weights must be finite and nonnegative with a positive total")
    return sum(max(0.0, value-upper)*weight for value, weight in zip(values, weights))/sum(weights)


def describe_lognormal(policy):
    p = _policy(policy)
    minutes = [i/4 for i in range(481)]
    tail_hours = [1, 2, 8, 24, 120]
    examples = [0, 5, 15, 60]
    result = {
        "policy": p,
        "meaning": "ln(T / median_seconds) follows Normal(0, sigma^2); sigma is a dimensionless log-space standard deviation, not demand CV.",
        "qualification": "A reduced-form operational loss assumption fitted to administrative noncompletion and pickup-lateness proxies; not measured behavioral tolerance. The latent tail is unbounded and has no added bus-wait cap.",
        "median_seconds": p["median_seconds"],
        "mean_seconds": p["median_seconds"]*math.exp(p["sigma"]**2/2),
        "quantiles_seconds": {str(q): patience_quantile(p, q) for q in [.05, .5, .9, .95, .99]},
        "tail_probabilities": [{"waiting_hours": h, "probability": survival(p, h*3600)} for h in tail_hours],
        "conditional_interval_seconds": 300,
        "conditional_examples": [{"already_waited_minutes": w,
            "survival_probability": survival(p, w*60),
            "leave_next_five_minutes_probability": conditional_departure(p, w*60, 300),
            "hazard_per_waiting_minute": 60*hazard_per_second(p, w*60)} for w in examples],
        "hazard_examples": [{"waiting_seconds": seconds,
            "hazard_per_waiting_minute": 60*hazard_per_second(p, seconds)}
            for seconds in [.1, 1, 60, 300, 900, 3600]],
        "curve_minutes": minutes,
        "cdf": [1-survival(p, minute*60) for minute in minutes],
        "survival": [survival(p, minute*60) for minute in minutes],
        "hazard_per_waiting_minute": [60*hazard_per_second(p, minute*60) for minute in minutes],
        "leave_next_five_minutes_probability": [conditional_departure(p, minute*60, 300) for minute in minutes],
        "conditional_formula": "1 - S(w + delta) / S(w)",
        "conditional_scope": "Given the latent budget has survived cumulative waiting w, and assuming no pickup during the next delta waiting seconds. This is not the realized probability of leaving before pickup, which depends on the competing service process.",
        "bus_implication": "The same cumulative budget continues through taxi approaches, transfer buffers and bus queues; onboard travel pauses it. No separate 30-minute bus cap or advance departure feasibility filter applies. Some sampled budgets exceed the full five-day horizon; unfinished journeys still receive no service credit."
    }
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--selection", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    selected = json.loads(args.selection.read_text(encoding="utf-8"))
    result = describe_lognormal(selected["selected_policy"])
    result["selection_source"] = str(args.selection.resolve())
    args.output.write_text(json.dumps(result, indent=2, allow_nan=False), encoding="utf-8")
    print(args.output.resolve())


if __name__ == "__main__":
    main()
