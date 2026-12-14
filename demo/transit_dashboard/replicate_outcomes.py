"""Read-only original-passenger outcomes for the five frozen native seed pairs.

Run after the native runner has completed:
  python -m demo.transit_dashboard.replicate_outcomes
An explicit --check-seed 42 creates a qualified one-seed verification artifact,
never a five-seed report. No simulation, publication, or runtime mutation occurs.
"""
from __future__ import annotations

import argparse
from collections import Counter
import csv
from datetime import datetime, timezone
import hashlib
import json
import math
from pathlib import Path
import statistics

ROOT = Path(__file__).resolve().parents[2]
WORK = ROOT / "output/transit_weekday_native_seeds40_44_20261207"
from demo.transit_dashboard.weekday_replicates import (
    ROUND_AUDIT_FILES, TRIAL_FILES, expected_configuration, validate_completed_trial,
    audit_native_seed, validate_native_only_invariants,
)
from demo.transit_dashboard.compare import build_comparison

SEEDS = (40, 41, 42, 43, 44)
CATEGORIES = ("Direct", "Connected", "Recovery", "Abandoned", "Unfinished")
ABANDON_STAGES = ("direct", "access", "bus", "egress", "recovery", "transfer_after_access", "transfer_after_bus")
CDF_MINUTES = tuple(range(121))


def require(condition, message):
    if not condition:
        raise ValueError(message)


