# Weekday calibration and comparison

This study uses Monday 17 February to Saturday 22 February 2025 at 00:00,
a 120-hour window containing Monday through Friday only. Bus GPS from Monday
24 February maps to simulated Monday 17 February. Tuesday through Friday use
18–21 February unchanged. The mapping preserves local clock time, source run
and vehicle identities, stop timing bounds and GPS gaps. No weekend service or
published-timetable fallback enters this study.

## Observed targets and scope

The original 2022–23 Ecolane workbook contains all 261 weekdays. After matching
both trip endpoints to the connected METS-R road network, excluding same-zone
trips and parties above six seats, the cohort contains 81,677 request attempts
and 84,471 passengers. Of those, 46,552 passengers completed service:
55.1100% served and 44.8900% unserved. These are attempts, not deduplicated
customer journeys. Administrative corrections, advance cancellations and
no-shows remain in this denominator.

The experiment treats that aggregate loss as an **effective cumulative waiting
tolerance**. This is an explicit reduced-form assumption. The records do not
identify a behavioral queue-abandonment hazard. The observed wait proxy is
`max(0, pickup arrival - desired pickup)`, with the existing recorded-time
precedence and overnight adjustment. Native wait is generation to pickup.
The proxy includes early/on-time pickups at zero; native wait includes vehicle
approach. We retain and display that difference rather than deleting zeroes.

Train targets and demand atoms use July 2022–March 2023 weekdays. April–June
2023 form a retrospective date check. Both periods have already informed prior
analyses, so this is not an untouched confirmatory test. The final paired study
uses the full-year weekday demand model. The all-year unlimited-patience pilot
only initializes candidate parameters and does not validate a fit.

## Fitting and checks

The objective is the sum of squared normalized errors in passenger service
rate and the exact passenger-weighted completed-wait Wasserstein distance.
Acceptance thresholds set before native candidate evaluation are 3 percentage
points for service rate and 300 seconds for wait W1. These are modeling
tolerances, not confidence intervals. Fixed thresholds, Weibull and lognormal
laws are screened on uncensored native pilot pickup times. That screen freezes
dispatch trajectories and only initializes subsequent native trials, because
abandonment changes vehicle availability. Native feedback determines the final
fit. Report all candidate scores and any failed check.

### What native calibration does

The final calibration runs the full METS-R vehicle and passenger model for each
candidate. It does not force a chosen fraction of passengers to be unserved.

1. Build passenger-weighted service and completed-pickup lateness targets from
   the matched training cohort. Keep the observed zero-lateness mass. Treat
   lateness as the stated proxy for generation-to-pickup waiting.
2. Use an unlimited-patience native pilot to screen fixed, Weibull and lognormal
   budgets against its recorded pickup times. This inexpensive screen holds
   vehicle trajectories fixed and supplies starting candidates only.
3. For each actual candidate, launch a fresh METS-R simulator with its proposed
   fleet size and patience law. Generate the weekday requests, perform real
   dispatch and movement, and cancel queued or assigned requests at their
   cumulative patience deadlines. Require native cancellation receipts. Those
   cancellations change which vehicles can serve later requests, so later
   waiting times must come from another native run, not post-processing the
   unlimited pilot.
4. Advance to the common horizon and collect native pickup/dropoff journals,
   original-journey outcomes and fleet counters. Compute passenger service rate
   and the exact passenger-weighted completed-wait Wasserstein distance. Score
   each candidate with `J = (service_gap / 0.03)^2 + (W1_seconds / 300)^2`.
   Record the two acceptance checks separately, including failures.
5. Apply the documented bounded selection rule to the native training and
   retrospective results. Freeze the selected 18-taxi, lognormal median-1,200 s,
   sigma-3 reference before policy comparisons. The retrospective mismatch
   remains a qualification; subsequent policy seeds do not refit the law.

One deterministic hash draw per original party fixes its patience budget.
Both comparison policies use the same request sequence and draws. Cumulative
waiting includes unassigned queues, assigned vehicles approaching pickup,
transfer buffers, bus waiting and recovery queues. Onboard time pauses the
clock. A native pickup exactly at the deadline wins the tie. Assigned or queued
requests leave only after a successful native cancellation receipt. Native
per-leg queue caps are disabled when this original-journey law is active.

The fixed initial fleet, six-seat capacity, native seed, demand seed, 60-second
controller cadence, weekday bus supply and patience law are common to both
policies. Connecting trips retain alpha 0.75 and the 1.5 total-path ratio.
Feeder vehicles reuse an available feeder within five projected straight-line
miles, otherwise spawn at the bus stop with the shortest native pickup route.
They park and remain available after service. Additional feeder vehicles are
reported as extra supply. Fixed bus mileage and energy are excluded.

## Reproduce and collect

