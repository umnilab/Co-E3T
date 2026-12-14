"""Collect a finished weekday native pair and publish its traceable reference."""
from __future__ import annotations
import argparse
import csv
import hashlib
import json
import os
import shutil
import subprocess
import sys
from collections import Counter
from pathlib import Path
from .compare import build_comparison
from .audit_paired_experiment import audit_pair
from .audit_weekday_patience import audit_pair as audit_patience
from .audit_reactive_fleet import audit_pair as audit_reactive
from .analyze_vehicle_mileage import analyze_comparison
from .weekday_experiment import evaluate

HERE=Path(__file__).resolve().parent

def read(path):return json.loads(Path(path).read_text(encoding="utf-8"))
def write(path,value):
    Path(path).parent.mkdir(parents=True,exist_ok=True)
    Path(path).write_text(json.dumps(value,indent=2,allow_nan=False),encoding="utf-8")

def completed_wait_reference(result):
    counts=Counter()
    for row in result["microtransit"]["waiting_time_samples"]:
        if row["status"]=="completed":
            counts[float(row["waiting_seconds"])]+=row["passengers"]
    values=sorted(counts)
    total=sum(counts.values())
    return {"values_seconds":values,"counts":[counts[v] for v in values],
        "passengers":total,"mean_seconds":sum(v*counts[v] for v in values)/total if total else None,
        "scope":"Completed baseline passengers; native request-generation to pickup waiting"}

def journey_breakdown(results):
    report={"schema_version":1,"scope":"Original passengers; final destination completion required","scenarios":{}}
    for name,result in results.items():
        counts,parties,abandoned=Counter(),Counter(),Counter()
        for j in result["journeys"]["journeys"]:
            if j["stage"]=="completed":
                category=("connecting" if any(leg["kind"]=="bus" for leg in j["legs"])
                          else "recovery" if j["fallback_after_access"] else "direct")
                counts[category]+=j["passengers"];parties[category]+=1
            elif j["stage"]=="abandoned":
                last=j["legs"][-1]
                stage="transfer" if last.get("completion_tick") is not None else last["kind"]
                abandoned[stage]+=j["passengers"]
        report["scenarios"][name]={"served_passengers_by_path":dict(counts),"completed_requests_by_path":dict(parties),
            "abandoned_passengers_by_stage":dict(abandoned),"generated_passengers":result["journeys"]["generated_passengers"],
            "served_passengers":result["journeys"]["served_passengers"]}
    return report

def comparison_plot(pair,comparison):
    os.environ.setdefault("MPLCONFIGDIR",str(Path(pair)/".matplotlib"))
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    fig,axes=plt.subplots(2,4,figsize=(16,8))
    for ax,row in zip(axes.flat,comparison["metrics"]):
        values=[row["baseline"],row["intermodal"]]
        bars=ax.bar([0,1],values,color=["#2878B5","#E97B32"],width=.6)
        ax.set_xticks([0,1],["Door to door","Connecting"])
        ax.set_title(row["label"],fontsize=11,wrap=True)
        ax.set_ylabel(row["unit"])
        ax.bar_label(bars,labels=[f"{v:,.1f}" for v in values],padding=3,fontsize=10)
        ax.set_ylim(0,max(values)*1.19 if max(values)>0 else 1)
        ax.spines[["top","right"]].set_visible(False)
    fig.suptitle("Monday-Friday METS-R comparison",fontsize=18)
    fig.text(.5,.02,"Original passengers and completed-journey waits. All microtransit vehicles included; fixed buses excluded. One paired seed.",ha="center",fontsize=10)
    fig.tight_layout(rect=[0,.05,1,.94])
    fig.savefig(Path(pair)/"performance_comparison.png",dpi=170);plt.close(fig)
    write(Path(pair)/"performance_comparison.json",{"source_comparison_sha256":hashlib.sha256((Path(pair)/"comparison.json").read_bytes()).hexdigest(),
        "original_demand_sha256":comparison["original_demand_sha256"],"metrics":comparison["metrics"]})

