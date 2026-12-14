"""Independently audit native cancellations and original-party patience draws.

Exposure is reconstructed from lifecycle timestamps, never from the cached
abandonment_wait_ticks value. A paired proof also binds each draw to its exact
original requested OD, time and party size, and checks common native inputs.
"""
from __future__ import annotations
import argparse
from collections import Counter
from datetime import date, timedelta
import hashlib
import json
import math
from pathlib import Path
from demo.transit_dashboard.helpers.transit_patience import sample_patience, validate_patience


class PatienceAuditError(ValueError):
    pass


def require(condition, message):
    if not condition:
        raise PatienceAuditError(message)


def finite(value, label):
    require(not isinstance(value, bool) and isinstance(value, (float, int)) and math.isfinite(value),
            f"{label} must be finite")
    return value


def tick(value, label):
    finite(value, label)
    require(int(value) == value and value >= 0, f"{label} must be a nonnegative native tick")
    return int(value)


def independent_wait_ticks(journey, end):
    """Sum pre-pickup and transfer-gap exposure from raw leg clocks."""
    identifier = journey["journey_id"]
    generated = tick(journey["generation_tick"], f"Journey {identifier} generation")
    require(end >= generated, f"Journey {identifier} ends before generation")
    legs = journey["legs"]
    waited = 0
    previous_completion = generated
    for index, leg in enumerate(legs):
        ready = tick(leg["ready_tick"], f"Journey {identifier} leg ready")
        created = tick(leg["generation_tick"], f"Journey {identifier} leg generation")
        require(ready == previous_completion and ready <= created <= end,
                f"Journey {identifier} has a gap or overlap in its waiting clock")
        pickup, completion = leg.get("pickup_tick"), leg.get("completion_tick")
        if pickup is None:
            require(index == len(legs) - 1 and completion is None,
                    f"Journey {identifier} has a completed or superseded unpicked leg")
            waited += end - ready
        else:
            pickup = tick(pickup, f"Journey {identifier} pickup")
            require(created <= pickup <= end, f"Journey {identifier} pickup is outside its lifecycle")
            waited += pickup - ready
            if completion is None:
                require(index == len(legs) - 1, f"Journey {identifier} starts a transfer while onboard")
            else:
                completion = tick(completion, f"Journey {identifier} completion")
                require(pickup <= completion <= end, f"Journey {identifier} completion is outside its lifecycle")
                previous_completion = completion
    if not legs:
        waited = end - generated
    elif legs[-1].get("completion_tick") is not None and journey["stage"] != "completed":
        require(legs[-1]["kind"] in {"access", "bus"},
                f"Journey {identifier} claims waiting after its final destination")
        waited += end - legs[-1]["completion_tick"]
    return waited


def native_pickups(journals):
    samples = {}
    for vehicle in journals:
        metrics = vehicle.get("transitMetrics", {})
        require(metrics.get("version") == 1, "Native lifecycle journal version is unavailable")
        for row in metrics.get("pickupSamples", []):
            identifier = row["requestId"]
            require(identifier not in samples, f"Native request {identifier} appears in multiple pickup journals")
            samples[identifier] = row
    return samples