### Frozen reference for this study

The bounded native search selected **18 initial six-seat taxis** and one
lognormal cumulative patience budget per original party, with **median 1,200
seconds and log-space sigma 3**. The original-party budget includes transfer
buffers, vehicle approach and bus waiting; onboard time is excluded. Both final
policies use these same parameters and original-party draws.

| Recorded check | Observed service | Simulated service | Absolute gap | Full-distribution W1 | Result |
| --- | ---: | ---: | ---: | ---: | --- |
| July–March training, seed 42 | 55.0474% | 55.7943% | 0.7468 pp | 255.986 s | Both checks pass |
| April–June retrospective, seed 43 | 55.2917% | 51.6657% | 3.6261 pp | 263.831 s | Service check fails; waiting check passes |

This is a **qualified fit**, not a claim that every check passed. The original
17-vehicle retrospective joint objective was 5.2311; the selected reference
improves it to 2.2343. The 3-point service and 300-second W1 tolerances are
unchanged. April–June informed the subsequent development, so it is not an
independent confirmatory validation set. All earlier failed candidates remain
in the notebook and native output folders.

Observed lateness has a zero point mass that positive elapsed taxi approach
times cannot reproduce exactly. The latent patience law has a long tail (a
theoretical mean of about 30 hours); that is **not** observed mean passenger
waiting. The matched cohort averages 16.65 daily operating vehicle IDs, median
17, which does not identify simultaneous dispatch availability. Fleet-count
trials also change the count-dependent initial placement and do not isolate a
pure vehicle-count effect. Within the final pair, initial fleet and placement
are identical.

Selection evidence and the predeclared bounded rule are in
`output/transit_weekday_calibration_20261206/final_selection.json` and
`refinement_plan_4.json`. The two selected native folders are
`train_week_lognormal18_median1200/` and
`validation_fleet18_median1200/`; each retains the exact score and native
patience proof. The final all-year baseline serves 863/1,560 passengers (55.3205%)
against 55.1100% observed, a 0.2105-point gap. Its completed-wait W1 is 266.508
seconds. Both study checks pass, while the retrospective service mismatch above
keeps the overall reference qualified.

From the repository root, use the project Python environment:

```powershell
python -m demo.transit_dashboard.weekday_calibration_data
python -m demo.transit_dashboard.weekday_calibration_data --split-existing
python -m demo.transit_dashboard.weekday_bus_supply
python -m demo.transit_dashboard.weekday_experiment --output output/transit_weekday_calibration_20261206/pilot_unlimited --days 1 --family disabled
python -m demo.transit_dashboard.patience_fit --pilot output/transit_weekday_calibration_20261206/pilot_unlimited/metrics.json --audit output/transit_weekday_calibration_20261206/data_audit.json --output output/transit_weekday_calibration_20261206/patience_screen.json
```

The selected native training invocation was:

```powershell
python -m demo.transit_dashboard.weekday_experiment --output output/transit_weekday_calibration_20261206/train_week_lognormal18_median1200 --model demo/transit_dashboard/baseline_data/weekday/all_attempts.train.json --bus-gps demo/transit_dashboard/baseline_data/weekday/observed_service.json.gz --days 5 --family lognormal --scale 1200 --shape 3 --fleet 18 --seed 42 --demand-seed 42 --split train
```

The paired run and result-collection commands are:

```powershell
python -m demo.transit_dashboard.weekday_study_pipeline --training output/transit_weekday_calibration_20261206/train_week_lognormal18_median1200 --work output/transit_weekday_calibration_20261206 --validation-dir output/transit_weekday_calibration_20261206/validation_fleet18_median1200 --stage comparison --resume
python -m demo.transit_dashboard.collect_weekday_study --pair output/transit_weekday_calibration_20261206/comparison_final --training output/transit_weekday_calibration_20261206/train_week_lognormal18_median1200 --holdout output/transit_weekday_calibration_20261206/validation_fleet18_median1200
```

The collector independently checks native original journeys, fleet growth,
physical mileage and patience cancellations before publishing the dashboard
reference. It writes the eight-metric comparison, passenger-path breakdown,
audit receipts, performance plot and separate training/retrospective/study
scores. The documented notebook is
`demo/transit_dashboard/notebooks/weekday_patience_calibration.ipynb`.

Each fresh native trial writes configuration/input fingerprints, original
journeys, native taxi waiting samples, cumulative fleet metrics, bus journals,
progress and failures. Completed/generated original passengers define service.
All unfinished and abandoned passengers stay in the denominator. Total mileage,
deadhead, vacant time and energy include every registered microtransit vehicle.
Run commands, selected parameters and final results are added with the completed
study artifacts. A failed or partial run cannot become a comparison result.
Recorded commands retain the original evidence paths. To rerun, choose new
output directories; the native runner refuses to overwrite a populated trial.
The study pipeline's `--resume` option verifies and reuses completed evidence,
rather than rerunning it. `--validation-dir` keeps retrospective candidates in
separate directories so failed checks remain available for inspection.

