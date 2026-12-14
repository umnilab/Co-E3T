"""Run and audit five frozen weekday policy pairs, then report mean/sample SD.

No calibration or default dashboard publication occurs here. Each new trial
owns a fresh simulator; pairs run sequentially. Existing seed-42 evidence is
read-only. A failed or incomplete seed stops the study rather than being omitted.
"""
from __future__ import annotations

import argparse
import copy
import csv
from datetime import datetime, timezone
import gc
import hashlib
import json
import math
from pathlib import Path
import re
import statistics
from contextlib import contextmanager

from .compare import METRICS, FLEET_METRICS, build_comparison, validate_native_result

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
SEEDS = (40, 41, 42, 43, 44)
DEFAULT_WORK = ROOT / "output/transit_weekday_native_seeds40_44_20261207"
DEFAULT_REFERENCE = ROOT / "output/transit_weekday_calibration_20261206/comparison_final"
TRIAL_FILES = ("configuration.json", "metrics.json", "experiment.json", "native_run.json",
               "native_run_contract.json", "native_bus_journals.json", "native_taxi_metrics.json",
               "vehicle_lifecycle.json", "replay_scene.json", "replay_frames.jsonl.gz", "replay_recording.json")
AUDIT_FILES = ("paired_audit.json", "patience_audit.json", "reactive_assignment_audit.json", "initial_position_audit.json")
ROUND_AUDIT_FILES = (*AUDIT_FILES, "native_seed_audit.json")
METRIC_IDS = tuple(row[0] for row in (*METRICS, *FLEET_METRICS))


def require(condition, message):
    if not condition:
        raise ValueError(message)


def read(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def sha(path):
    checksum = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            checksum.update(chunk)
    return checksum.hexdigest()


def write(path, value):
    from .experiment import _write_json
    _write_json(path, value)


def utc():
    return datetime.now(timezone.utc).isoformat()


def expected_configuration(reference_configuration, seed, seed_mode):
    require(seed_mode in {"joint", "native-only"}, "Unknown seed mode")
    require(isinstance(seed, int) and not isinstance(seed, bool) and seed in SEEDS, "Expected seed 40-44")
    expected = copy.deepcopy(reference_configuration)
    expected["simulation_seed"] = seed
    expected["demand_seed"] = seed if seed_mode == "joint" else 42
    expected["patience_policy"]["seed"] = seed if seed_mode == "joint" else 42
    return expected


def validate_completed_trial(result, expected, source_hashes, mode):
    """Reject partial, mismatched or preview results without changing artifacts."""
    validate_native_result(result, mode)
    require(result.get("configuration") == expected, "Completed trial configuration differs from frozen expected configuration")
    require(result.get("source_hashes") == source_hashes, "Completed trial source fingerprints differ")
    require(result.get("simulation_seed") == expected["simulation_seed"], "Native simulation seed differs")
    require(result.get("mode") == "live" and result.get("at_horizon") is True,
            "Completed trial requires a live native horizon")
    require(result.get("elapsed_seconds") == expected["duration_seconds"], "Completed trial duration differs")
    return result


def sample_summary(values):
    require(len(values) == 5, "Exactly five values are required; failed seeds cannot be omitted")
    require(all(isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) for v in values),
            "Metric values must be finite numeric values")
    return {"mean": statistics.fmean(values), "sample_sd": statistics.stdev(values)}


def audit_native_seed(folder, expected_seed):
    """Bind the seed to the actual native launch properties, not result labels."""
    folder = Path(folder)
    native = read(folder / "native_run.json")
    properties = Path(native["simulation_directory"]) / "data/Data.properties"
    content = properties.read_text(encoding="utf-8-sig")
    values = {}
    for key in ("RANDOM_SEED", "NETWORK_LISTEN_PORT"):
        matches = re.findall(r"^\s*" + key + r"\s*[:=]\s*(.*?)\s*$", content, flags=re.MULTILINE)
        require(len(matches) == 1 and re.fullmatch(r"[0-9]+", matches[0]) is not None,
                "Native properties require exactly one integer " + key)
        values[key] = int(matches[0])
    require(values["RANDOM_SEED"] == expected_seed, "Actual native RANDOM_SEED differs from the expected round")
    require(values["NETWORK_LISTEN_PORT"] == native["port"], "Native properties port differs from native_run.json")
    return {"status": "passed", "expected_seed": expected_seed, "native_seed": values["RANDOM_SEED"],
            "native_port": values["NETWORK_LISTEN_PORT"], "properties_path": str(properties.resolve()),
            "properties_sha256": sha(properties), "native_run_sha256": sha(folder / "native_run.json")}


