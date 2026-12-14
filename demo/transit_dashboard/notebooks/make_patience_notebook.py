"""Generate the reproducible weekday service / waiting / patience notebook."""
from __future__ import annotations
import argparse
from pathlib import Path
import nbformat as nbf


def build(work="output/transit_weekday_calibration_20261206"):
    cells = []
    def md(value): cells.append(nbf.v4.new_markdown_cell(value.strip()))
    def code(value): cells.append(nbf.v4.new_code_cell(value.strip()))

    md(r"""
# Weekday calibration of service and cumulative passenger patience

This notebook separates three pieces of evidence: annual administrative trip
records, an unlimited-patience **native METS-R pilot**, and new native runs with
one cumulative waiting budget per original passenger party. Experiments cover
Monday through Friday only. No simulation is launched by **Run All**.

**Interpretation.** The observed service denominator includes cancellations and
no-shows, many of which precede the requested pickup. These records do not
identify a behavioral reneging hazard. We calibrate an **effective operational
loss model** to that service rate, jointly with the observed pickup-lateness
distribution as a waiting-time proxy. The exact observed zero-lateness mass is
retained. Native request-to-pickup waiting and scheduled-pickup lateness are
different quantities. Fit failures remain visible rather than changing targets.

The first nine months form the retrospective training cohort; the last three
months are a holdout reported separately. The audit file below is the authority
for the precise filters, cohort sizes and periods. All curves and service rates
in this notebook are passenger weighted; party members share one patience draw.
""")
    code("""
from pathlib import Path
import sys, json, hashlib, inspect
import numpy as np
import pandas as pd
import matplotlib.pyplot as plt
from IPython.display import display, Markdown

ROOT = next(p for p in [Path.cwd(), *Path.cwd().parents]
            if (p / "demo/transit_dashboard/config.json").is_file())
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
""" + f"\nfrom demo import study_path\nWORK = study_path({work!r})\n" + """
AUDIT = WORK / "data_audit.json"
PILOT = WORK / "pilot_unlimited/metrics.json"
FIGURES = WORK / "notebook_figures"
FIGURES.mkdir(parents=True, exist_ok=True)
from demo.transit_dashboard.patience_fit import (
    extract_pilot, screen_patience, frozen_outcomes, weighted_cdf)
from demo.transit_dashboard.weekday_experiment import evaluate
from demo.transit_dashboard.helpers.transit_patience import sample_patience, patience_cdf, waiting_deadline_tick
audit = json.loads(AUDIT.read_text(encoding="utf-8"))
pilot = json.loads(PILOT.read_text(encoding="utf-8"))
rows, step_size = extract_pilot(pilot)
train = audit["retrospective_split"]["train"]
reference = train["completed_lateness_passenger_weighted"]
SEED = 42
display(pd.DataFrame([{"artifact": str(p.relative_to(ROOT)),
                       "sha256": hashlib.sha256(p.read_bytes()).hexdigest()}
                      for p in [AUDIT, PILOT]]))
""")
    md("""
## Observed denominators and waiting proxy

Completed passengers divided by all eligible attempted passengers defines the
service target. Filtered/mapped records, missing timestamps, party-size limits
and cancellation timing are retained in `data_audit.json`. The native run keeps
unfinished journeys in its denominator at the end of the horizon; it never
labels them served merely because a taxi or bus picked them up.
""")
    code("""
cohorts = []
for name in ["train", "holdout"]:
    cohort = audit["retrospective_split"][name]
    waits = cohort["completed_lateness_passenger_weighted"]
    zero = weighted_cdf(waits["values_seconds"], waits["counts"], [0])[0]
    cohorts.append({"cohort": name, "attempted requests": cohort["requests"],
        "attempted passengers": cohort["passengers_with_valid_party_size"],
        "service %": 100*cohort["passenger_service_rate"],
        "unserved %": 100*cohort["passenger_unserved_rate"],
        "mean pickup lateness (min)": waits["mean_seconds"]/60,
        "zero pickup lateness %": 100*zero})
display(pd.DataFrame(cohorts).round(3))
display(Markdown("**Identification qualification:** " + str(audit["identification"])))
display(pd.DataFrame.from_dict(train["cancel_timing"], orient="index").fillna(0).astype(int))
""")
    md("""
## Observed operating vehicles and effective simulation supply

The supply review counts distinct Vehicle IDs associated with completed trips
on each source weekday, including zero-completion weekdays. Apply the same
mapping and party-size filters as the simulation demand when estimating its
matched supply. The full source cohort contains additional trips and geography.

The matched cohort averages **16.651 operating IDs per day** (median **17**),
with **16.806** in July–March and **16.185** in April–June. Full-source completed
trips average **18.989 IDs per day**. Daily IDs aggregate a whole operating day;
simultaneous availability requires shift and availability records. Filtering
parties to six passengers also leaves actual observed vehicle capacity unknown.

The **19-vehicle candidate is an upper-range effective supply choice** relative
to the matched mean. Its refinement plan was recorded before the candidate's
outcome. The table and original failed 17-vehicle check remain part of the
calibration record. Recompute the anonymous supply counts with:

```powershell
python -m demo.transit_dashboard.weekday_supply_review --work output/transit_weekday_calibration_20261206
```

`supply_review/canonical_module.json` records equivalence between the canonical
module and the historical script that produced the saved supply audit. The
historical script, result and hashes remain unchanged.
""")
    code("""
SUPPLY = WORK/"supply_review/matched_weekday_supply.json"
if SUPPLY.is_file():
    supply = json.loads(SUPPLY.read_text(encoding="utf-8"))
    assert supply["data_audit_sha256"] == hashlib.sha256(AUDIT.read_bytes()).hexdigest()
    assert supply["cohorts"]["mapped_completed"]["requests"] == audit["mapped_six_seat"]["request_status_counts"]["completed"]
    supply_rows = []
    for cohort in ["mapped_completed", "full_completed"]:
        for split, row in supply["cohorts"][cohort]["splits"].items():
            supply_rows.append({"cohort": cohort, "period": split, "weekdays": row["days"],
                "mean daily operating IDs": row["mean"], "median daily operating IDs": row["median"],
                "days with at least 19 operating IDs": row["days_at_least_19"]})
    display(pd.DataFrame(supply_rows).round(4))
    display(Markdown("**Count definition:** " + supply["definition"]))
    for refinement_path in sorted(WORK.glob("refinement_plan*.json")):
        refinement = json.loads(refinement_path.read_text(encoding="utf-8"))
        display(Markdown("**Refinement registered at:** " + refinement["recorded_at_utc"] +
            "\\n\\n**Candidate:** `" + refinement["candidate_run"] + "`\\n\\n" + refinement["reason"] +
            "\\n\\n" + refinement.get("observational_support", refinement.get("fixed_components", "")) +
            "\\n\\n" + refinement["validation_qualification"]))
else:
    display(Markdown("**Supply review is unavailable; no observed vehicle count is inferred.**"))
""")
    md(r"""
## One waiting budget, shared across every leg

For original party $i$, draw a deterministic common uniform
$U_i=H(\mathrm{seed},\mathrm{journey\ key})$ and transform it to patience $T_i$.
The same ordered demand and seed produce the same draw in door-to-door and
connecting scenarios, regardless of the number of feeder/bus legs.

Candidate laws are a fixed threshold, Weibull
$T=\lambda[-\log(1-U)]^{1/k}$, and lognormal
$T=m\exp[\sigma\Phi^{-1}(U)]$. The total clock sums all pre-pickup taxi/bus
waiting and transfer buffers, and pauses during onboard travel. Assigned but
unpicked taxis still consume patience. Pickup at the exact native deadline wins
the tie. Expiry requires a successful native cancellation receipt; an occupied
passenger is never cancelled. No initial bus-departure feasibility restriction
is added by this clock.

This is one process, not independent waiting-time and reneging knobs. A larger
budget permits a longer wait and changes the probability of eventual service.
""")
    code("""
print(inspect.getsource(sample_patience))
print(inspect.getsource(waiting_deadline_tick))
print("Pilot requests:", len(rows), "native step:", step_size, "seconds")
print("Unfinished pilot passengers:", sum(r["passengers"] for r in rows if not r["completed"]))
""")
    md(r"""
## Fixed-threshold versus distribution screening

We first hold the pilot's native pickup times fixed. A candidate only retains a
pilot completion when its sampled budget survives that pickup. This gives a
cheap initialization; **it is not a new simulated performance result** because
real abandonment changes dispatch, vehicle availability and downstream queues.

For each shape, scale is profiled over outcome-change thresholds using the same
hash draws as the runtime. Weibull shapes are 0.1, 0.15, 0.25, 0.5, 1, 2 and 5;
lognormal spreads are 0.25, 0.5, 1, 1.5, 2, 3 and 4. The passenger-weighted
objective is $(\Delta\mathrm{service}/0.03)^2+(W_1/300\mathrm{s})^2$.
The displayed tolerances are explicit practical criteria, not statistical
confidence intervals. Distribution fitting cannot manufacture zero native wait.
CDF panels display 0–120 minutes. Calculations retain the full observed and
simulated tails; the tables report passenger shares above the display window.
""")
    code("""
screen = screen_patience(rows, step_size, reference, train["passenger_service_rate"], seed=SEED)
(WORK / "notebook_patience_screen.json").write_text(json.dumps(screen, indent=2, allow_nan=False))
summary = []
for profile in screen["profiled_shapes"]:
    best = profile["best"]
    summary.append({**best["policy"], "frozen service %": 100*best["service_rate"],
        "frozen mean wait (min)": best["mean_seconds"]/60,
        "W1 (min)": best["waiting_wasserstein_seconds"]/60,
        "CDF max gap": best["waiting_ks_gap"], "objective": best["objective"],
        "passes frozen screen": best["passes_frozen_screen"],
        "scale sets": profile["scale_sets_evaluated"]})
display(pd.DataFrame(summary).sort_values("objective").round(4))
print("Status:", screen["status"])
""")
    code("""
fig, axes = plt.subplots(1, 2, figsize=(12, 4.4))
support = np.linspace(0, 7200, 601)
axes[0].step(support/60, weighted_cdf(reference["values_seconds"], reference["counts"], support),
             where="post", color="#152b43", lw=2.5, label="Observed lateness proxy (train)")
completed = [r for r in rows if r["completed"]]
axes[0].step(support/60, weighted_cdf([r["waiting_seconds"] for r in completed],
    [r["passengers"] for r in completed], support), where="post", color="#95a4b4", label="Unlimited native pilot")
colors = {"fixed":"#ef9d36", "weibull":"#147d92", "lognormal":"#a44a73"}
screen_tails = [{"series":"Observed training lateness", "share above 120 min":
    1-weighted_cdf(reference["values_seconds"], reference["counts"], [7200])[0]},
    {"series":"Unlimited native pilot", "share above 120 min":
    sum(r["passengers"] for r in completed if r["waiting_seconds"]>7200)/sum(r["passengers"] for r in completed)}]
for family, best in screen["best_by_family"].items():
    outcomes = frozen_outcomes(rows, best["policy"], step_size)
    selected = [r for r in outcomes if r["would_complete_in_frozen_pilot"]]
    screen_tails.append({"series":family+" frozen screen", "share above 120 min":
        sum(r["passengers"] for r in selected if r["waiting_seconds"]>7200)/sum(r["passengers"] for r in selected)})
    axes[0].step(support/60, weighted_cdf([r["waiting_seconds"] for r in selected],
        [r["passengers"] for r in selected], support), where="post", color=colors[family], label=family+" frozen screen")
    axes[1].plot(support/60, [1-patience_cdf(best["policy"], float(t)) for t in support],
                 color=colors[family], label=family)
axes[0].set(xlabel="Waiting / lateness (minutes)", ylabel="Cumulative passenger share",
            title="Native pilot and frozen screen: display 0–120 min", ylim=(0,1.02))
axes[1].set(xlabel="Cumulative waiting budget (minutes)", ylabel="Model survival probability",
            title="Proposed operational patience laws", ylim=(0,1.02))
for ax in axes:
    ax.grid(alpha=.2); ax.legend(fontsize=8)
fig.tight_layout()
fig.savefig(FIGURES / "patience_initialization.png", dpi=180)
plt.show()
display(pd.DataFrame(screen_tails))
""")
    md("""
## Native trials and validation checks

The table below reads completed native runs from the experiment directory.
It evaluates service and the full waiting CDF again after queues and routes
respond to abandonment. The pilot and frozen screen cannot pass this step.
The same model should be applied unchanged to both final five-day scenarios.
The original validation used the April–June observations and a separate demand
seed after the 17-vehicle candidate was frozen. It missed the service criterion,
which informed a fleet refinement. Subsequent checks reuse that evidence and
cannot establish untouched holdout performance. One simulation seed does not
establish Monte Carlo precision; comparison intervals require repetitions.

Each run is scored against both observational targets as a diagnostic. Comparing
a training-demand run against the holdout target does **not** make it an
independent holdout run. The demand-source column identifies the input cohort.
The original failed validation remains in the table alongside later refinement.
Changing the initial fleet count also changes count-dependent deterministic
starting locations. The 17-, 18- and 19-vehicle placements are not nested
additions, so these comparisons describe effective-supply calibration rather
than an isolated vehicle-count capacity effect. The final policy pair shares
the same initial count and placement.
""")
    code("""
native_rows, native_results = [], []
for path in sorted(WORK.rglob("metrics.json")):
    result = json.loads(path.read_text(encoding="utf-8"))
    if result.get("mode") != "live" or not result.get("at_horizon"):
        continue
    config = result["configuration"]
    provenance = json.loads((path.parent/"configuration.json").read_text(encoding="utf-8"))
    demand_source = provenance["source_paths"]["demand_model"]
    if config["service_strategy"]["mode"] != "door_to_door":
        continue
    name = str(path.parent.relative_to(WORK))
    native_results.append((name, result))
    for split in ["train", "holdout"]:
        score = evaluate(result, audit, split)
        native_rows.append({"run": name, "target split": split,
            "demand source": Path(demand_source).name,
            "holdout-demand check": split == "holdout" and ".holdout.json" in demand_source,
            "days": config["duration_seconds"]/86400, "fleet": config["taxi_count"],
            "seed": config["simulation_seed"], "patience": config.get("patience_policy"),
            "service %": 100*score["service_rate"],
            "service gap (pp)": 100*score["service_absolute_gap"],
            "mean wait (min)": score["native_mean_completed_wait_seconds"]/60 if score["native_mean_completed_wait_seconds"] is not None else None,
            "W1 (min)": score["waiting_wasserstein_seconds"]/60 if score["waiting_wasserstein_seconds"] is not None else None,
            "passes both criteria": score["passed"]})
native_table = pd.DataFrame(native_rows)
display(native_table)
native_table.to_csv(WORK / "notebook_native_calibration_scores.csv", index=False)
if not any(r["configuration"].get("patience_policy", {}).get("family", "disabled") != "disabled" for _,r in native_results):
    display(Markdown("**No completed native patience candidate yet: calibration remains unvalidated.**"))
""")
    md(r"""
## Why the tested fixed cap cannot pass the waiting criterion

If a completed simulated wait $Y$ is always at most $c$, its CDF equals one
above $c$. The one-dimensional Wasserstein distance therefore satisfies

$$W_1(X,Y)=\int_{-\infty}^{\infty}|F_X(t)-F_Y(t)|\,dt
\;\geq\;\int_c^\infty[1-F_X(t)]\,dt
=\mathbb{E}[(X-c)_+].$$

Here $X$ is passenger-weighted observed training pickup lateness. The calculation
uses the saved fixed threshold rounded up to the native tick, matching the
controller's deadline rule. Native pickup can win a tie at that deadline.

This bound addresses the **specific tested cap**. If its observed tail area
exceeds the 300-second tolerance, no completed-wait distribution supported under
that cap can pass, even before considering early-CDF mismatch. A longer fixed
threshold has a different bound and remains a separate possibility. The
calculation makes no claim about its service-rate fit.
""")
    code("""
import math
from demo.transit_dashboard.patience_analysis import bounded_support_wasserstein_lower_bound

fixed_diagnostics = []
for name, result in native_results:
    config = result["configuration"]
    policy = config.get("patience_policy", {})
    if policy.get("family") != "fixed":
        continue
    tick = config["step_size"]
    cap = math.ceil(policy["seconds"]/tick - 1e-10)*tick
    observed_tail = bounded_support_wasserstein_lower_bound(reference["values_seconds"], reference["counts"], cap)
    waits = [s["waiting_seconds"] for s in result["microtransit"]["waiting_time_samples"] if s["status"] == "completed"]
    maximum = max(waits) if waits else None
    support_verified = maximum is not None and maximum <= cap+1e-4
    fixed_diagnostics.append({"run": name, "native tick (s)": tick,
        "tick-rounded cap (s)": cap, "maximum completed wait (s)": maximum,
        "observed tail W1 lower bound (s)": observed_tail,
        "completed support verified": support_verified,
        "specific cap exceeds 300-s tolerance": observed_tail > 300})
display(pd.DataFrame(fixed_diagnostics))
pd.DataFrame(fixed_diagnostics).to_csv(WORK/"notebook_fixed_cap_bound.csv", index=False)
""")
    code("""
fig, ax = plt.subplots(figsize=(9, 5))
native_tails = [{"series":"Observed training lateness", "share above 120 min":
    1-weighted_cdf(reference["values_seconds"], reference["counts"], [7200])[0]}]
ax.step(support/60, weighted_cdf(reference["values_seconds"], reference["counts"], support),
        where="post", color="#152b43", lw=3, label="Observed lateness proxy (train)")
for name, result in native_results:
    samples = [r for r in result["microtransit"]["waiting_time_samples"] if r["status"] == "completed"]
    if not samples:
        continue
    native_tails.append({"series":name, "share above 120 min":
        sum(r["passengers"] for r in samples if r["waiting_seconds"]>7200)/sum(r["passengers"] for r in samples)})
    ax.step(support/60, weighted_cdf([r["waiting_seconds"] for r in samples],
        [r["passengers"] for r in samples], support), where="post", lw=1.3,
        label=f'{name}: {result["journeys"]["service_rate_percent"]:.1f}% served')
ax.set(xlabel="Waiting / lateness (minutes)", ylabel="Cumulative passenger share",
       title="Completed native trials: 0–120 min display; full-tail W1", ylim=(0,1.02))
ax.grid(alpha=.2); ax.legend(fontsize=8)
fig.tight_layout(); fig.savefig(FIGURES / "native_patience_validation.png", dpi=180)
plt.show()
display(pd.DataFrame(native_tails))
pd.DataFrame(native_tails).to_csv(WORK/"notebook_native_wait_tails.csv", index=False)
""")
    md(r"""
## Selection history and validation reuse

`frozen_selection.json` preserves the original candidate and its source hash.
Its training pass is retained even though the subsequent validation failed.
The bounded selection is recorded in `final_selection.json`; the completed
paired study is bound by `calibration_summary.json` when available. An optional
`frozen_selection_v2.json` preserves the final selection alongside the study.
The original file is historical evidence and does not force the final fleet.

The following table preserves every completed full-week calibration run. The
initial validation and any later reuse of the April–June reference must be
distinguished when interpreting a pass.
""")
    code("""
history_rows = []
for name, result in native_results:
    if result["configuration"]["duration_seconds"] != 5*86400 or not name.startswith(("train_", "validation")):
        continue
    split = "holdout" if name.startswith("validation") else "train"
    score = evaluate(result, audit, split)
    history_rows.append({"run": name, "initial fleet": result["configuration"]["taxi_count"],
        "evaluation reference": split, "service %": 100*score["service_rate"],
        "target service %": 100*score["target_service_rate"],
        "gap (pp)": 100*score["service_absolute_gap"],
        "W1 (min)": score["waiting_wasserstein_seconds"]/60,
        "passes both criteria": score["passed"]})
display(pd.DataFrame(history_rows))
pd.DataFrame(history_rows).to_csv(WORK/"notebook_selection_history.csv", index=False)
original_validation = WORK/"validation_final/metrics.json"
if original_validation.is_file():
    original_score = evaluate(json.loads(original_validation.read_text()), audit, "holdout")
    display(Markdown(f"**Original validation:** service {100*original_score['service_rate']:.3f}% "
        f"versus {100*original_score['target_service_rate']:.3f}%; "
        f"W1 = {original_score['waiting_wasserstein_seconds']/60:.3f} min. "
        "Fleet refinement used this result. Later evaluations on the same reference are post-refinement checks."))
""")
    md(r"""
## The declared lognormal law, hazard and full tail

For the lognormal model, $\log(T/m)\sim N(0,\sigma^2)$, where $m$ is the median
latent patience. The parameter $\sigma$ is a **dimensionless log-space standard
deviation**; demand variability is controlled separately. The theoretical mean
latent budget is $m\exp(\sigma^2/2)$. It differs from realized passenger waiting.
Every parameter, quantile, survival curve and conditional probability below is
recomputed from the declared selection artifact. The historical trials retain
their own recorded policies in the native-results table.

Write $S(w)=\Pr(T>w)$ and $h(w)=f(w)/S(w)$, with
$f(w)=\phi[\log(w/m)/\sigma]/(w\sigma)$ for $w>0$. If the budget has survived
cumulative waiting $w$, the conditional chance of exhausting it during the next
$\Delta$ waiting seconds is

$$\Pr(w<T\leq w+\Delta\mid T>w)=1-\frac{S(w+\Delta)}{S(w)}.$$

This assumes **continued waiting with no pickup during the interval**. Hazard
has inverse-time units; it is not a finite-interval probability. Native pickup
competes with exhaustion, so these numbers are not the realized fraction leaving
an operational queue. The controller enforces continuous budgets on native ticks.

The unbounded heavy tail is an explicit **reduced-form assumption**, not measured
behavioral tolerance. Some budgets exceed the entire five-day experiment. There
is no separate 30-minute bus-wait cap or advance bus-departure feasibility test:
the same original budget runs through taxi approach, transfer and bus waiting,
and pauses onboard. Unfinished journeys still receive no service credit. The
table below reports the tail beyond the two-hour CDF display, rather than
silently truncating it.
""")
    code("""
from demo.transit_dashboard.patience_analysis import (
    describe_lognormal, survival, hazard_per_second, conditional_departure)

FROZEN = WORK / "frozen_selection.json"
if FROZEN.is_file():
    frozen = json.loads(FROZEN.read_text(encoding="utf-8"))
    original_folder = Path(frozen["selected_run"])
    if not original_folder.is_absolute():
        original_folder = ROOT/original_folder if original_folder.parts[0] == "output" else WORK/original_folder
    assert hashlib.sha256((original_folder/"metrics.json").read_bytes()).hexdigest() == frozen["metrics_sha256"]
    selection_source = next(p for p in [WORK/"calibration_summary.json", WORK/"final_selection.json", WORK/"frozen_selection_v2.json", FROZEN] if p.is_file())
    declared = json.loads(selection_source.read_text(encoding="utf-8"))
    law = describe_lognormal(declared["selected_policy"])
    display(Markdown("**Law source:** `" + str(selection_source.relative_to(ROOT)) + "`"))
    if declared.get("fit_status"):
        display(Markdown("**Selected reference status:** " + declared["fit_status"].replace("_", " ") +
            "\\n\\n" + declared["qualification"]))
    if declared.get("retrospective_score"):
        selected_scores = []
        for label, key in [("Training", "training_score"), ("Retrospective development", "retrospective_score")]:
            score = declared[key]
            selected_scores.append({"check":label, "service %":100*score["service_rate"],
                "target service %":100*score["target_service_rate"],
                "service gap (pp), limit 3":100*score["service_absolute_gap"],
                "W1 (min), limit 5":score["waiting_wasserstein_seconds"]/60,
                "passes both":score["passed"]})
        display(pd.DataFrame(selected_scores))
    display(Markdown(f"**Declared lognormal law:** median {law['median_seconds']/60:g} minutes, "
        f"log-space sigma {law['policy']['sigma']:g}, and theoretical mean latent budget "
        f"{law['mean_seconds']/3600:.3f} hours. Every probability and quantile below uses these parameters."))
    display(Markdown("**Original selection rule (historical):** " + frozen["selection_rule"]))
    display(pd.DataFrame([{"declared initial taxis": declared["selected_fleet"],
        "median budget (min)": law["median_seconds"]/60,
        "log-space sigma": law["policy"]["sigma"],
        "theoretical mean budget (h)": law["mean_seconds"]/3600,
        "95th percentile budget (h)": law["quantiles_seconds"]["0.95"]/3600,
        "99th percentile budget (days)": law["quantiles_seconds"]["0.99"]/86400}]).round(4))
    display(pd.DataFrame(law["tail_probabilities"]).rename(columns={
        "waiting_hours":"Cumulative waiting threshold (h)",
        "probability":"Probability latent budget exceeds threshold"}).round(5))
    display(pd.DataFrame(law["conditional_examples"]).round(5))
    (WORK/"patience_selected_analysis.json").write_text(json.dumps(law, indent=2, allow_nan=False))

    fig, axes = plt.subplots(1, 3, figsize=(15, 4.5))
    axes[0].plot(law["curve_minutes"], law["cdf"], color="#e97b32", label="CDF: exhaustion")
    axes[0].plot(law["curve_minutes"], law["survival"], color="#168b91", label="Survival")
    axes[0].set(xlabel="Cumulative waiting (min)", ylabel="Latent budget probability",
                title="First two hours; full tail shown in table", ylim=(0,1))
    hazard_minutes = np.geomspace(.001, 5*24*60, 600)
    axes[1].semilogx(hazard_minutes,
        [60*hazard_per_second(law["policy"], float(w*60)) for w in hazard_minutes], color="#e97b32")
    axes[1].set(xlabel="Cumulative waiting (min, log axis)", ylabel="Hazard per waiting minute",
                title="Instantaneous exhaustion hazard")
    axes[2].plot(law["curve_minutes"], law["leave_next_five_minutes_probability"], color="#2878b5")
    axes[2].set(xlabel="Already waited (min)", ylabel="Conditional probability",
                title="Leave within next 5 min, with no pickup", ylim=(0,.4))
    axes[0].legend(fontsize=8)
    for ax in axes:
        ax.grid(alpha=.2)
    fig.tight_layout(); fig.savefig(FIGURES/"selected_patience_curves.png", dpi=180)
    plt.show()
else:
    display(Markdown("**Selection is not frozen yet; no selected-law probabilities are reported.**"))
""")
    md("""
## Selected operational model and final weekday comparison

The summary below is published only after native calibration and paired runs
are complete. Its selected run and policy govern the final comparison, while
the original frozen candidate remains in the history. The April–June reference
informed fleet refinement; later agreement on that reference is a reused-data
check. Further independent validation remains needed. The two policies share
original demand and sampled patience. Connecting service also creates and
retains feeder vehicles, so the comparison changes routing and supply.

The reported service and waiting metrics count original passengers, not transfer
legs. The seven requested metrics use native microtransit accounting and exclude
the fixed bus fleet. A reduction in mileage should always be read alongside
served passengers, abandoned passengers and the added fleet.

Actual bus-chain completions require completed access, bus and egress legs.
Recovery after the access leg is counted separately. Adding recovery completions
to bus-chain completions describes a broader group and does not give bus ridership.
Dashboard recording uses a nominal snapshot interval. Playback holds the last
measured position until the next actual stored timestamp; gaps can exceed the
nominal interval and positions are not interpolated.

Energy comes from the METS-R vehicle model and has not been calibrated against
observed energy. Waiting and service agreement does not validate mileage or
energy estimates. Fixed-bus mileage and energy are excluded. The final paired
initial fleet count and placement are shared controls; calibration candidates
with different counts also had different deterministic starting geography.
""")
    code("""
SUMMARY = WORK / "calibration_summary.json"
selected = None
if SUMMARY.is_file():
    selected = json.loads(SUMMARY.read_text(encoding="utf-8"))
elif (WORK/"final_selection.json").is_file() and (WORK/"comparison_final/paired_audit.json").is_file():
    # Read completed native evidence before the video/publication summary exists.
    # This does not create or substitute for the final publication summary.
    selection = json.loads((WORK/"final_selection.json").read_text(encoding="utf-8"))
    profile_path = ROOT/"demo/transit_dashboard/baseline_data/weekday_scenario.json"
    profile = json.loads(profile_path.read_text(encoding="utf-8"))
    pair = WORK/"comparison_final"
    pair_audit = json.loads((pair/"paired_audit.json").read_text(encoding="utf-8"))
    assert pair_audit["status"] == "passed"
    assert pair_audit["initial_positions"]["measured_equality_verified"]
    assert Path(profile["evidence"]["paired_study"]).resolve() == pair.resolve()
    selected = {**selection, "calibration_status": profile["fit_status"],
        "qualification": profile["qualification"],
        "baseline_run": str(pair/"baseline"), "connecting_run": str(pair/"intermodal")}
    display(Markdown("**Native pair is complete.** Results below use the published scenario profile and passed paired audit; the video/publication summary is still separate."))
    display(pd.DataFrame([{"check":name, **value} for name,value in profile["evaluation"].items()]))
if selected is not None:
    display(Markdown("**Calibration status:** " + selected["calibration_status"]))
    display(Markdown(selected["qualification"]))
    if selected.get("validation_note"):
        display(Markdown("**Validation history:** " + selected["validation_note"]))
    display(pd.DataFrame([selected["selected_policy"]]))
    comparison_rows = []
    final_waits = []
    for key, label in [("baseline_run", "Door to door"), ("connecting_run", "Connecting")]:
        folder = Path(selected[key])
        if not folder.is_absolute():
            folder = ROOT/folder if folder.parts[0] == "output" else WORK/folder
        result = json.loads((folder / "metrics.json").read_text(encoding="utf-8"))
        assert result.get("mode") == "live" and result.get("at_horizon")
        assert result["configuration"]["duration_seconds"] == 5*86400
        assert result["configuration"]["taxi_count"] == selected["selected_fleet"]
        assert result["configuration"]["patience_policy"] == selected["selected_policy"]
        m, j = result["microtransit"], result["journeys"]
        completed_original = [journey for journey in j["journeys"] if journey["stage"] == "completed"]
        bus_chain = [journey for journey in completed_original if any(leg["kind"] == "bus" for leg in journey["legs"])]
        assert all([leg["kind"] for leg in journey["legs"]] == ["access", "bus", "egress"] and
            all(leg.get("pickup_tick") is not None and leg.get("completion_tick") is not None for leg in journey["legs"])
            for journey in bus_chain)
        recovery = [journey for journey in completed_original if journey.get("fallback_after_access") and not any(leg["kind"] == "bus" for leg in journey["legs"])]
        values = [sum(leg["pickup_tick"]-leg["ready_tick"] for leg in journey["legs"])*result["configuration"]["step_size"] for journey in completed_original]
        weights = [journey["passengers"] for journey in completed_original]
        tail = sum(weight for value,weight in zip(values,weights) if value>7200)/sum(weights)
        final_waits.append((label, values, weights, tail))
        comparison_rows.append({"policy": label,
            "vehicle mileage (mi)": m["total_vehicle_mileage_miles"],
            "served original passengers": j["served_passengers"],
            "service %": j["service_rate_percent"],
            "mean completed-journey wait (min)": j["average_waiting_time_seconds"]/60,
            "deadhead mileage (mi)": m["total_deadhead_mileage_miles"],
            "vacant time (vehicle-h)": m["total_vacant_time_seconds"]/3600,
            "net energy (kWh)": m["total_energy_kwh"],
            "patience-abandoned passengers": j["patience_abandoned_passengers"],
            "registered vehicles": m["total_registered_vehicle_count"],
            "actual completed bus-chain parties": len(bus_chain),
            "actual completed bus-chain passengers": sum(journey["passengers"] for journey in bus_chain),
            "completed recovery passengers": sum(journey["passengers"] for journey in recovery),
            "completed original wait above 120 min %": 100*tail,
            "metrics sha256": hashlib.sha256((folder / "metrics.json").read_bytes()).hexdigest()})
    final_comparison = pd.DataFrame(comparison_rows)
    display(final_comparison)
    final_comparison.to_csv(WORK / "notebook_final_comparison.csv", index=False)
    annual_wait = audit["mapped_six_seat"]["completed_lateness_passenger_weighted"]
    observed_tail = 1-weighted_cdf(annual_wait["values_seconds"], annual_wait["counts"], [7200])[0]
    fig, ax = plt.subplots(figsize=(10,5))
    ax.step(support/60, weighted_cdf(annual_wait["values_seconds"], annual_wait["counts"], support),
        where="post", color="#102a43", lw=2.5, label=f'Observed annual lateness; {100*observed_tail:.2f}% >120 min')
    for (label, values, weights, tail), color in zip(final_waits, ["#2878b5", "#e97b32"]):
        ax.step(support/60, weighted_cdf(values,weights,support), where="post", color=color,
            label=f'{label}; {100*tail:.2f}% >120 min')
    ax.set(xlabel="Cumulative completed-journey wait (min)", ylabel="Passenger-weighted CDF",
        title="Final paired journeys: display 0–120 minutes; tails retained in calculations", ylim=(0,1.02))
    ax.grid(alpha=.2);ax.legend(fontsize=9);fig.tight_layout()
    fig.savefig(FIGURES/"paired_completed_wait_cdf.png",dpi=180);plt.show()
    manifest_path = selected.get("video", {}).get("capture_manifest")
    if manifest_path:
        manifest_path = Path(manifest_path)
        if not manifest_path.is_absolute():
            manifest_path = WORK/manifest_path
        capture = json.loads(manifest_path.read_text(encoding="utf-8"))
        recording_rows = [{"scenario":key, "frames":value["frame_count"],
            "nominal interval (s)":value["nominal_interval_seconds"],
            **{f"actual gap {stat} (s)":value["gaps_seconds"][stat] for stat in ["min","mean","median","max"]}}
            for key,value in capture.get("native_recording_timing", {}).items() if value]
        display(pd.DataFrame(recording_rows))
    if selected.get("reproducibility", {}).get("commands"):
        display(Markdown("**Recorded study commands.** Native reruns need fresh output folders; the existing evidence is preserved."))
        for command in selected["reproducibility"]["commands"]:
            print(command)
            print()
else:
    display(Markdown("**Completed paired native evidence is not yet available. No policy result is inferred from the pilot or frozen screening.**"))
""")
    md(r"""
## Reproduce and collect evidence

From the repository root, the unlimited native pilot is:
```powershell
.\output\metsr_live_venv\Scripts\python.exe -m demo.transit_dashboard.weekday_experiment --output output/transit_weekday_calibration_20261206/pilot_unlimited --days 1 --fleet 20 --seed 42 --family disabled
```
The screening command (reads artifacts only) is:
```powershell
.\output\metsr_live_venv\Scripts\python.exe -m demo.transit_dashboard.patience_fit --pilot output/transit_weekday_calibration_20261206/pilot_unlimited/metrics.json --audit output/transit_weekday_calibration_20261206/data_audit.json --output output/transit_weekday_calibration_20261206/patience_screen.json --seed 42
```
Generate a candidate command from the printed family parameters below, then
validate a five-day run with unchanged patience. `--scale` means fixed seconds,
Weibull scale seconds, or lognormal median seconds. `--shape` means Weibull shape
or lognormal sigma. Select the training demand model using `--model` during
calibration, then report the separate holdout demand/seed evaluation explicitly.
Use `--strategy intermodal --record` for connecting service and `--record` for
the final baseline to collect native dashboard replay frames.

Each native run writes `configuration.json`, `metrics.json`, `journeys.json`,
`requests.csv`, `history.csv`, `performance.json`, native vehicle journals and a
calibration score. Original journey records contain sampled patience, each leg's
ready/pickup/completion tick, and confirmed cancellation receipts. Unfinished
and abandoned original passengers remain distinct from completed taxi legs.

Rebuild and execute this notebook after final runs:
```powershell
.\output\metsr_live_venv\Scripts\python.exe -m demo.transit_dashboard.notebooks.make_patience_notebook
.\output\metsr_live_venv\Scripts\python.exe -m demo.transit_dashboard.notebooks.execute --notebook demo/transit_dashboard/notebooks/weekday_patience_calibration.ipynb
```
""")
    code("""
for family, best in screen["best_by_family"].items():
    p = best["policy"]
    scale = p.get("seconds", p.get("scale_seconds", p.get("median_seconds")))
    shape = p.get("shape", p.get("sigma", 1))
    print(f"python -m demo.transit_dashboard.weekday_experiment --output {WORK / ('candidate_'+family)} "
          f"--model {WORK / 'data_audit.demand_model.train.json'} --days 1 --fleet 20 --seed {SEED} "
          f"--family {family} --scale {scale:.12g} --shape {shape:.12g}")
""")
    notebook = nbf.v4.new_notebook(cells=cells)
    notebook.metadata = {"kernelspec": {"display_name": "Python 3", "language": "python", "name": "python3"},
                         "language_info": {"name": "python", "version": "3"}}
    nbf.validate(notebook)
    return notebook


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--work", default="output/transit_weekday_calibration_20261206")
    parser.add_argument("--output", type=Path, default=Path(__file__).with_name("weekday_patience_calibration.ipynb"))
    args = parser.parse_args(argv)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    nbf.write(build(args.work), args.output)
    print(args.output.resolve())


if __name__ == "__main__":
    main()