def read(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def sha(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024*1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def write(path, data):
    path = Path(path)
    temporary = path.with_suffix(path.suffix + ".pending")
    temporary.write_text(json.dumps(data, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    temporary.replace(path)


def positive_integer(value, label):
    require(isinstance(value, int) and not isinstance(value, bool) and value > 0, label + " must be a positive integer")
    return value


def finite(value, label):
    require(isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value), label + " must be finite")
    return value


def validate_native_seed_plan(plan):
    require(plan["seeds"] == list(SEEDS) and plan["seed_mode"] == "native-only" and plan["no_refit"] is True,
            "Final analysis requires native-only seeds40-44; joint-seed diagnostics are excluded")
    for arm in ("baseline", "intermodal"):
        config = plan["reference"]["configurations"][arm]
        require(config["simulation_seed"] == config["demand_seed"] == config["patience_policy"]["seed"] == 42,
                "Reference native, demand and patience seeds must be42")


def original_patience_sha256(result):
    """Bind sampled budgets to original demand identities, excluding outcomes."""
    records, seen = [], set()
    for journey in result["journeys"]["journeys"]:
        identity = positive_integer(journey["journey_id"], "Original journey ID")
        require(identity not in seen, "Duplicate original journey ID in patience identity")
        seen.add(identity)
        patience = journey["patience"]
        budget = finite(patience["budget_seconds"], "Sampled patience budget")
        draw = finite(patience["uniform_draw"], "Sampled patience uniform draw")
        require(budget >= 0 and 0 < draw < 1 and patience["key"] == str(identity), "Invalid sampled patience identity")
        require(patience["model_version"] == "original_journey_cumulative_wait_v1", "Unknown original-patience model")
        records.append([identity, float(finite(journey["requested_seconds"], "Original request time")),
            journey["origin"], journey["destination"], positive_integer(journey["passengers"], "Original passengers"),
            patience["key"], float(draw), float(budget), patience["model_version"]])
    records.sort(key=lambda row: row[0])
    return hashlib.sha256(json.dumps(records, separators=(",", ":"), ensure_ascii=True, allow_nan=False).encode()).hexdigest()


def cross_round_identity(evidence, *, complete=True):
    seeds = [row["seed"] for row in evidence]
    require(len(seeds) == len(set(seeds)), "Repeated native seed in evidence")
    require(set(seeds) == set(SEEDS) if complete else len(seeds) == 1 and seeds[0] in SEEDS,
            "Cross-round identity requires all five native seeds")
    demands = {row["paired_original_demand_sha256"] for row in evidence}
    budgets = {row["original_patience_sha256"] for row in evidence}
    injected = {row["injected_demand_sha256"] for row in evidence}
    native_draws = {row["original_party_draws_sha256"] for row in evidence}
    require(len(demands) == len(budgets) == len(injected) == len(native_draws) == 1,
            "Original demand, injection times or sampled patience budgets differ across native-only rounds")
    return {"status": "passed" if complete else "single_seed_identity_only", "seeds": sorted(seeds),
        "demand_seed": 42, "patience_seed": 42, "original_demand_sha256": next(iter(demands)),
        "original_patience_sha256": next(iter(budgets)),
        "injected_demand_sha256": next(iter(injected)), "original_party_draws_sha256": next(iter(native_draws)),
        "definition": ("Exact original OD/time/party demand, native injection times and sampled uniform draws/patience budgets are identical within each pair and across all five native simulator seeds."
                       if complete else "Only this completed native-seed pair has been checked; five-round equality is not yet claimed.")}


def native_index(vehicles, mode):
    require(isinstance(vehicles, list), "Native vehicle journal must be a list")
    index = {}
    for vehicle in vehicles:
        identifier = vehicle["busId" if mode == "bus" else "taxiId"]
        for sample in vehicle["transitMetrics"]["pickupSamples"]:
            request = sample["requestId"]
            require(request not in index, "Duplicate native pickup request")
            index[request] = {**sample, "vehicle_id": identifier}
    return index


def classify_scenario(result, taxis, buses):
    """Count each original party once and require actual completed-leg evidence."""
    report = result["journeys"]
    originals = report["journeys"]
    require(isinstance(originals, list), "Original journey records are required")
    native = {"taxi": native_index(taxis, "taxi"), "bus": native_index(buses, "bus")}
    step = finite(result["configuration"]["step_size"], "Step size")
    require(step > 0, "Step size must be positive")
    counts, parties = Counter({key: 0 for key in CATEGORIES}), Counter({key: 0 for key in CATEGORIES})
    abandon = Counter({key: 0 for key in ABANDON_STAGES})
    stages, seen, used_requests, waiting = Counter(), set(), set(), []
    completed_evidence = []
    for journey in originals:
        identity = journey["journey_id"]
        require(identity not in seen, "Duplicate original journey ID")
        seen.add(identity)
        passengers = positive_integer(journey["passengers"], "Original passengers")
        stage, legs = journey["stage"], journey["legs"]
        stages[stage] += passengers
        if stage == "completed":
            kinds = tuple(leg["kind"] for leg in legs)
            paths = {("direct",): "Direct", ("access", "bus", "egress"): "Connected",
                     ("access", "recovery"): "Recovery"}
            require(kinds in paths, "Unrecognized completed native journey path: " + str(kinds))
            category = paths[kinds]
            require(bool(journey.get("fallback_after_access")) == (category == "Recovery"), "Recovery flag differs from actual completed path")
            wait_ticks, evidence = 0, []
            previous = None
            for leg in legs:
                mode = "bus" if leg["kind"] == "bus" else "taxi"
                require(leg["mode"] == mode, "Leg kind and native mode differ")
                request = leg["request_id"]
                require(request not in used_requests, "Native request assigned to multiple completed original legs")
                used_requests.add(request)
                sample = native[mode].get(request)
                require(sample is not None, "Completed original leg lacks native pickup evidence")
                ready, generation, pickup, completion = (finite(leg.get(key), key) for key in
                    ("ready_tick", "generation_tick", "pickup_tick", "completion_tick"))
                require(ready <= generation <= pickup <= completion, "Invalid completed-leg lifecycle order")
                for local, actual in (("generation_tick", "generationTick"), ("pickup_tick", "pickupTick"), ("completion_tick", "completionTick")):
                    require(sample.get(actual) == leg[local], "Original leg and native lifecycle clocks differ")
                require(sample.get("passengers") == passengers, "Original party and native passenger count differ")
                if mode == "bus":
                    require(sample["vehicle_id"] == leg.get("bus_id") and sample.get("observedRunId") == leg.get("observed_run_id")
                            and sample.get("routeName") == leg.get("line_id"), "Actual bus binding differs")
                if previous:
                    require(previous["destination"] == leg["origin"] and previous["completion_tick"] <= ready,
                            "Completed legs do not form a consecutive passenger journey")
                previous = leg
                wait_ticks += pickup-ready
                evidence.append({"kind": leg["kind"], "mode": mode, "request_id": request,
                    "vehicle_id": sample["vehicle_id"], "pickup_tick": pickup, "completion_tick": completion})
            require(legs[0]["origin"] == journey["origin"] and legs[-1]["destination"] == journey["destination"],
                    "Completed path does not reach the original OD")
            require(journey.get("completion_tick") == legs[-1]["completion_tick"], "Original completion differs from final native leg")
            waiting.append((wait_ticks*step, passengers))
            completed_evidence.append({"journey_id": identity, "passengers": passengers, "category": category, "legs": evidence})
        elif stage == "abandoned":
            category = "Abandoned"
            require(legs and journey.get("completion_tick") is None, "Abandoned journey has inconsistent lifecycle")
            last = legs[-1]
            key = "transfer_after_" + last["kind"] if last.get("completion_tick") is not None else last["kind"]
            require(key in ABANDON_STAGES, "Unknown abandonment stage")
            abandon[key] += passengers
        else:
            require(stage in {"direct", "access", "bus", "egress", "recovery", "transfer_to_bus", "transfer_to_egress"},
                    "Unknown unfinished original-journey stage")
            require(journey.get("completion_tick") is None, "Unfinished journey already has a completion")
            category = "Unfinished"
        counts[category] += passengers
        parties[category] += 1
    generated = sum(counts.values())
    served = sum(counts[key] for key in ("Direct", "Connected", "Recovery"))
    require(generated == report["generated_passengers"] and len(originals) == report["generated_requests"], "Generated count mismatch")
    require(served == report["served_passengers"] and sum(parties[key] for key in ("Direct", "Connected", "Recovery")) == report["completed_requests"], "Completed count mismatch")
    require(counts["Abandoned"] == report["abandoned_passengers"] and parties["Abandoned"] == report["abandoned_requests"], "Abandonment count mismatch")
    require(parties["Abandoned"] + parties["Unfinished"] == report["incomplete_requests"], "Unserved request count mismatch")
    require(parties["Connected"] == report["completed_intermodal_requests"], "Actual completed bus-chain request count mismatch")
    require(generated > 0 and served > 0, "CDF and served-share summaries require positive original and served denominators")
    require(math.isclose(100*served/generated, report["service_rate_percent"], abs_tol=1e-9), "Original passenger service rate mismatch")
    wait_mean = sum(value*weight for value, weight in waiting)/served
    require(math.isclose(wait_mean, report["average_waiting_time_seconds"], abs_tol=1e-6), "Original completed waiting mean mismatch")
    cdf = [100*sum(weight for value, weight in waiting if value <= minute*60)/served for minute in CDF_MINUTES]
    over = 100*sum(weight for value, weight in waiting if value > 7200)/served
    require(math.isclose(cdf[-1]+over, 100, abs_tol=1e-10), "Waiting tail complement mismatch")
    return {"generated_passengers": generated, "served_passengers": served, "counts": dict(counts),
        "requests": dict(parties), "percent_of_generated": {key: 100*counts[key]/generated for key in CATEGORIES},
        "actual_bus_share_of_served_percent": 100*counts["Connected"]/served,
        "abandoned_passengers_by_stage": dict(abandon), "stage_passengers": dict(stages),
        "completed_wait_cdf_percent": cdf, "completed_wait_over_120_minutes_percent": over,
        "completed_wait_mean_seconds": wait_mean, "completed_native_leg_evidence": completed_evidence}


def verify_round(work, plan, seed):
    validate_native_seed_plan(plan)
    destination = work / f"seed_{seed}"
    manifest_path = destination / "round_manifest.json"
    manifest = read(manifest_path)
    require(manifest.get("status") == "passed" and manifest.get("seed") == seed, "Round is not complete and audited")
    source = Path(manifest["source_pair"]).resolve()
    expected_source = Path(plan["reference"]["path"]).resolve() if seed == 42 else destination.resolve()
    require(source == expected_source and manifest["reused"] == (seed == 42), "Unexpected source pair or reuse identity")
    needed = {f"{arm}/{name}" for arm in ("baseline", "intermodal") for name in TRIAL_FILES} | {"comparison.json"}
    require(set(manifest["source_evidence_sha256"]) == needed, "Source manifest omits or adds native evidence")
    require(set(manifest["proof_sha256"]) == set(ROUND_AUDIT_FILES), "Five audit proofs including actual native seed are required")
    for filename, expected_hash in manifest["source_evidence_sha256"].items():
        require(sha(source/filename) == expected_hash, "Native artifact hash changed: " + filename)
    for filename, expected_hash in manifest["proof_sha256"].items():
        require(sha(destination/filename) == expected_hash and read(destination/filename).get("status") == "passed",
                "Audit proof is changed or not passed: " + filename)
    actual_native_seeds = {arm: audit_native_seed(source/arm, seed) for arm in ("baseline", "intermodal")}
    require(read(destination/"native_seed_audit.json")["trials"] == actual_native_seeds,
            "Actual native launch property evidence changed")
    invariants = validate_native_only_invariants(read(destination/"paired_audit.json"),
        read(destination/"patience_audit.json"), plan["reference"]["native_only_invariants"])
    require(manifest["native_only_invariants"] == invariants, "Recorded native-only invariants differ")
    if seed == 42:
        for filename, expected_hash in plan["reference"]["evidence_sha256"].items():
            require(sha(source/filename) == expected_hash, "Frozen seed42 evidence changed: " + filename)
    outcomes, results = {}, {}
    for arm, mode in (("baseline", "door_to_door"), ("intermodal", "intermodal")):
        result = read(source/arm/"metrics.json")
        expected = expected_configuration(plan["reference"]["configurations"][arm], seed, plan["seed_mode"])
        validate_completed_trial(result, expected, plan["reference"]["source_hashes"], mode)
        written = read(source/arm/"configuration.json")
        require(all(written.get(key) == value for key, value in expected.items()) and written["source_hashes"] == result["source_hashes"],
                "Written configuration differs from metrics")
        outcomes[arm] = classify_scenario(result, read(source/arm/"native_taxi_metrics.json"), read(source/arm/"native_bus_journals.json"))
        results[arm] = result
    comparison = build_comparison(results["baseline"], results["intermodal"])
    require(outcomes["baseline"]["generated_passengers"] == outcomes["intermodal"]["generated_passengers"], "Paired original demand differs")
    patience_identity = {original_patience_sha256(result) for result in results.values()}
    require(len(patience_identity) == 1, "Sampled original-journey patience differs within the policy pair")
    return {"seed": seed, **outcomes}, {"seed": seed, "round_manifest": str(manifest_path.resolve()),
        "round_manifest_sha256": sha(manifest_path), "source_pair": str(source),
        "source_evidence_sha256": manifest["source_evidence_sha256"], "proof_sha256": manifest["proof_sha256"],
        "paired_original_demand_sha256": comparison["original_demand_sha256"],
        "original_patience_sha256": next(iter(patience_identity)),
        "injected_demand_sha256": invariants["injected_demand_sha256"],
        "original_party_draws_sha256": invariants["original_party_draws_sha256"],
        "actual_native_seed_evidence": actual_native_seeds}


def summary(values):
    require(len(values) == 5 and all(isinstance(v, (int,float)) and not isinstance(v,bool) and math.isfinite(v) for v in values),
            "All five finite seed values are required")
    return {"mean": statistics.fmean(values), "sample_sd": statistics.stdev(values)}


def aggregate_rows(rows):
    require(len(rows) == 5 and {row["seed"] for row in rows} == set(SEEDS), "Five unique specified seeds are required")
    aggregate = {}
    for arm in ("baseline", "intermodal"):
        values = [row[arm] for row in rows]
        result = {key: summary([value[key] for value in values]) for key in (
            "generated_passengers", "served_passengers", "actual_bus_share_of_served_percent",
            "completed_wait_over_120_minutes_percent", "completed_wait_mean_seconds")}
        for group in ("counts", "requests", "percent_of_generated", "abandoned_passengers_by_stage"):
            keys = ABANDON_STAGES if group == "abandoned_passengers_by_stage" else CATEGORIES
            result[group] = {key: summary([value[group][key] for value in values]) for key in keys}
        result["completed_wait_cdf_percent"] = [summary([value["completed_wait_cdf_percent"][i] for value in values]) for i in range(len(CDF_MINUTES))]
        aggregate[arm] = result
    return aggregate


def calibration_diagnostics(plan, evidence, *, complete):
    """Describe frozen calibration variability, never gate or filter replicas."""
    from demo.transit_dashboard.weekday_experiment import evaluate
    inputs = ROOT/"demo/transit_dashboard/baseline_data/weekday"
    package = read(inputs/"inputs_manifest.json")
    require(package["validation"]["status"] == "passed", "Annual observation input package is not validated")
    require(package["inputs"]["all_year"]["sha256"] == plan["reference"]["source_hashes"]["demand_model"],
            "Annual observation package belongs to a different demand model")
    audit_path = inputs/package["inputs"]["audit"]["path"]
    require(sha(audit_path) == package["inputs"]["audit"]["sha256"], "Frozen annual observation audit changed")
    audit = read(audit_path)
    per_seed = []
    for proof in evidence:
        score = evaluate(read(Path(proof["source_pair"])/"baseline/metrics.json"), audit, "annual")
        per_seed.append({"seed": proof["seed"], "evaluation": score,
            "service_rate_percent": 100*score["service_rate"], "target_service_rate_percent": 100*score["target_service_rate"],
            "signed_service_gap_percentage_points": 100*(score["service_rate"]-score["target_service_rate"]),
            "absolute_service_gap_percentage_points": 100*score["service_absolute_gap"],
            "completed_wait_wasserstein_minutes": score["waiting_wasserstein_seconds"]/60,
            "recorded_checks_passed": score["passed"]})
    fields = ("service_rate_percent", "signed_service_gap_percentage_points", "absolute_service_gap_percentage_points",
              "completed_wait_wasserstein_minutes")
    return {"scope": "Descriptive baseline variation under the frozen law against the annual observation proxy; no refit, filtering or independent-validation claim.",
        "annual_audit": str(audit_path), "annual_audit_sha256": sha(audit_path),
        "input_manifest_sha256": sha(inputs/"inputs_manifest.json"),
        "evaluation_source_sha256": sha(ROOT/"demo/transit_dashboard/weekday_experiment.py"),
        "per_seed": per_seed, "aggregate": {key: summary([row[key] for row in per_seed]) for key in fields} if complete else None,
        "passed_seed_count": sum(row["recorded_checks_passed"] for row in per_seed),
        "failed_seed_ids": [row["seed"] for row in per_seed if not row["recorded_checks_passed"]]}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--work", type=Path, default=WORK)
    parser.add_argument("--check-seed", type=int, choices=SEEDS)
    args = parser.parse_args(argv)
    work = args.work.resolve()
    plan = read(work/"plan.json")
    validate_native_seed_plan(plan)
    require(sha(ROOT/"demo/transit_dashboard/weekday_replicates.py") == plan["runner_sha256"], "Frozen runner source changed")
    if args.check_seed is None:
        metrics = read(work/"summary.json")
        require(metrics["status"] == "completed_verified" and metrics["seeds"] == list(SEEDS) and metrics["ddof"] == 1,
                "Wait for all five native rounds and their verified summary")
        require(metrics["seed_mode"] == "native-only", "Joint-seed summary is excluded from final analysis")
        require(metrics["plan_sha256"] == sha(work/"plan.json"), "Verified statistics belong to a different plan")
    seeds = (args.check_seed,) if args.check_seed is not None else SEEDS
    rows, evidence = [], []
    for seed in seeds:
        row, proof = verify_round(work, plan, seed)
        rows.append(row); evidence.append(proof)
    output = {"schema_version": 1, "kind": "weekday_original_passenger_outcomes", "seeds": list(seeds),
        "seed_mode": "native-only", "cross_round_identity": cross_round_identity(evidence, complete=args.check_seed is None),
        "status": "single_seed_check_only" if args.check_seed is not None else "completed_verified", "ddof": 1,
        "created_at_utc": datetime.now(timezone.utc).isoformat(), "cdf_minutes": list(CDF_MINUTES),
        "per_seed": rows, "aggregate": aggregate_rows(rows) if args.check_seed is None else None,
        "calibration_diagnostics": calibration_diagnostics(plan, evidence, complete=args.check_seed is None),
        "plan_sha256": sha(work/"plan.json"), "analysis_sha256": sha(__file__), "evidence": evidence,
        "definitions": {
            "population": "Each original requested passenger is counted once, weighted by original party size. Unfinished passengers at the common horizon remain in the denominator.",
            "Connected": "Original journey completed its access taxi, actual native bus pickup/alighting, and egress taxi to the original destination. A plan or access leg alone does not count.",
            "Recovery": "Original journey completed access plus recovery taxi without a bus ride. It is not counted as a bus-chain passenger.",
            "Direct": "Original journey completed one direct taxi leg, including distance-ineligible direct fallbacks.",
            "Abandoned": "Original journey ended abandoned before reaching its final destination.",
            "Unfinished": "Original journey was neither completed nor abandoned when the native simulation reached the fixed horizon.",
            "actual_bus_share_of_served_percent": "100 * completed bus-chain original passengers / all original passengers reaching their final destination, separately per seed.",
            "waiting": "Passenger-weighted total original-journey waiting among completed original passengers: sum of native pickup_tick minus leg ready_tick times simulation step. Includes transfer buffers and controller delays. No duplicate taxi-leg passenger weighting.",
            "cdf": "At each integer minute0..120, passenger-weighted completed waiting CDF within each seed; then equal-weight mean and sample SD of five CDF values. No pooled cross-seed passengers.",
            "uncertainty": "Mean and sample SD(ddof1) across exactly five seeds. Descriptive seed variability, not confidence intervals or a new calibration."}}
    target = work/(f"passenger_outcomes_seed{args.check_seed}_check.json" if args.check_seed is not None else "passenger_outcomes.json")
    write(target, output)
    if args.check_seed is None:
        flat = []
        for row in rows:
            for arm in ("baseline", "intermodal"):
                value = row[arm]
                flat.append({"seed": row["seed"], "scenario": arm, "generated_passengers": value["generated_passengers"],
                    "served_passengers": value["served_passengers"], **{key+"_passengers": value["counts"][key] for key in CATEGORIES},
                    **{key+"_percent_of_generated": value["percent_of_generated"][key] for key in CATEGORIES},
                    "actual_bus_share_of_served_percent": value["actual_bus_share_of_served_percent"],
                    "completed_wait_over_120_minutes_percent": value["completed_wait_over_120_minutes_percent"]})
        with (work/"passenger_outcomes.csv").open("w", newline="", encoding="utf-8") as stream:
            writer = csv.DictWriter(stream, fieldnames=list(flat[0])); writer.writeheader(); writer.writerows(flat)
    print(json.dumps({"status": output["status"], "output": str(target), "seeds": list(seeds)}))


if __name__ == "__main__":
    main()