def validate_native_only_invariants(pair_proof, patience_proof, reference_invariants):
    """Check actual injected originals and original-party draws across rounds."""
    values = {"original_demand_sha256": pair_proof["original_demand_sha256"],
              "injected_demand_sha256": pair_proof["trials"]["baseline"]["injected_demand_sha256"],
              "original_party_draws_sha256": patience_proof["original_party_draws_sha256"]}
    require(pair_proof["trials"]["intermodal"]["injected_demand_sha256"] == values["injected_demand_sha256"],
            "Policies did not inject identical original demand")
    require(values == reference_invariants,
            "Native-only round differs from seed42 original demand, injection times or original-party patience budgets")
    return values


def summarize_comparisons(comparisons_by_seed, expected_seeds=SEEDS):
    """Average the five per-seed metrics, not pooled passenger denominators."""
    expected_seeds = tuple(expected_seeds)
    require(len(expected_seeds) == 5 and len(set(expected_seeds)) == 5, "Exactly five distinct seeds are required")
    require(set(comparisons_by_seed) == set(expected_seeds), "Missing or unexpected seed; all five completed pairs are required")
    indexed = {}
    for seed in expected_seeds:
        comparison = comparisons_by_seed[seed]
        rows = comparison.get("metrics")
        require(isinstance(rows, list) and len(rows) == len(METRIC_IDS), "Expected all 14 comparison metrics")
        require(len({row["metric"] for row in rows}) == len(rows), "Duplicate metric IDs")
        require({row["metric"] for row in rows} == set(METRIC_IDS), "Missing or unexpected metric IDs")
        indexed[seed] = {row["metric"]: row for row in rows}
    metrics = []
    for identifier in METRIC_IDS:
        reference = indexed[expected_seeds[0]][identifier]
        rows = []
        for seed in expected_seeds:
            row = indexed[seed][identifier]
            require(all(row.get(key) == reference.get(key) for key in ("label", "unit", "difference_unit")),
                    "Metric units or labels differ between seeds")
            for key in ("baseline", "intermodal", "difference"):
                value = row.get(key)
                require(isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value),
                        f"Non-finite or unavailable {identifier} {key} at seed {seed}")
            require(math.isclose(row["difference"], row["intermodal"] - row["baseline"], rel_tol=1e-12, abs_tol=1e-10),
                    "Recorded paired difference does not equal intermodal minus baseline")
            rows.append({"seed": seed, **{key: row[key] for key in ("baseline", "intermodal", "difference")}})
        metrics.append({"metric": identifier, "label": reference["label"], "unit": reference["unit"],
            "difference_unit": reference["difference_unit"],
            "baseline": sample_summary([row["baseline"] for row in rows]),
            "intermodal": sample_summary([row["intermodal"] for row in rows]),
            "paired_difference": sample_summary([row["difference"] for row in rows]), "per_seed": rows})
    return {"rounds": 5, "ddof": 1, "seeds": list(expected_seeds), "metrics": metrics,
            "definitions": {"sample_sd": "Sample standard deviation across five per-seed values, denominator n-1=4.",
                "service_rate": "Arithmetic mean of the five per-seed service rates; not a ratio of pooled totals.",
                "paired_difference": "Intermodal minus door-to-door within each seed; mean and sample SD are computed from those five differences.",
                "waiting": "Each seed's passenger-weighted waiting mean among completed original journeys; then equal-weight mean across seeds.",
                "uncertainty": "Descriptive variability across five paired random realizations; no refit or omitted seeds."}}


