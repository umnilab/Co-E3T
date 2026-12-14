"""Reproducible weekday calibration and paired native simulation entry point.

The effective patience law is fitted to administrative noncompletion and
nonnegative pickup lateness. It is not an identified behavioral hazard.
"""
from __future__ import annotations
import argparse
import json
from pathlib import Path
from scipy.stats import wasserstein_distance, ks_2samp
from .experiment import prepare_context, run_trial

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_WORK = ROOT / "output/transit_weekday_calibration_20261206"

def evaluate(result, audit, split="train"):
    target = audit["mapped_six_seat"] if split == "annual" else audit["retrospective_split"][split]
    reference = target["completed_lateness_passenger_weighted"]
    journeys = result["journeys"]
    samples = result["microtransit"]["waiting_time_samples"]
    completed = [s for s in samples if s["status"] == "completed"]
    values = [s["waiting_seconds"] for s in completed]
    weights = [s["passengers"] for s in completed]
    observed_rate = target["passenger_service_rate"]
    rate = journeys["service_rate_percent"] / 100
    w1 = float(wasserstein_distance(reference["values_seconds"], values,
        reference["counts"], weights)) if values else None
    return {"target_split": split, "service_rate": rate, "target_service_rate": observed_rate,
        "service_absolute_gap": abs(rate-observed_rate), "waiting_wasserstein_seconds": w1,
        "observed_mean_lateness_seconds": reference["mean_seconds"],
        "native_mean_completed_wait_seconds": sum(v*w for v,w in zip(values, weights))/sum(weights) if weights else None,
        "objective": (abs(rate-observed_rate)/.03)**2 + (w1/300)**2 if w1 is not None else None,
        "acceptance": {"service_absolute_gap": .03, "waiting_wasserstein_seconds": 300},
        "passed": abs(rate-observed_rate) <= .03 and w1 is not None and w1 <= 300,
        "qualification": "Passenger weighted; observed nonnegative scheduled-pickup lateness is a proxy for native generation-to-pickup wait. Aggregate loss includes administrative cancellations and no-shows."}

def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--output", type=Path, required=True)
    p.add_argument("--work", type=Path, default=DEFAULT_WORK)
    p.add_argument("--model", type=Path)
    p.add_argument("--bus-gps", type=Path)
    p.add_argument("--days", type=int, default=5, choices=range(1,6))
    p.add_argument("--fleet", type=int, default=20)
    p.add_argument("--seed", type=int, default=42)
    p.add_argument("--demand-seed", type=int, default=42)
    p.add_argument("--family", choices=["disabled","fixed","weibull","lognormal"], default="disabled")
    p.add_argument("--scale", type=float, default=1800)
    p.add_argument("--shape", type=float, default=1)
    p.add_argument("--strategy", choices=["door_to_door","intermodal"], default="door_to_door")
    p.add_argument("--record", action="store_true")
    p.add_argument("--cadence", type=float, default=60)
    p.add_argument("--split", choices=["train","holdout","annual"], default="train")
    a=p.parse_args(argv)
    patience={"family":a.family,"seed":a.seed}
    if a.family == "fixed": patience["seconds"]=a.scale
    elif a.family == "weibull": patience.update(scale_seconds=a.scale,shape=a.shape)
    elif a.family == "lognormal": patience.update(median_seconds=a.scale,sigma=a.shape)
    model=a.model or a.work/"data_audit.demand_model.json"
    gps=a.bus_gps or a.work/"weekday_bus_supply.json.gz"
    context=prepare_context(annual_model_path=model,service_date="2025-02-17",start_time="00:00:00",
        duration_seconds=a.days*86400,bus_supply="observed",gps_gap_policy="unavailable",bus_gps_path=gps)
    strategy={"mode":a.strategy}
    if a.strategy == "intermodal":
        strategy.update(feeder_distance_ratio_limit=.75,detour_ratio_limit=1.5,
            feeder_fleet_policy="reactive_bus_stop",feeder_reuse_radius_miles=5,
            connection_selection="distance_only",max_bus_wait_seconds=None)
    result=run_trial(context,output_dir=a.output,taxi_count=a.fleet,max_wait_seconds=86400,
        simulation_seed=a.seed,demand_seed=a.demand_seed,dispatch_interval_seconds=a.cadence,
        service_strategy=strategy,patience_policy=patience,replay_interval_seconds=60 if a.record else None)
    if a.strategy == "door_to_door":
        score=evaluate(result,json.loads((a.work/"data_audit.json").read_text()),a.split)
        (a.output/"calibration_score.json").write_text(json.dumps(score,indent=2))
        print(json.dumps(score,indent=2),flush=True)

if __name__ == "__main__": main()