def audit_result(result, export, journals):
    settings = result["configuration"]
    policy = validate_patience(settings["patience_policy"])
    require(policy["family"] != "disabled", "An active patience policy is required")
    require(result.get("mode") == "live" and result.get("at_horizon") is True,
            "Audit requires a completed native run at its requested horizon")
    step = finite(settings["step_size"], "Native step size")
    require(step > 0, "Native step size must be positive")
    state = export["state"]
    final_tick = tick(state["tick"], "Final native clock")
    require(state.get("mode") == "live", "A preview export cannot certify native cancellation")
    elapsed = finite(state["seconds"], "Exported elapsed seconds")
    require(abs(elapsed - settings["duration_seconds"]) <= step + 1e-7
            and abs(elapsed - result["elapsed_seconds"]) <= step + 1e-7,
            "Recorded clocks do not reach the configured native horizon")
    start_tick = final_tick - round(elapsed / step)
    require(start_tick >= 0, "Exported simulation clock has an invalid start")
    rows = result["journeys"]["journeys"]
    events = state["demand"]["events"]
    require(len(events) == len(rows), "Generated original events do not reconcile with journey records")
    require(result["journeys"]["generated_requests"] == len(rows), "Generated request total is inconsistent")
    require(result["journeys"]["generated_passengers"] == sum(j["passengers"] for j in rows),
            "Generated passenger total is inconsistent")
    require(validate_patience(result["journeys"]["patience_model"]) == policy,
            "Reported journey policy differs from the native run configuration")
    picked_up = native_pickups(journals)
    cancelled = transfers = abandoned = abandoned_passengers = 0
    budgets, request_ids, cancelled_ids = [], set(), set()
    max_excess = 0.0
    other_reasons = Counter()
    for ordinal, (j, event) in enumerate(zip(rows, events), 1):
        label = f"Journey {ordinal}"
        require(j["journey_id"] == ordinal, "Original journey order or identity changed")
        for key in ("origin", "destination", "passengers"):
            require(j[key] == event[key], f"{label} does not match its original {key}")
        require(j["requested_seconds"] == event["time_seconds"], f"{label} original request time changed")
        require(j["generation_tick"] == start_tick + math.ceil(event["time_seconds"] / step - 1e-8),
                f"{label} generation clock differs from its original scheduled event")
        require(isinstance(j["passengers"], int) and not isinstance(j["passengers"], bool) and j["passengers"] > 0,
                f"{label} must retain one positive original party size")
        evidence = j["patience"]
        key = str(event.get("patience_key", ordinal))
        draw = sample_patience(policy, key)
        require(draw == {k: evidence.get(k) for k in draw}, f"{label} budget does not match its original-party draw")
        budgets.append({"journey_id": ordinal, "origin": j["origin"], "destination": j["destination"],
                        "requested_seconds": j["requested_seconds"], "passengers": j["passengers"], **draw})
        for leg in j["legs"]:
            rid = leg["request_id"]
            require(rid not in request_ids, f"Native request {rid} is attributed to multiple journey legs")
            request_ids.add(rid)
            native = picked_up.get(rid)
            if leg.get("pickup_tick") is None:
                require(native is None, f"{label} unpicked/canceled leg appears in a native pickup journal")
            else:
                require(native is not None, f"{label} pickup lacks native journal evidence")
                require(native["pickupTick"] == leg["pickup_tick"] and native.get("completionTick") == leg.get("completion_tick"),
                        f"{label} lifecycle timestamps do not match the native journal")
                if "passengers" in native:
                    require(native["passengers"] == j["passengers"], f"{label} native leg split or changed its party")
        is_abandoned = j["stage"] == "abandoned"
        if j["stage"] == "completed":
            require(j["legs"] and all(leg.get("completion_tick") is not None for leg in j["legs"])
                    and j.get("completion_tick") == j["legs"][-1]["completion_tick"],
                    f"{label} claimed final completion without completed native legs")
        end = tick(j["abandoned_tick"], f"{label} abandonment") if is_abandoned else final_tick
        require(end <= final_tick, f"{label} abandonment follows the final snapshot")
        waiting_ticks = independent_wait_ticks(j, end)
        exposure = waiting_ticks * step
        budget = draw["budget_seconds"]
        excess = exposure - budget
        max_excess = max(max_excess, excess)
        require(excess <= step + 1e-6, f"{label} cumulative waiting exceeded its budget by more than one native tick")
        if j.get("abandonment_reason") != "passenger_patience_exhausted":
            if is_abandoned:
                other_reasons[j.get("abandonment_reason", "unspecified")] += 1
            continue
        require(is_abandoned, f"{label} patience exhaustion is not terminal abandonment")
        abandoned += 1
        abandoned_passengers += j["passengers"]
        require(exposure + 1e-7 >= budget, f"{label} left before its tolerance expired")
        require(j.get("abandonment_wait_ticks") == waiting_ticks,
                f"{label} cached abandonment wait disagrees with independent lifecycle reconstruction")
        require(abs(evidence["total_wait_seconds_at_abandonment"] - exposure) <= 1e-6,
                f"{label} recorded waiting exposure disagrees with its lifecycle")
        expected_deadline = end - (waiting_ticks - math.ceil(budget / step - 1e-8))
        require(evidence["deadline_tick"] == expected_deadline and evidence["expired_tick"] == end,
                f"{label} recorded patience deadline is inconsistent")
        observed = tick(evidence["observed_tick"], f"{label} observed cancellation")
        require(end <= observed <= final_tick, f"{label} cancellation observation is inconsistent")
        lateness = finite(evidence["cancellation_lateness_seconds"], f"{label} cancellation lateness")
        require(0 <= lateness <= step + 1e-7 and abs(lateness - (end - expected_deadline) * step) <= 1e-6,
                f"{label} cancellation lateness is inconsistent")
        last = j["legs"][-1] if j["legs"] else None
        if last is not None and last.get("pickup_tick") is None:
            receipt = evidence.get("native_cancellation", {})
            require(receipt.get("confirmed") is True, f"{label} lacks confirmed native cancellation")
            native = receipt.get("native_response", {})
            data = native.get("data", [])
            require(native.get("status") == "ok" and len(data) == 1,
                    f"{label} native cancellation response was not successful")
            require(data[0].get("requestId") == last["request_id"] and data[0].get("status") == "ok",
                    f"{label} native cancellation receipt identifies a different or failed request")
            require(observed == end, f"{label} active cancellation was backdated")
            require(last["request_id"] not in cancelled_ids, f"{label} duplicates a cancellation receipt")
            cancelled_ids.add(last["request_id"])
            cancelled += 1
        else:
            require(last is None or last.get("completion_tick") is not None,
                    f"{label} patience cancellation occurred while onboard")
            require("native_cancellation" not in evidence, f"{label} transfer gap has an unrelated native cancellation receipt")
            transfers += 1
    report = result["journeys"]
    require(report["patience_abandoned_requests"] == abandoned and report["patience_abandoned_passengers"] == abandoned_passengers,
            "Patience abandonment totals disagree with original-party lifecycle records")
    digest = hashlib.sha256(json.dumps(budgets, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    return {"status": "passed", "requests": len(rows), "passengers": sum(j["passengers"] for j in rows),
            "native_confirmed_cancellations": cancelled, "transfer_gap_abandonments": transfers,
            "patience_abandoned_requests": abandoned, "patience_abandoned_passengers": abandoned_passengers,
            "other_abandonment_reasons": dict(other_reasons), "maximum_budget_overshoot_seconds": max_excess,
            "native_pickup_records_checked": len(picked_up), "original_party_draws_sha256": digest,
            "exposure_basis": "Independent sum of ready-to-pickup waits and unserved/transfer waiting through the terminal clock; onboard time excluded",
            "budgets": budgets}


def audit_run(folder):
    folder = Path(folder)
    result = json.loads((folder / "metrics.json").read_text(encoding="utf-8"))
    export = json.loads((folder / "experiment.json").read_text(encoding="utf-8"))
    journals = []
    for name in ("native_taxi_metrics.json", "native_bus_journals.json"):
        path = folder / name
        if path.is_file():
            journals.extend(json.loads(path.read_text(encoding="utf-8")))
    return audit_result(result, export, journals)


def audit_pair(folder):
    folder = Path(folder)
    results = [json.loads((folder / name / "metrics.json").read_text(encoding="utf-8")) for name in ("baseline", "intermodal")]
    for result in results:
        settings = result["configuration"]
        first = date.fromisoformat(settings["service_date"])
        require(first.weekday() == 0 and settings["duration_seconds"] == 432000 and settings["start_time"] in ("00:00", "00:00:00"),
                "Paired scenario must span Monday through Friday from midnight")
        require(result["bus_supply"]["timetable_fallback_runs"] == 0, "Paired bus supply contains timetable fallback")
        expected = [(first + timedelta(days=i)).isoformat() for i in range(5)]
        require([row["date"] for row in result["bus_supply"]["daily"]] == expected,
                "Paired GPS coverage does not match its five weekdays")
    for key in ("taxi_count", "simulation_seed", "demand_seed", "dispatch_interval_seconds", "max_wait_seconds",
                "demand_multiplier", "duration_seconds", "service_date", "start_time", "step_size", "microtransit_capacity",
                "fleet_placement_policy", "dispatch_policy", "reservation_lookahead_seconds", "patience_policy"):
        require(results[0]["configuration"].get(key) == results[1]["configuration"].get(key), f"Paired input {key} differs")
    require(results[0]["source_hashes"] == results[1]["source_hashes"], "Paired native/source fingerprints differ")
    require(results[0]["bus_supply"].get("bundle_sha256") == results[1]["bus_supply"].get("bundle_sha256"),
            "Paired observed bus bundles differ")
    a, b = [audit_run(folder / name) for name in ("baseline", "intermodal")]
    require(a["budgets"] == b["budgets"], "Paired policies did not use identical original events and original-party draws")
    return {"status": "passed", "weekday_window": "Monday-Friday; 120h",
            "common_patience_budgets": len(a["budgets"]), "original_party_draws_sha256": a["original_party_draws_sha256"],
            "baseline": {k: v for k, v in a.items() if k != "budgets"},
            "intermodal": {k: v for k, v in b.items() if k != "budgets"}}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--pair", type=Path)
    mode.add_argument("--run", type=Path)
    args = parser.parse_args(argv)
    result = audit_pair(args.pair) if args.pair else audit_run(args.run)
    if args.run:
        result = {key: value for key, value in result.items() if key != "budgets"}
    folder = args.pair or args.run
    (folder / "patience_audit.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