def frozen_reference(reference):
    results = {name: read(reference / name / "metrics.json") for name in ("baseline", "intermodal")}
    build_comparison(results["baseline"], results["intermodal"])
    for name, result in results.items():
        c = result["configuration"]
        required = {"taxi_count": 18, "simulation_seed": 42, "demand_seed": 42,
            "dispatch_interval_seconds": 60, "demand_multiplier": 1, "duration_seconds": 432000,
            "service_date": "2025-02-17", "start_time": "00:00:00", "microtransit_capacity": 6,
            "max_wait_seconds": 86400, "reservation_lookahead_seconds": 0,
            "bus_supply_mode": "observed_replay", "gps_gap_policy": "unavailable", "replay_interval_seconds": 60,
            "patience_policy": {"family": "lognormal", "seed": 42, "median_seconds": 1200., "sigma": 3.}}
        require(all(c.get(key) == value for key, value in required.items()), "Reference differs from the frozen selected weekday model")
        validate_completed_trial(result, c, result["source_hashes"], "door_to_door" if name == "baseline" else "intermodal")
    strategy = results["intermodal"]["configuration"]["service_strategy"]
    require(all(strategy.get(key) == value for key, value in {
        "feeder_distance_ratio_limit": .75, "detour_ratio_limit": 1.5, "feeder_fleet_policy": "reactive_bus_stop",
        "feeder_reuse_radius_miles": 5, "connection_selection": "distance_only", "max_bus_wait_seconds": None}.items()),
        "Reference connecting strategy differs from the frozen policy")
    evidence = {f"{name}/{file}": sha(reference / name / file) for name in results for file in TRIAL_FILES}
    for file in ("comparison.json", *AUDIT_FILES):
        require(file == "comparison.json" or read(reference / file).get("status") == "passed", "Reference audit did not pass")
        evidence[file] = sha(reference / file)
    pair_proof, patience_proof = read(reference / "paired_audit.json"), read(reference / "patience_audit.json")
    invariants = {"original_demand_sha256": pair_proof["original_demand_sha256"],
                  "injected_demand_sha256": pair_proof["trials"]["baseline"]["injected_demand_sha256"],
                  "original_party_draws_sha256": patience_proof["original_party_draws_sha256"]}
    return {"path": str(reference.resolve()), "source_hashes": results["baseline"]["source_hashes"],
            "configurations": {name: result["configuration"] for name, result in results.items()},
            "evidence_sha256": evidence,
            "native_seed_evidence": {name: audit_native_seed(reference / name, 42) for name in results},
            "native_only_invariants": invariants,
            "previous_wall_seconds": {name: result["wall_seconds"] for name, result in results.items()}}


def check_source_context(context, expected):
    require(context["source_hashes"] == expected, "Current context differs from frozen source/native fingerprints")
    # Re-read source files before every trial. Reconstruct the pre-runtime config
    # used by prepare_context rather than hashing its subsequently mounted copy.
    from .experiment import DEFAULT_CONFIG, source_fingerprints
    from demo import read_run_config
    current = source_fingerprints(read_run_config(str(DEFAULT_CONFIG)), context["bundle"],
                                  context["source_paths"]["network"], context["native_runtime"])
    require(current == expected, "Source/native fingerprints changed during replicate execution")


@contextmanager
def exclusive_work(work):
    """An OS lock releases on process exit; no stale-PID guessing or port kills."""
    path = work / ".runner.lock"
    with path.open("a+b") as stream:
        stream.seek(0, 2)
        if stream.tell() == 0:
            stream.write(b"0"); stream.flush()
        stream.seek(0)
        if __import__("os").name == "nt":
            import msvcrt
            msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            yield
        finally:
            stream.seek(0)
            if __import__("os").name == "nt":
                msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(stream, fcntl.LOCK_UN)


def register_plan(work, reference, seed_mode):
    frozen = frozen_reference(reference)
    plan = {"schema_version": 1, "kind": "weekday_frozen_paired_replicates", "seeds": list(SEEDS),
            "seed_mode": seed_mode, "seed_scope": ("Native, demand and original-party patience seeds vary jointly; within each policy pair all three match."
                if seed_mode == "joint" else "Only the native seed varies; demand and original-party patience seeds remain 42 in every round."),
            "reference": frozen, "runner_sha256": sha(__file__), "execution": "Sequential fresh owned native containers; intermodal first within each new pair.",
            "reuse_seed": 42, "no_refit": True, "failed_seed_policy": "Stop; preserve evidence and do not omit failed or incomplete rounds.",
            "expected_new_trials": 8, "previous_pair_wall_seconds": sum(frozen["previous_wall_seconds"].values()),
            "estimated_new_native_wall_seconds": 4 * sum(frozen["previous_wall_seconds"].values())}
    destination = work / "plan.json"
    if destination.exists():
        old = read(destination)
        require({k: v for k, v in old.items() if k != "registered_at_utc"} == plan,
                "Existing registered plan differs; do not mix studies or alter frozen inputs")
        return old
    plan["registered_at_utc"] = utc()
    write(destination, plan)
    return plan