def collect(pair,training,holdout):
    pair,training,holdout=map(Path,(pair,training,holdout))
    baseline,connecting=[read(pair/name/"metrics.json") for name in ("baseline","intermodal")]
    fit,validation=[read(folder/"metrics.json") for folder in (training,holdout)]
    diagnostics_transition=None
    if any(row["source_hashes"].get("orchestration")!=baseline["source_hashes"].get("orchestration") for row in (fit,validation)):
        evidence=pair.parent/"reactive_candidate_evidence"
        subprocess.run([sys.executable,str(evidence/"verify_equivalence.py")],check=True,capture_output=True,text=True)
        diagnostics_transition=read(evidence/"equivalence_proof.json")
        if (diagnostics_transition.get("status")!="passed"
                or diagnostics_transition.get("after_orchestration")!=baseline["source_hashes"]["orchestration"]):
            raise ValueError("No verified diagnostics-only source transition for this study")
    for trial,name in ((fit,"all_attempts.train.json"),(validation,"all_attempts.holdout.json"),
                       (baseline,"all_attempts.json"),(connecting,"all_attempts.json")):
        expected=hashlib.sha256((HERE/"baseline_data/weekday"/name).read_bytes()).hexdigest()
        if trial["source_hashes"].get("demand_model")!=expected:
            raise ValueError("Native trial uses a different demand cohort: "+name)
        for key in ("network","native_patch","native_image","orchestration","observed_bus"):
            if trial["source_hashes"].get(key)!=baseline["source_hashes"].get(key):
                if (key=="orchestration" and (trial is fit or trial is validation) and diagnostics_transition
                        and trial["source_hashes"][key]==diagnostics_transition["before_orchestration"]):
                    continue
                raise ValueError("Training/validation/study evidence differs in "+key)
    policy=baseline["configuration"]["patience_policy"]
    for trial in (connecting,fit,validation):
        other=trial["configuration"]["patience_policy"]
        if {k:v for k,v in other.items() if k!="seed"} != {k:v for k,v in policy.items() if k!="seed"}:
            raise ValueError("Training, validation and comparison must share the selected distribution parameters")
        if trial["configuration"]["taxi_count"] != baseline["configuration"]["taxi_count"]:
            raise ValueError("Selected effective initial fleet must remain fixed")
    comparison=build_comparison(baseline,connecting)
    write(pair/"comparison.json",comparison)
    with (pair/"comparison.csv").open("w",newline="",encoding="utf-8") as stream:
        writer=csv.DictWriter(stream,fieldnames=list(comparison["metrics"][0]))
        writer.writeheader();writer.writerows(comparison["metrics"])
    proof=audit_pair(pair,expected_duration=432000)
    write(pair/"paired_audit.json",proof)
    write(pair/"initial_position_audit.json",proof["initial_positions"])
    patience_proof=audit_patience(pair)
    write(pair/"patience_audit.json",patience_proof)
    reactive_proof=audit_reactive(pair)
    write(pair/"reactive_assignment_audit.json",reactive_proof)
    mileage=analyze_comparison(pair,allow_unclassified=True)
    write(pair/"mileage_breakdown.json",mileage)
    breakdown=journey_breakdown({"baseline":baseline,"intermodal":connecting})
    write(pair/"journey_breakdown.json",breakdown)
    comparison_plot(pair,comparison)
    data_root=HERE/"baseline_data"
    audit=read(data_root/"weekday/data_audit.json")
    supply_path=pair.parent/"supply_review/matched_weekday_supply.json"
    supply=None
    if supply_path.is_file():
        supply=read(supply_path)
        original_audit_path=pair.parent/"data_audit.json"
        if supply["data_audit_sha256"]!=hashlib.sha256(original_audit_path.read_bytes()).hexdigest():
            raise ValueError("Observed supply audit source changed")
        original_audit=read(original_audit_path)
        if any(original_audit[key]!=audit[key] for key in ("source","network","mapped_six_seat","retrospective_split")):
            raise ValueError("Observed supply and portable demand cohorts differ")
        if supply["cohorts"]["mapped_completed"]["requests"]!=audit["mapped_six_seat"]["request_status_counts"]["completed"]:
            raise ValueError("Observed mapped completed-supply cohort does not reconcile")
    evaluation={"training":evaluate(fit,audit,"train"),"holdout":evaluate(validation,audit,"holdout"),
                "study":evaluate(baseline,audit,"annual")}
    passed=all(row["passed"] for row in evaluation.values())
    observed=audit["mapped_six_seat"]
    qualification=("Effective waiting tolerance fitted to administrative request-attempt noncompletion. "
        "Observed nonnegative scheduled-pickup lateness is a proxy for generation-to-pickup wait. "
        "Cancellations and no-shows do not identify a behavioral abandonment hazard. "
        "The April-June cohort informed development after the first service-rate check failed; "
        "its subsequent check is not independent validation. The paired policy result uses one seed.")
    profile={"schema_version":1,"kind":"weekday_effective_patience",
        "fit_status":"validated_proxy" if passed else "qualified_fit",
        "message":("The effective patience reference passed the recorded service-rate and waiting-proxy checks."
                   if passed else "Fitted effective patience is applied. Recorded evaluations below identify remaining service or waiting-proxy mismatch."),
        "qualification":qualification,"patience_policy":policy,
        "parameters":{k:baseline["configuration"][k] for k in ("taxi_count","dispatch_interval_seconds","simulation_seed","demand_seed")},
        "period":{"service_date":"2025-02-17","start_time":"00:00:00","duration_seconds":432000},
        "evaluation":evaluation,"source_hashes":baseline["source_hashes"],
        "diagnostics_source_transition":diagnostics_transition,
        "simulated_waiting_reference":{"training":completed_wait_reference(fit),
            "holdout":completed_wait_reference(validation),"study":completed_wait_reference(baseline)},
        "inputs":{},"observed":{"requests":observed["requests"],"passengers":observed["passengers_with_valid_party_size"],
            "served_passengers":observed["passenger_status_counts"]["completed"],"service_rate":observed["passenger_service_rate"],
            "unserved_rate":observed["passenger_unserved_rate"],"waiting_reference":observed["completed_lateness_passenger_weighted"],
            "scope":"Mapped six-seat weekday all recorded attempts, July 2022-June 2023"},
        "evidence":{"training":str(training.resolve()),"holdout":str(holdout.resolve()),"paired_study":str(pair.resolve())}}
    if supply:
        profile["observed"]["daily_operating_vehicle_ids"]=supply["cohorts"]["mapped_completed"]["splits"]["annual"]
        profile["observed"]["operating_vehicle_definition"]=("Distinct Vehicle IDs serving at least one completed mapped six-seat request per source weekday, including zero-completion days. Daily operating counts do not identify concurrent availability.")
        profile["evidence"]["observed_supply"]=str(supply_path.resolve())
    for key,name in (("annual_model","all_attempts.json"),("bus_gps","observed_service.json.gz")):
        path=data_root/"weekday"/name
        profile["inputs"][key]={"path":"weekday/"+name,"sha256":hashlib.sha256(path.read_bytes()).hexdigest()}
    # Preserve the prior seven-day study before replacing the dashboard reference.
    previous=data_root/"comparison/summary.json"
    if previous.is_file() and read(previous).get("common_settings",{}).get("duration_seconds")==604800:
        archive=data_root/"comparison/observed_alpha075_reactive_week_20261206"
        if not archive.exists():
            archive.mkdir()
            for source in previous.parent.iterdir():
                if source.is_file():shutil.copy2(source,archive/source.name)
    # Publication follows complete pair, patience proof and native result checks.
    write(data_root/"weekday_scenario.json",profile)
    write(data_root/"weekday_calibration.json",profile)
    if supply:write(data_root/"weekday/observed_supply.json",supply)
    write(data_root/"comparison/summary.json",comparison)
    (data_root/"comparison/comparison.csv").write_bytes((pair/"comparison.csv").read_bytes())
    write(data_root/"comparison/paired_audit.json",proof)
    write(data_root/"comparison/initial_position_audit.json",proof["initial_positions"])
    write(data_root/"comparison/patience_audit.json",patience_proof)
    write(data_root/"comparison/reactive_assignment_audit.json",reactive_proof)
    # Do not leave a prior seven-day preflight labeled as current evidence.
    stale=data_root/"comparison/endpoint_preflight_summary.json"
    archived=data_root/"comparison/observed_alpha075_reactive_week_20261206/endpoint_preflight_summary.json"
    if stale.is_file() and archived.is_file() and stale.read_bytes()==archived.read_bytes():
        stale.unlink()
    write(data_root/"comparison/mileage_breakdown.json",mileage)
    for name in ("journey_breakdown.json","performance_comparison.png","performance_comparison.json"):
        shutil.copy2(pair/name,data_root/"comparison"/name)
    (data_root/"comparison/README.md").write_text(
        "# Monday-Friday native comparison\n\n"+profile["message"]+"\n\n"+qualification+"\n\n"
        "The study covers February 17-21, 2025 (120 hours). Monday GPS comes from February 24. No weekend or timetable fallback enters the run.\n\n"
        "The same original demand, initial fleet, seeds and cumulative patience apply to both scenarios. Connecting service uses alpha 0.75 and reactive feeder reuse within five miles. Fixed bus costs are excluded.\n\n"
        "[Metric table](comparison.csv), [native pair audit](paired_audit.json), [patience proof](patience_audit.json), "
        "[vehicle mileage](mileage_breakdown.json), [original passengers](journey_breakdown.json).\n\n"
        "![Recorded weekday comparison](performance_comparison.png)\n\n"
        f"Native evidence: `{pair.resolve()}`. Prior seven-day evidence remains in `observed_alpha075_reactive_week_20261206/`.\n",
        encoding="utf-8")
    write(pair/"calibration_evaluation.json",evaluation)
    return profile

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--pair",type=Path,required=True)
    p.add_argument("--training",type=Path,required=True)
    p.add_argument("--holdout",type=Path,required=True)
    a=p.parse_args()
    profile=collect(a.pair,a.training,a.holdout)
    print(json.dumps({"fit_status":profile["fit_status"],"evaluation":profile["evaluation"]},indent=2))

if __name__=="__main__":main()
