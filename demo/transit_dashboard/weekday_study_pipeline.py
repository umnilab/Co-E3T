"""Run a frozen selected law on retrospective demand or a recorded weekday pair."""
import argparse
import copy
import json
from pathlib import Path
from .experiment import prepare_context, run_trial
from .weekday_experiment import evaluate
from .compare import validate_native_result
from .collect_weekday_study import collect

HERE=Path(__file__).resolve().parent

def read(path):return json.loads(Path(path).read_text(encoding="utf-8"))
def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--training",type=Path,required=True)
    p.add_argument("--work",type=Path,required=True)
    p.add_argument("--stage",choices=["validation","comparison"],required=True)
    p.add_argument("--validation-dir",type=Path,
        help="Separate retrospective check directory; preserves earlier candidates")
    p.add_argument("--resume",action="store_true")
    a=p.parse_args()
    validation_dir=a.validation_dir or a.work/"validation_final"
    fitted=read(a.training/"metrics.json")
    validate_native_result(fitted,"door_to_door")
    config=fitted["configuration"]
    if config["duration_seconds"]!=432000 or config["service_date"]!="2025-02-17":
        raise ValueError("Select a completed five-weekday training trial")
    policy=copy.deepcopy(config["patience_policy"])
    if policy["family"]=="disabled":raise ValueError("Select an active effective patience law")
    inputs=HERE/"baseline_data/weekday"
    model=inputs/("all_attempts.holdout.json" if a.stage=="validation" else "all_attempts.json")
    context=prepare_context(annual_model_path=model,service_date="2025-02-17",duration_seconds=432000,
        bus_supply="observed",gps_gap_policy="unavailable",bus_gps_path=inputs/"observed_service.json.gz")
    seed=43 if a.stage=="validation" else 42
    policy["seed"]=seed
    def run(folder,strategy,record=False):
        settings=dict(output_dir=folder,taxi_count=config["taxi_count"],max_wait_seconds=86400,
            simulation_seed=seed,demand_seed=seed,dispatch_interval_seconds=config["dispatch_interval_seconds"],
            service_strategy=strategy,patience_policy=policy,replay_interval_seconds=60 if record else None)
        if a.resume and (folder/"metrics.json").is_file():
            result=read(folder/"metrics.json")
            validate_native_result(result,strategy["mode"])
            from demo.transit_dashboard.helpers.transit_journeys import validate_strategy
            expected={**settings,"service_strategy":validate_strategy(strategy)}
            for key in ("taxi_count","max_wait_seconds","simulation_seed","demand_seed","dispatch_interval_seconds",
                        "service_strategy","patience_policy","replay_interval_seconds"):
                if result["configuration"].get(key)!=expected[key]:raise ValueError("Resume configuration differs: "+key)
            if result["source_hashes"]!=context["source_hashes"]:raise ValueError("Resume source fingerprints differ")
            if record and not (folder/"replay_frames.jsonl.gz").is_file():raise ValueError("Completed run lacks native video frames")
            print("Reusing verified completed run: "+str(folder),flush=True)
            return result
        return run_trial(context,**settings)
    if a.stage=="validation":
        folder=validation_dir
        result=run(folder,{"mode":"door_to_door"})
        score=evaluate(result,read(inputs/"data_audit.json"),"holdout")
        (folder/"calibration_score.json").write_text(json.dumps(score,indent=2))
        print(json.dumps(score,indent=2),flush=True)
    else:
        pair=a.work/"comparison_final"
        # Exercise transfers and reactive supply first. Each trial owns a fresh
        # simulator and shared seeds/inputs; execution order is not a model input.
        intermodal=run(pair/"intermodal",{"mode":"intermodal","feeder_distance_ratio_limit":.75,
            "detour_ratio_limit":1.5,"feeder_fleet_policy":"reactive_bus_stop","feeder_reuse_radius_miles":5,
            "connection_selection":"distance_only","max_bus_wait_seconds":None},True)
        from .audit_paired_experiment import audit_trial
        proof=audit_trial(pair/"intermodal",intermodal,require_savings=True,detour_limit=1.5)
        (pair/"intermodal/trial_audit.json").write_text(json.dumps(proof,indent=2),encoding="utf-8")
        print("Connecting trial passed native journey, fleet and patience audits",flush=True)
        run(pair/"baseline",{"mode":"door_to_door"},True)
        profile=collect(pair,a.training,validation_dir)
        print(json.dumps({"fit_status":profile["fit_status"],"evaluation":profile["evaluation"]},indent=2),flush=True)

if __name__=="__main__":main()