def require_trial_files(folder):
    for file in TRIAL_FILES:
        require((folder / file).is_file(), f"Completed trial is missing evidence: {folder / file}")
    require(not (folder / "failure.json").exists(), f"Trial has a recorded native failure: {folder}")


def audit_completed_pair(pair, destination, *, reused=False, plan):
    from .audit_paired_experiment import audit_pair
    from .audit_weekday_patience import audit_pair as audit_patience
    from .audit_reactive_fleet import audit_pair as audit_reactive
    proof = audit_pair(pair, expected_duration=432000)
    patience, reactive = audit_patience(pair), audit_reactive(pair)
    seed = read(pair / "baseline/configuration.json")["simulation_seed"]
    native_seed_proof = {"status": "passed", "seed": seed,
                        "trials": {name: audit_native_seed(pair / name, seed) for name in ("baseline", "intermodal")}}
    invariants = None
    if plan["seed_mode"] == "native-only":
        invariants = validate_native_only_invariants(proof, patience, plan["reference"]["native_only_invariants"])
    require(proof["initial_positions"]["status"] == "passed", "Measured initial-position equality is required for every round")
    for name, value in (("paired_audit.json", proof), ("patience_audit.json", patience),
                        ("reactive_assignment_audit.json", reactive), ("initial_position_audit.json", proof["initial_positions"]),
                        ("native_seed_audit.json", native_seed_proof)):
        require(value["status"] == "passed", "Native replicate audit failed: " + name)
        write(destination / name, value)
    from .collect_weekday_study import journey_breakdown
    write(destination / "journey_breakdown.json", journey_breakdown({name: read(pair / name / "metrics.json")
                                                                   for name in ("baseline", "intermodal")}))
    evidence = {f"{name}/{file}": sha(pair / name / file) for name in ("baseline", "intermodal") for file in TRIAL_FILES}
    evidence["comparison.json"] = sha(pair / "comparison.json")
    record = {"schema_version": 1, "status": "passed", "seed": read(pair / "baseline/configuration.json")["simulation_seed"],
        "reused": reused, "source_pair": str(pair.resolve()), "baseline_run": str((pair / "baseline").resolve()),
        "connecting_run": str((pair / "intermodal").resolve()), "audit_path": str((destination / "paired_audit.json").resolve()),
        "source_evidence_sha256": evidence, "proof_sha256": {name: sha(destination / name) for name in ROUND_AUDIT_FILES},
        "native_only_invariants": invariants}
    write(destination / "round_manifest.json", record)
    return record


