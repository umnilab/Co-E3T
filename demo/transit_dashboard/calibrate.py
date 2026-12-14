"""Collect native trials, fit fleet/wait settings, and validate independent seeds.

Nothing is promoted until the selected settings pass both waiting-distribution
and request-service criteria for calibration and every held-out simulator seed.
"""
from __future__ import annotations

import argparse
from collections import Counter
import csv
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import sys
import time

from .calibration_profile import (evaluate_trial, file_hash, make_profile, number,
                                  tolerances_from_targets, validate_targets, validate_period)

HERE = Path(__file__).resolve().parent
DATA = HERE / "baseline_data"


def write_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(value, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    # A Windows reader or antivirus scan can briefly deny replacement. Keep the
    # previous complete file, and retain the .tmp evidence if retries exhaust.
    for attempt in range(8):
        try:
            temporary.replace(path)
            return
        except PermissionError:
            if attempt == 7:
                raise
            time.sleep(min(.025 * (attempt + 1), .2))


def waiting_distribution_rows(results, targets, *, native_available=True):
    """Exact empirical CDFs at every observed/native support point, no binning."""
    reference = targets["waiting_reference"]
    observed = Counter()
    for value, count in zip(reference["values_seconds"], reference["counts"]):
        observed[number(value, "observed wait")] += number(count, "observed count", 1, integer=True)
    simulated = Counter()
    if native_available:
        for sample in (results.get("microtransit") or {}).get("waiting_time_samples", []):
            if sample.get("status") == "completed" and sample.get("completion_tick") is not None:
                simulated[number(sample.get("waiting_seconds"), "completed request wait")] += 1
    observed_total, simulated_total = sum(observed.values()), sum(simulated.values())
    observed_cumulative = simulated_cumulative = 0
    rows = []
    for value in sorted(observed.keys() | simulated.keys()):
        observed_cumulative += observed[value]
        simulated_cumulative += simulated[value]
        rows.append({"waiting_seconds": value, "waiting_minutes": value / 60,
            "observed_request_count": observed[value], "simulated_completed_request_count": simulated[value] if native_available else None,
            "observed_cumulative_requests": observed_cumulative,
            "simulated_cumulative_completed_requests": simulated_cumulative if native_available else None,
            "observed_total_requests": observed_total, "simulated_total_completed_requests": simulated_total if native_available else None,
            "observed_nonnegative_pickup_lateness_cdf": observed_cumulative / observed_total,
            "simulated_completed_request_wait_cdf": simulated_cumulative / simulated_total if simulated_total else None})
    return rows


def plot_waiting_distribution(rows, path, *, title):
    # This optional dependency is imported only for a completed trial's figure.
    os.environ.setdefault("MPLCONFIGDIR", str(Path(path).resolve().parent / ".matplotlib"))
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    figure, axes = plt.subplots(1, 2, figsize=(12, 4.8), sharey=True)
    full_maximum = max(1, rows[-1]["waiting_minutes"])
    x = [0] + [row["waiting_minutes"] for row in rows] + [max(120, full_maximum)]
    observed = [0] + [row["observed_nonnegative_pickup_lateness_cdf"] for row in rows] + [1]
    have_native = bool(rows and rows[0]["simulated_total_completed_requests"])
    simulated = [0] + [row["simulated_completed_request_wait_cdf"] for row in rows] + [1]
    for axis in axes:
        axis.step(x, observed, where="post", color="#176d82", linewidth=1.8,
                  label="Observed nonnegative pickup lateness (proxy)")
        if have_native:
            axis.step(x, simulated, where="post", color="#d62828", linewidth=1.5,
                      label="Native wait: completed requests")
        axis.set_ylim(0, 1.02)
        axis.set_xlabel("Minutes")
        axis.grid(alpha=.2)
    axes[0].set_xlim(0, 120)
    axes[0].set_title("First 120 minutes")
    axes[1].set_xlim(0, full_maximum)
    axes[1].set_title("Full observed and native range")
    axes[0].set_ylabel("Cumulative request share")
    figure.suptitle(f"Waiting distribution comparison\n{title}", fontsize=12)
    handles, labels = axes[0].get_legend_handles_labels()
    figure.legend(handles, labels, loc="lower center", bbox_to_anchor=(.5, .055), ncol=2, frameon=False, fontsize=9)
    note = "Both distributions are request-weighted. Zero/early observed pickup mass is retained; pickup lateness is a waiting-time proxy."
    if not have_native:
        note = "No valid native completed-request distribution is available. Only the observed pickup-lateness proxy is shown."
    figure.text(.5, .015, note, ha="center", fontsize=8)
    figure.tight_layout(rect=(0, .13, 1, .88))
    try:
        figure.savefig(path, dpi=160)
    finally:
        plt.close(figure)


def write_waiting_distribution(folder, results, targets, evaluation):
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    rows = waiting_distribution_rows(results, targets, native_available=evaluation.get("available") is True)
    csv_path = folder / "waiting_distribution.csv"
    with csv_path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    artifacts = {"csv": csv_path.name, "observed_metric": "nonnegative_pickup_lateness_seconds",
                 "native_metric": "generation_to_pickup_wait_seconds_for_completed_requests",
                 "weighting": "request", "cdf_support": "Exact union of observed and native waiting values; no bins or smoothing",
                 "png": None}
    try:
        plot_waiting_distribution(rows, folder / "waiting_distribution.png", title=folder.name)
    except ImportError as error:
        artifacts["plot_note"] = f"Optional PNG unavailable because matplotlib could not be imported: {error}"
    else:
        artifacts["png"] = "waiting_distribution.png"
    if not evaluation.get("available"):
        artifacts["native_note"] = "Native comparison unavailable; simulated CDF cells are blank, not zero."
    return artifacts


def integer_list(value):
    try:
        values = [int(part.strip()) for part in value.split(",")]
        if not values or len(set(values)) != len(values):
            raise ValueError()
        return values
    except ValueError as error:
        raise argparse.ArgumentTypeError("Use a comma-separated list of distinct integers") from error


def parser():
    result = argparse.ArgumentParser(description=__doc__)
    result.add_argument("--config", type=Path, default=HERE / "config.json")
    result.add_argument("--data-root", type=Path, default=DATA)
    result.add_argument("--annual-model", type=Path, default=DATA / "paratransit_process/calibration_demand_model.json")
    result.add_argument("--targets", type=Path, default=DATA / "calibration/targets.json")
    result.add_argument("--output", type=Path, required=True)
    result.add_argument("--service-date", default="2023-06-05")
    result.add_argument("--start-time", default="00:00:00")
    period = result.add_mutually_exclusive_group()
    period.add_argument("--days", type=float, default=1)
    period.add_argument("--duration-hours", type=float)
    result.add_argument("--fleet-sizes", type=integer_list, default=[10, 20, 30])
    result.add_argument("--wait-limits", type=integer_list, default=[3600, 5400], help="Maximum request waiting seconds")
    result.add_argument("--calibration-seeds", type=integer_list, default=[42])
    result.add_argument("--validation-seeds", type=integer_list, default=[43, 44])
    result.add_argument("--demand-seed", type=int, default=42)
    result.add_argument("--dispatch-interval-seconds", type=float, default=30)
    result.add_argument("--reservation-lookahead-seconds", type=float, default=0,
                        help="Known-reservation horizon for empty-vehicle repositioning, 0–3600 seconds (default 0)")
    result.add_argument("--demand-multiplier", type=float, default=1)
    result.add_argument("--waiting-tolerance-seconds", type=float, help="Wasserstein-1 tolerance; defaults to target recommendation")
    result.add_argument("--service-tolerance", type=float, help="Absolute request service-rate gap; defaults to target recommendation")
    result.add_argument("--collect-only", action="store_true", help="Collect the first fleet/wait/calibration seed; do not fit or promote")
    result.add_argument("--reuse-training", type=Path, action="append", default=[], metavar="METRICS_JSON",
                        help="Reuse one completed matching calibration trial; repeat for distinct training configurations")
    result.add_argument("--preview", action="store_true", help="Collect-only demand preview; never eligible for calibration")
    result.add_argument("--promote", action="store_true", help="Write a validated profile only if all required trials pass")
    result.add_argument("--profile-output", type=Path, default=DATA / "calibrated_scenario.json")
    return result


def check_arguments(args):
    duration = args.duration_hours * 3600 if args.duration_hours is not None else args.days * 86400
    number(duration, "duration_seconds", 1, 604800)
    args.start_time = validate_period({"duration_seconds": duration, "service_date": args.service_date,
                                      "start_time": args.start_time})["start_time"]
    for value in args.fleet_sizes:
        number(value, "fleet size", 1, 1000, True)
    for value in args.wait_limits:
        number(value, "wait limit", 1, 86400, True)
    for value in args.calibration_seeds + args.validation_seeds:
        number(value, "simulation seed", 0, 2147483647, True)
    number(args.demand_seed, "demand seed", 0, 4294967295, True)
    number(args.dispatch_interval_seconds, "dispatch interval", .1, 3600)
    number(args.reservation_lookahead_seconds, "reservation lookahead", 0, 3600)
    number(args.demand_multiplier, "demand multiplier", .000001, 3)
    if set(args.calibration_seeds) & set(args.validation_seeds):
        raise ValueError("Calibration and validation seeds must be disjoint")
    if len(args.validation_seeds) < 2 and not args.collect_only:
        raise ValueError("At least two independent validation seeds are required")
    if args.preview and not args.collect_only:
        raise ValueError("Preview can collect demand only; use --collect-only or a live simulation")
    if args.collect_only and args.promote:
        raise ValueError("Collect-only cannot promote a calibration profile")
    if args.reuse_training and (args.preview or args.collect_only):
        raise ValueError("Training reuse requires live calibration, without --preview or --collect-only")
    return duration


def load_reused_training(paths, *, context, expected_configuration, allowed_keys, targets, tolerances):
    """Preflight every imported record before any fresh or held-out trial starts."""
    def unique_object(pairs):
        value = {}
        for key, item in pairs:
            if key in value:
                raise ValueError(f"Duplicate JSON field: {key}")
            value[key] = item
        return value

    imported = {}
    for filename in paths:
        path = Path(filename).resolve()
        raw = path.read_bytes()
        try:
            results = json.loads(raw, object_pairs_hook=unique_object)
        except (ValueError, UnicodeError) as error:
            raise ValueError(f"Invalid reused training JSON: {path}") from error
        if not isinstance(results, dict) or not isinstance(results.get("configuration"), dict):
            raise ValueError(f"Reuse requires one metrics object with configuration: {path}")
        configuration = results["configuration"]
        try:
            key = tuple(number(configuration.get(name), name, 0, integer=True)
                        for name in ("taxi_count", "max_wait_seconds", "simulation_seed"))
        except ValueError as error:
            raise ValueError(f"Invalid reused training configuration: {path}: {error}") from error
        if key not in allowed_keys:
            raise ValueError(f"Unused reused training record: fleet/wait/seed {key} is outside the declared calibration grid: {path}")
        if key in imported:
            raise ValueError(f"Duplicate reused training record for fleet/wait/seed {key}: {path}")
        expected = expected_configuration(*key)
        from .experiment import bus_supply_settings
        from demo.transit_dashboard.helpers.transit_journeys import validate_strategy
        supply = bus_supply_settings(context.get("bundle", {}).get("metadata", {}))
        expected.update(supply, service_strategy=validate_strategy({"mode": "door_to_door"}))
        configuration = dict(configuration)
        # Historical records predate these two explicit settings. They describe
        # door-to-door physical GTFS service; never infer observed replay.
        configuration.setdefault("service_strategy", validate_strategy({"mode": "door_to_door"}))
        if supply["bus_supply_mode"] == "gtfs_native":
            for name, value in supply.items():
                configuration.setdefault(name, value)
        # All other fields remain exact. The source/runtime hash comparison
        # below also prevents historical evidence crossing runtime changes.
        if configuration != expected or any(isinstance(configuration.get(name), bool)
                                           for name, value in expected.items() if isinstance(value, (int, float))):
            raise ValueError(f"Reused training configuration or period differs from the requested experiment: {path}")
        if results.get("phase") not in (None, "collect", "calibration"):
            raise ValueError(f"Held-out or unknown-phase evidence cannot be reused as training: {path}")
        if results.get("source_hashes") != context["source_hashes"]:
            raise ValueError(f"Reused training source hashes differ from the prepared context: {path}")
        if type(results.get("native_version")) is not int or results["native_version"] != 1 or type(context["native_version"]) is not int or context["native_version"] != 1:
            raise ValueError(f"Reused training requires native runtime version 1: {path}")
        if results.get("mode") != "live" or results.get("at_horizon") is not True:
            raise ValueError(f"Reused training must be a completed live trial at its horizon: {path}")
        if number(results.get("simulation_seed"), "simulation_seed", 0, 2147483647, True) != expected["simulation_seed"]:
            raise ValueError(f"Reused training simulator seed conflicts with its configuration: {path}")
        if number(results.get("elapsed_seconds"), "elapsed_seconds") < expected["duration_seconds"]:
            raise ValueError(f"Reused training did not reach the requested duration: {path}")
        metrics = results.get("microtransit")
        if not isinstance(metrics, dict) or type(metrics.get("native_metrics_version")) is not int:
            raise ValueError(f"Reused training lacks native lifecycle metrics: {path}")
        try:
            evaluation = evaluate_trial(results, targets, tolerances)
        except (AttributeError, TypeError, ValueError) as error:
            raise ValueError(f"Malformed reused training native evidence: {path}: {error}") from error
        if not evaluation.get("available"):
            raise ValueError(f"Reused training lacks usable native evidence: {path}: {'; '.join(evaluation.get('reasons', []))}")
        artifacts = {name: str(path.parent / name) for name in (
            "configuration.json", "native_run.json", "progress.json", "requests.csv", "history.csv", "experiment.json")
            if (path.parent / name).is_file()}
        provenance = {"imported_from": str(path), "imported_sha256": hashlib.sha256(raw).hexdigest(),
                      "original_output_dir": results.get("output_dir"), "source_artifacts": artifacts,
                      "reused_as_phase": "calibration", "fresh_simulation": False,
                      "taxi_count": key[0], "max_wait_seconds": key[1], "simulation_seed": key[2]}
        imported[key] = {"results": results, "raw": raw, "provenance": provenance}
    return imported


def run_calibration(args, *, prepare_context=None, run_trial=None):
    """Injectable orchestration: tests never launch or stop native containers."""
    duration = check_arguments(args)
    targets = validate_targets(json.loads(args.targets.read_text(encoding="utf-8")))
    tolerances = tolerances_from_targets(targets, args.waiting_tolerance_seconds, args.service_tolerance)
    if prepare_context is None or run_trial is None:
        from . import experiment
        prepare_context = prepare_context or experiment.prepare_context
        run_trial = run_trial or experiment.run_trial
    args.output.mkdir(parents=True, exist_ok=True)
    summary_file = args.output / "calibration_summary.json"
    if summary_file.exists():
        raise ValueError("This output folder already contains a calibration summary; choose a new folder")
    context = prepare_context(args.config, args.data_root, args.annual_model, args.service_date,
                              args.start_time, duration, preview=args.preview)
    hashes = dict(context["source_hashes"])
    for key in ("network", "demand_model"):
        if hashes.get(key) != targets[key]["sha256"]:
            raise ValueError(f"Trial {key} does not match the calibration target cohort")
    hashes["targets"] = file_hash(args.targets)
    placement = context.get("fleet_placement_policy", "annual_origin_weighted")
    dispatch_policy = context.get("dispatch_policy", "oldest_request_nearest_available")

    def expected_configuration(fleet, wait, seed, *, full=False):
        expected = {"taxi_count": fleet, "max_wait_seconds": wait, "simulation_seed": seed,
            "demand_seed": args.demand_seed, "dispatch_interval_seconds": args.dispatch_interval_seconds,
            "demand_multiplier": args.demand_multiplier, "duration_seconds": duration,
            "service_date": args.service_date, "start_time": args.start_time, "fleet_placement_policy": placement,
            "dispatch_policy": dispatch_policy, "reservation_lookahead_seconds": args.reservation_lookahead_seconds}
        if full:
            expected.update(step_size=context["template_service"].step_size, microtransit_capacity=6)
        return expected

    reused = load_reused_training(args.reuse_training, context=context,
        expected_configuration=lambda *key: expected_configuration(*key, full=True),
        allowed_keys={(fleet, wait, seed) for fleet in args.fleet_sizes for wait in args.wait_limits
                      for seed in args.calibration_seeds}, targets=targets, tolerances=tolerances)
    report = {"schema_version": 1, "status": "running", "created_at": datetime.now(timezone.utc).isoformat(),
              "source_hashes": hashes, "native_version": context["native_version"], "tolerances": tolerances,
              "calibration_seeds": args.calibration_seeds, "validation_seeds": args.validation_seeds,
              "trials": [], "selected_parameters": None,
              "reused_training": [item["provenance"] for item in reused.values()],
              "criteria": "Exact empirical Wasserstein-1 waiting distance and absolute request service-rate gap. Exact CDF maximum gap is diagnostic only."}
    write_json(summary_file, report)
    candidates = []

    def trial(phase, fleet, wait, seed):
        folder = args.output / f"{phase}-fleet{fleet}-wait{wait}-seed{seed}"
        if folder.exists():
            raise ValueError(f"Trial folder already exists: {folder}")
        print(f"{phase}: fleet={fleet}, max wait={wait}s, simulation seed={seed}", flush=True)
        record = {"phase": phase, "taxi_count": fleet, "max_wait_seconds": wait,
                  "simulation_seed": seed, "output_dir": str(folder)}
        try:
            reused_trial = reused.get((fleet, wait, seed)) if phase == "calibration" else None
            if reused_trial:
                results = reused_trial["results"]
                folder.mkdir(parents=True)
                (folder / "metrics.json").write_bytes(reused_trial["raw"])
                write_json(folder / "reuse.json", reused_trial["provenance"])
                record.update(reused_trial["provenance"])
                print(f"  Reusing completed training from {record['imported_from']}; no new simulation", flush=True)
            else:
                results = run_trial(context, output_dir=folder, taxi_count=fleet, max_wait_seconds=wait,
                    simulation_seed=seed, demand_seed=args.demand_seed,
                    dispatch_interval_seconds=args.dispatch_interval_seconds, demand_multiplier=args.demand_multiplier,
                    reservation_lookahead_seconds=args.reservation_lookahead_seconds)
            if results.get("source_hashes") != context["source_hashes"] or results.get("native_version") != context["native_version"]:
                raise ValueError("Native trial source hashes or version differ from the prepared context")
            expected = expected_configuration(fleet, wait, seed)
            if any(results.get("configuration", {}).get(key) != value for key, value in expected.items()):
                raise ValueError("Native trial configuration differs from the requested experiment")
            evaluation = evaluate_trial(results, targets, tolerances)
            evaluation["waiting_distribution_artifacts"] = write_waiting_distribution(folder, results, targets, evaluation)
            record.update(evaluation=evaluation, results=results)
            write_json(folder / "evaluation.json", evaluation)
            print(f"  W1={evaluation.get('wasserstein_seconds')}, CDF gap={evaluation.get('cdf_max_gap')}, "
                  f"service gap={evaluation.get('service_rate_absolute_gap')}, passed={evaluation['passed']}", flush=True)
        except Exception as error:
            record.update(error=str(error), evaluation={"passed": False, "available": False, "objective": None,
                                                       "reasons": [str(error)]})
            print(f"  Trial failed: {error}", flush=True)
        report["trials"].append(record)
        write_json(summary_file, report)
        return record

    if args.collect_only:
        result = trial("collect", args.fleet_sizes[0], args.wait_limits[0], args.calibration_seeds[0])
        report.update(status="collected" if "results" in result else "unvalidated",
                      message="Collection only; no calibration or validation claim.")
        write_json(summary_file, report)
        return report

    for fleet in args.fleet_sizes:
        for wait in args.wait_limits:
            records = [trial("calibration", fleet, wait, seed) for seed in args.calibration_seeds]
            objectives = [record["evaluation"].get("objective") for record in records]
            if all(value is not None for value in objectives):
                candidates.append((sum(objectives) / len(objectives), fleet, wait, records))
    if not candidates:
        report.update(status="unvalidated", message="No completed live calibration trial provided usable native observations.")
        write_json(summary_file, report)
        return report
    feasible = [candidate for candidate in candidates if all(row["evaluation"]["passed"] for row in candidate[3])]
    _, fleet, wait, training = min(feasible or candidates, key=lambda item: (item[0], item[1], item[2]))
    parameters = {"taxi_count": fleet, "max_wait_seconds": wait, "demand_seed": args.demand_seed,
                  "dispatch_interval_seconds": args.dispatch_interval_seconds, "demand_multiplier": args.demand_multiplier,
                  "fleet_placement_policy": placement, "dispatch_policy": dispatch_policy,
                  "reservation_lookahead_seconds": args.reservation_lookahead_seconds}
    report["selected_parameters"] = parameters
    if not feasible:
        report.update(status="unvalidated", checks=[check for row in training for check in row["evaluation"].get("checks", [])],
                      message="No tested settings passed every calibration check. Best diagnostic settings are reported; held-out validation and promotion were not attempted.")
        write_json(summary_file, report)
        return report
    validation = [trial("validation", fleet, wait, seed) for seed in args.validation_seeds]
    passed = all(record["evaluation"]["passed"] for record in training + validation)
    report.update(status="calibrated" if passed else "unvalidated", checks=[
        {**check, "label": f"{record['phase'].title()} seed {record['simulation_seed']}: {check['label']}"}
        for record in training + validation for check in record["evaluation"].get("checks", [])],
        message="Selected settings passed calibration and independent simulator-seed validation." if passed else
                "Selected settings failed one or more required checks. No calibrated profile was promoted.")
    if passed:
        profile = make_profile(targets=targets, source_hashes=hashes, native_version=context["native_version"],
            parameters=parameters, tolerances=tolerances, calibration_trials=[row["results"] for row in training],
            validation_trials=[row["results"] for row in validation])
        write_json(args.output / "validated_profile.json", profile)
        if args.promote:
            write_json(args.profile_output, profile)
            report["promoted_profile"] = str(args.profile_output)
    write_json(summary_file, report)
    return report


def main(argv=None):
    arguments = parser().parse_args(argv)
    try:
        result = run_calibration(arguments)
    except (ValueError, OSError, RuntimeError, KeyError) as error:
        print(f"Calibration did not complete: {error}", file=sys.stderr)
        return 2
    print(json.dumps({"status": result["status"], "output": str(arguments.output),
                      "selected_parameters": result["selected_parameters"], "message": result["message"]}, indent=2))
    return 0 if result["status"] in {"calibrated", "collected"} else 2


if __name__ == "__main__":
    raise SystemExit(main())