## Recorded weekday policy comparison

The completed pair uses the same 1,524 original requests carrying 1,560 passengers,
the same initial 18 taxis and recorded starting positions, and the same seeds and
patience draws. Connecting service retains the requested alpha of 0.75 and adds
38 reactive feeder taxis, all retained for reuse. This compares the two specified
operating policies, including their different resulting fleet sizes.

| Metric | Door to door | Connecting |
| --- | ---: | ---: |
| Total microtransit mileage | 13,521.30 mi | 9,103.08 mi |
| Served passengers | 863 | 794 |
| End-to-end service rate | 55.32% | 50.90% |
| Mean total waiting, completed passengers | 18.77 min | 37.06 min |
| Deadhead mileage | 8,879.30 mi | 5,711.77 mi |
| Vacant vehicle time | 2,041.25 vehicle-hours | 5,576.16 vehicle-hours |
| Net microtransit energy consumed | 4,750.55 kWh | 3,188.00 kWh |
| Total distinct microtransit taxis | 18 | 56 |

Connecting service reduces fleet mileage by 32.68% and modelled energy by 32.89%
in this paired realization, while service falls by 4.42 percentage points and
completed-passenger waiting rises by 18.29 minutes. Increased vacant time includes
the expanded, retained feeder fleet. These are one-seed policy results. Energy
has not been calibrated against observed energy measurements.

Of the 794 served connecting-policy passengers, 243 complete the access–bus–egress
chain (30.60%), 516 use direct taxis and 35 finish by recovery taxi after access.
The 278 completed passengers initially selected for connection include those
35 recovery passengers and must not be reported as actual bus users. All original
passengers have terminal outcomes by the common horizon.

Exact values and original-journey classifications are in
[comparison.csv](baseline_data/comparison/comparison.csv) and
[journey_breakdown.json](baseline_data/comparison/journey_breakdown.json).

## Maps and video

Grid maps sum original passenger demand by projected equal-area rectangle.
Each cell is a percentage of all original passengers in the selected cohort,
including unserved requests. Origin and destination maps share cell boundaries
and color normalization. Labels describe requested pickup/dropoff locations,
not completed pickups. Aggregation never exposes individual address labels.

The video replays actual native vehicle positions sampled during the paired
experiments. It labels time acceleration, sampling cadence and scenario policy.
No endpoints or illustrative animation substitute for missing trajectories.
The retained JSONL archives and replay manifest allow the recording to be
reproduced and checked against native output.

## Five-seed policy replications

The follow-up study uses native simulator seeds **40, 41, 42, 43 and 44**.
Demand and original-party patience sampling both stay fixed at **seed 42** in
every round. Actual original-request and patience-budget signatures must match
across all five rounds. Within a seed, door-to-door and connecting service also
share their measured initial taxi positions. The fitted law, 18 initial taxis, weekday bus
replay, alpha 0.75, detour ratio 1.5 and reactive five-mile reuse rule stay fixed.
The existing seed-42 pair is reused only after exact source/configuration checks
and fresh native audits; its original files remain unchanged.

```powershell
python -m demo.transit_dashboard.weekday_replicates --work output/transit_weekday_native_seeds40_44_20261207 --seed-mode native-only --stage run --resume
python -m demo.transit_dashboard.weekday_replicates --work output/transit_weekday_native_seeds40_44_20261207 --seed-mode native-only --stage aggregate
```

The registered plan and per-round evidence are under
`output/transit_weekday_native_seeds40_44_20261207/`. Use `--work` to choose another
study directory. The runner refuses to overwrite a partial trial, mix changed
settings or omit a failed seed. Every new trial uses a fresh owned simulator,
and trials run sequentially. A completed 120-hour simulation can legitimately
contain unfinished passengers, who remain in its service-rate denominator.

Once all five pairs pass their audits, `summary.csv` reports the arithmetic mean
and **sample standard deviation** (`ddof=1`, denominator `5-1`) of the five
per-seed values. `per_seed.csv` preserves every contributing value. Service
rates are averaged per seed rather than calculated from pooled passenger totals.
Waiting is passenger-weighted within each run, then averaged equally across
runs. Paired differences are connecting minus door-to-door within each seed;
their standard deviation is computed from those five differences.

These standard deviations describe native simulation variability conditional on
the same sampled demand and passenger patience budgets.
They are not standard errors or confidence intervals. The additional seeds do
not provide independent real-data validation, and seed 42 also appeared during
model development. The existing video remains an illustrative seed-42 recording.