def execute_round(work, seed, plan, context, *, resume):
    from .experiment import run_trial
    from .audit_paired_experiment import audit_trial
    destination = work / f"seed_{seed}"
    destination.mkdir(exist_ok=True)
    source = Path(plan["reference"]["path"]) if seed == 42 else destination
    previous_manifest = destination / "round_manifest.json"
    if previous_manifest.exists():
        require(resume, "Completed round exists; use --resume to verify its saved evidence")
        previous = read(previous_manifest)
        require(previous.get("status") == "passed" and previous.get("seed") == seed
                and Path(previous["source_pair"]).resolve() == source.resolve(),
                "Saved round manifest differs from the registered seed/source")
        for file, expected_hash in previous["source_evidence_sha256"].items():
            require(sha(source / file) == expected_hash, "Completed round evidence changed before resume: " + file)
        for file, expected_hash in previous["proof_sha256"].items():
            require(sha(destination / file) == expected_hash, "Completed round proof changed before resume: " + file)
        saved_native_seeds = read(destination / "native_seed_audit.json")["trials"]
        require(saved_native_seeds == {name: audit_native_seed(source / name, seed) for name in ("baseline", "intermodal")},
                "Native launch properties changed before resume")
    configurations = {name: expected_configuration(config, seed, plan["seed_mode"])
                      for name, config in plan["reference"]["configurations"].items()}
    if seed == 42:
        # Validate every original byte again, even on resume. Audits are written
        # only to the new study, never back into the source reference folder.
        for file, expected_hash in plan["reference"]["evidence_sha256"].items():
            require(sha(source / file) == expected_hash, "Seed-42 source evidence changed: " + file)
    for name in ("intermodal", "baseline"):
        check_source_context(context, plan["reference"]["source_hashes"])
        folder, expected = source / name, configurations[name]
        if (folder / "metrics.json").exists():
            require(seed == 42 or resume, "Completed output exists; use --resume to verify and reuse it")
            require_trial_files(folder)
            result = read(folder / "metrics.json")
        else:
            require(seed != 42, "Seed-42 reference is incomplete")
            require(not folder.exists() or not any(folder.iterdir()),
                    f"Partial trial retained at {folder}; stop for review, never silently overwrite or omit it")
            settings = {key: expected[key] for key in ("taxi_count", "max_wait_seconds", "simulation_seed", "demand_seed",
                "dispatch_interval_seconds", "demand_multiplier", "reservation_lookahead_seconds", "service_strategy",
                "patience_policy", "replay_interval_seconds")}
            print(f"Seed {seed}: starting {name}; frozen policy; seed mode {plan['seed_mode']}", flush=True)
            result = run_trial(context, output_dir=folder, **settings)
            require_trial_files(folder)
        validate_completed_trial(result, expected, plan["reference"]["source_hashes"],
                                 "door_to_door" if name == "baseline" else "intermodal")
        audit_native_seed(folder, seed)
        proof = audit_trial(folder, result, require_savings=name == "intermodal", detour_limit=1.5)
        write(destination / f"{name}_trial_audit.json", proof)
        del result, proof
        gc.collect()
    results = {name: read(source / name / "metrics.json") for name in ("baseline", "intermodal")}
    comparison = build_comparison(results["baseline"], results["intermodal"])
    if seed != 42 and not (source / "comparison.json").exists():
        write(source / "comparison.json", comparison)
    require((source / "comparison.json").exists(), "Completed pair lacks its recorded comparison")
    record = audit_completed_pair(source, destination, reused=seed == 42, plan=plan)
    if seed == 42:
        write(destination / "reuse.json", {"source_pair": str(source.resolve()), "unchanged_source_evidence": True,
            "registered_reference_sha256": plan["reference"]["evidence_sha256"],
            "recomputed_audit_manifest": "round_manifest.json"})
    print(f"Seed {seed}: all native, patience, reactive fleet and initial-position audits passed", flush=True)
    return record


def aggregate(work, plan):
    comparisons, pairs = {}, []
    for seed in SEEDS:
        destination = work / f"seed_{seed}"
        record = read(destination / "round_manifest.json")
        require(record.get("status") == "passed" and record.get("seed") == seed, "Missing or failed seed audit")
        source = Path(record["source_pair"])
        for name, expected_hash in record["source_evidence_sha256"].items():
            require(sha(source / name) == expected_hash, "Saved native evidence changed: " + name)
        for name, expected_hash in record["proof_sha256"].items():
            require(sha(destination / name) == expected_hash and read(destination / name).get("status") == "passed",
                    "Saved proof changed or failed: " + name)
        actual_seed_proof = {name: audit_native_seed(source / name, seed) for name in ("baseline", "intermodal")}
        require(read(destination / "native_seed_audit.json")["trials"] == actual_seed_proof,
                "Native launch property evidence changed after the round audit")
        if plan["seed_mode"] == "native-only":
            invariants = validate_native_only_invariants(read(destination / "paired_audit.json"),
                read(destination / "patience_audit.json"), plan["reference"]["native_only_invariants"])
            require(record.get("native_only_invariants") == invariants, "Round manifest input invariants differ")
        results = {}
        for name in ("baseline", "intermodal"):
            expected = expected_configuration(plan["reference"]["configurations"][name], seed, plan["seed_mode"])
            results[name] = validate_completed_trial(read(source / name / "metrics.json"), expected,
                plan["reference"]["source_hashes"], "door_to_door" if name == "baseline" else "intermodal")
        comparisons[seed] = build_comparison(results["baseline"], results["intermodal"])
        pairs.append({key: record[key] for key in ("seed", "baseline_run", "connecting_run", "audit_path", "reused")})
    summary = {"schema_version": 1, "kind": "weekday_five_seed_comparison", "status": "completed_verified",
        "created_at_utc": utc(), "seed_scope": plan["seed_scope"], "seed_mode": plan["seed_mode"], "pairs": pairs,
        "plan_sha256": sha(work / "plan.json"), "source_hashes": plan["reference"]["source_hashes"],
        "frozen_configurations": plan["reference"]["configurations"],
        "native_only_invariants": plan["reference"]["native_only_invariants"] if plan["seed_mode"] == "native-only" else None,
        "calibration": "The selected effective patience law is frozen and remains a qualified fit; these seeds assess policy variability, not a new calibration.",
        **summarize_comparisons(comparisons)}
    write(work / "summary.json", summary)
    aggregate_rows, per_seed_rows = [], []
    for metric in summary["metrics"]:
        aggregate_rows.append({"metric": metric["metric"], "label": metric["label"], "unit": metric["unit"],
            "baseline_mean": metric["baseline"]["mean"], "baseline_sample_sd": metric["baseline"]["sample_sd"],
            "intermodal_mean": metric["intermodal"]["mean"], "intermodal_sample_sd": metric["intermodal"]["sample_sd"],
            "paired_difference_mean": metric["paired_difference"]["mean"],
            "paired_difference_sample_sd": metric["paired_difference"]["sample_sd"], "difference_unit": metric["difference_unit"]})
        per_seed_rows.extend({"metric": metric["metric"], "unit": metric["unit"],
                              "difference_unit": metric["difference_unit"], **row} for row in metric["per_seed"])
    for filename, rows in (("summary.csv", aggregate_rows), ("per_seed.csv", per_seed_rows)):
        with (work / filename).open("w", newline="", encoding="utf-8") as stream:
            writer = csv.DictWriter(stream, fieldnames=list(rows[0])); writer.writeheader(); writer.writerows(rows)
    return summary


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--work", type=Path, default=DEFAULT_WORK)
    parser.add_argument("--reference-pair", type=Path, default=DEFAULT_REFERENCE)
    parser.add_argument("--seed-mode", choices=("joint", "native-only"), required=True)
    parser.add_argument("--stage", choices=("plan", "run", "aggregate"), default="plan")
    parser.add_argument("--resume", action="store_true")
    args = parser.parse_args(argv)
    args.work.mkdir(parents=True, exist_ok=True)
    with exclusive_work(args.work):
        plan = register_plan(args.work, args.reference_pair.resolve(), args.seed_mode)
        if args.stage == "plan":
            print(json.dumps({"registered": str(args.work / "plan.json"), "seed_scope": plan["seed_scope"],
                              "estimated_new_native_hours": plan["estimated_new_native_wall_seconds"] / 3600}, indent=2))
            return
        try:
            if args.stage == "run":
                from .experiment import prepare_context
                inputs = HERE / "baseline_data/weekday"
                context = prepare_context(annual_model_path=inputs / "all_attempts.json", service_date="2025-02-17",
                    start_time="00:00:00", duration_seconds=432000, bus_supply="observed", gps_gap_policy="unavailable",
                    bus_gps_path=inputs / "observed_service.json.gz")
                check_source_context(context, plan["reference"]["source_hashes"])
                # Verify the reused round before spending resources on new ones.
                for seed in (42, 40, 41, 43, 44):
                    write(args.work / "progress.json", {"stage": "running", "seed": seed, "updated_at_utc": utc()})
                    execute_round(args.work, seed, plan, context, resume=args.resume)
            summary = aggregate(args.work, plan)
            write(args.work / "progress.json", {"stage": "completed_verified", "seeds": list(SEEDS), "updated_at_utc": utc()})
            print(json.dumps({"status": summary["status"], "rounds": summary["rounds"], "ddof": summary["ddof"],
                              "summary": str(args.work / "summary.json")}, indent=2), flush=True)
        except Exception as error:
            write(args.work / "failure.json", {"status": "stopped", "error": str(error), "updated_at_utc": utc(),
                "plan_sha256": sha(args.work / "plan.json"), "policy": "No seed was omitted and no runtime was changed."})
            raise


if __name__ == "__main__":
    main()
