# Historical transit calibration experiment

For the current Monday–Friday study, use the [weekday protocol](WEEKDAY_EXPERIMENT.md)
and [calibration notebook](notebooks/weekday_patience_calibration.ipynb). This file
retains the earlier completed-plus-explicit-denial cohort and its failed checks.
Those targets and trials do not describe the new all-attempt effective-patience
calibration.

The bounded search is complete. **The model remains uncalibrated:** none of the
six corrected-runtime training candidates passed both acceptance checks. No
held-out validation was run and no profile was promoted. This document records
the evidence, completed commands and the acceptance rules.

The results below are historical evidence for the earlier pooled demand
generator and native runtime. Weekday-conditioned demand and the bus future-run
correction change the current scenario; its source/runtime fingerprints differ.
These trials must not be reused to validate the revised baseline. No new
calibration or profile promotion is implied by the demand and visualization fixes.

## Current evidence

The completed corrected-runtime trials each generated 160 requests. None has
passed both unchanged acceptance checks:

The portable [run summary](baseline_data/calibration/run_summary.json) records
all six recomputed evaluations, seven performance metrics, source/runtime
fingerprints and artifact paths, with explicit unvalidated status.

| Fleet / horizon | Waiting W1 | Completed requests / service rate | Absolute service gap | Result / evidence |
| --- | ---: | ---: | ---: | --- |
| 13 / 0 s | 1,368.553 s | 151 / 160 = 94.375% | 3.558 percentage points | Waiting fails; service passes. [Evaluation](../../output/transit-calibration-idle-fixed-13-0/collect-fleet13-wait5400-seed42/evaluation.json), [metrics](../../output/transit-calibration-idle-fixed-13-0/collect-fleet13-wait5400-seed42/metrics.json) |
| 13 / 1,200 s | 1,781.340 s | 133 / 160 = 83.125% | 14.808 percentage points | Both fail. [Evaluation](../../output/transit-calibration-idle-fixed-13-1200/collect-fleet13-wait5400-seed42/evaluation.json), [metrics](../../output/transit-calibration-idle-fixed-13-1200/collect-fleet13-wait5400-seed42/metrics.json) |
| 17 / 0 s | 382.706 s | 160 / 160 = 100% | 2.067 percentage points | Waiting fails; service passes. [Evaluation](../../output/transit-calibration-idle-fixed-17-0/collect-fleet17-wait5400-seed42/evaluation.json), [metrics](../../output/transit-calibration-idle-fixed-17-0/collect-fleet17-wait5400-seed42/metrics.json) |
| 18 / 0 s | 500.766 s | 160 / 160 = 100% | 2.067 percentage points | Waiting fails; service passes. [Evaluation](../../output/transit-calibration-idle-fixed-18-0/collect-fleet18-wait5400-seed42/evaluation.json), [metrics](../../output/transit-calibration-idle-fixed-18-0/collect-fleet18-wait5400-seed42/metrics.json) |
| 17 / 600 s | 1,358.498 s | 154 / 160 = 96.250% | 1.683 percentage points | Waiting fails; service passes. [Evaluation](../../output/transit-calibration-idle-fixed-17-600/collect-fleet17-wait5400-seed42/evaluation.json), [metrics](../../output/transit-calibration-idle-fixed-17-600/collect-fleet17-wait5400-seed42/metrics.json) |
| 18 / 1,200 s | 1,157.217 s | 160 / 160 = 100% | 2.067 percentage points | Waiting fails; service passes. [Evaluation](../../output/transit-calibration-idle-fixed-18-1200/collect-fleet18-wait5400-seed42/evaluation.json), [metrics](../../output/transit-calibration-idle-fixed-18-1200/collect-fleet18-wait5400-seed42/metrics.json) |

The best diagnostic setting is **17 vehicles with zero lookahead**. It still
fails waiting fit: W1 is 382.706 seconds against the unchanged 180-second limit.
Its request-weighted mean is close to the source
(15.7041 versus 14.8958 minutes), but its empirical 95th percentile is shorter
(37.327 versus 53 minutes). Matching the mean does not establish a distribution
fit; the exact W1 check remains decisive.

The final 17/600 and 18/1,200 follow-up also failed waiting fit, although both
passed service rate and all picked-up passengers completed their trips. The
declared stopping rule was applied: **no more trials, no use of seeds 43/44,
and no promotion**. Thresholds were not relaxed. The best diagnostic may be
inspected interactively using the explicit-model command in the
[README](README.md#calibrate-and-collect-results); it is not a calibrated preset.

These trials use the verified curbside-idle correction: stale lane-list
membership is removed while coordinates and the road anchor are retained.
The [probe manifest](../../output/native-idle-lane-probe/manifest.json) records
`verified_idle_lane_version: 1`; deployment checks that capability. Frozen
patch SHA-256: `0468889e1b8c4c6423c3b0c56db320cce36ba17e5d6974fb652583459383f1f6`.
The probe verifies the correction, not calibration performance. The earlier
[trajectory audit](../../output/calibration-energy-wait-reconciliation.json)
documents the native blockage that prompted it. Earlier-patch 13-vehicle
failures and interrupted 18-vehicle reservation trials remain historical
diagnostics and cannot certify this runtime. Source targets and thresholds
are unchanged.

## Best unvalidated diagnostic: one-day metrics

These are native microtransit-only measurements for **17 vehicles, zero
lookahead, June 5, 2023**, with simulator and demand seeds 42. They describe
performance, not a successful calibration. Source:
[metrics.json](../../output/transit-calibration-idle-fixed-17-0/collect-fleet17-wait5400-seed42/metrics.json).

| Requested metric | Measured result |
| --- | ---: |
| Total vehicle mileage | 2,288.992 miles |
| Served passengers | 165 |
| Passenger service rate | 100% (165 / 165) |
| Average passenger waiting time | 15.5214 minutes |
| Total deadhead mileage | 1,517.834 miles |
| Total vacant time | 388.505 vehicle-hours |
| Total net consumed energy | 795.337 kWh |

The waiting value above is the dashboard's **passenger-weighted** pickup wait.
Calibration instead weights each completed **request** once: its mean was
15.7041 minutes, with W1 382.706 seconds against the observed pickup-lateness
proxy. All picked-up passengers completed in this run. Buses are excluded;
vacant time includes parking and charging, and net energy includes regeneration.

To inspect this unvalidated setting with the matching demand population:

```powershell
& $transitPython -m demo.transit_dashboard `
  --annual-model demo/transit_dashboard/baseline_data/paratransit_process/calibration_demand_model.json `
  --ignore-calibration-profile --service-date 2023-06-05 --start-time 00:00:00 --days 1 `
  --taxi-count 17 --max-wait-seconds 5400 --dispatch-interval-seconds 30 `
  --reservation-lookahead-seconds 0 --demand-seed 42 --demand-multiplier 1 --simulation-seed 42
```

Use the configured Python environment from the README, or replace
`& $transitPython` with `python`. This launches a new realization and does not
promote the failed diagnostic into a calibrated profile.

## Fixed inputs and acceptance

Run from the repository root with the environment described in the
[dashboard README](README.md#run). For the existing local environment:

```powershell
$transitPython = ".\output\metsr_live_venv\Scripts\python.exe"
```

The completed final pair used these settings:

| Setting | Value |
| --- | --- |
| Service period | June 5, 2023, 00:00:00 through the next midnight; one day |
| Paired candidates | 17 vehicles / 600-second lookahead; 18 vehicles / 1,200-second lookahead |
| Vehicle capacity | Six passenger seats |
| Maximum request wait | 5,400 seconds |
| Training simulator seed | 42 |
| Held-out simulator seeds | 43 and 44; unused because no training candidate passed |
| Demand sampling seed / multiplier | 42 / 1 |
| Demand population | Separate completed-plus-explicit-Denial annual model |
| Dispatch cadence | 30 seconds |
| Fleet placement | `annual_origin_weighted` |
| Dispatch | `oldest_request_nearest_available` |

Both checks must pass in training and in **each** held-out run:

- Exact empirical Wasserstein-1 waiting distance **≤ 180 seconds**.
- Absolute request-service-rate difference **≤ 0.05** (five percentage points).

Wasserstein-1 is the mean absolute quantile difference. The exact maximum CDF
gap is diagnostic only. Thresholds are fixed before these trials; do not relax
them after inspecting outcomes. Reference zero mass and long tails are retained
without smoothing. These are declared engineering tolerances, not confidence
limits estimated from the workbook.

Freeze code, models, network, GTFS, charging/zone data, runtime configuration and
native image before collecting candidates. The recorded fingerprints must
match when evidence is reused or loaded as a calibrated profile. A changed
dispatcher, demand diffusion setting or reservation implementation requires new
evidence. Every fresh trial owns a new native container; other simulations are
not stopped. Output folders must be new.

## What the source targets measure

The references are in [baseline_data/calibration](baseline_data/calibration/README.md).
The waiting target is **nonnegative pickup lateness**:
`max(0, reported pickup arrival - desired pickup)`, in seconds. Desired pickup
uses requested time, then earliest time, then promised time. This is a declared
proxy for simulated generation-to-pickup waiting, not booking-to-pickup wait.
Early observations are clipped to zero; the source also retains their signed
values and counts. All 45,526 retained completed records contribute exact
request-weighted frequencies. The 16,183 zero/early observations remain a point
mass at zero.

The service target is **completed / (completed + explicit Denial)** using
recorded request attempts. `Denial` is a cancellation subcode. Other
cancellations and no-shows are excluded; distinct source Trip IDs remain
distinct attempts, including possible rebookings. This is a completion/denial
proxy, not a population-wide service-rate estimate. After the common road and
six-seat filters there are 45,526 completed plus 961 denied requests, giving a
97.932755% reference rate. The calibration demand model includes both groups.

The calibration model has mean 157.050676 requests/day and CV 0.439444 across
296 source-present dates. The ordinary dashboard's completed-only model is
different. Dates without source records are missing coverage, not zero demand;
source-present dates with no retained eligible requests remain zeros. The
annual profile is pooled across dates and applied to each simulated day.
Weekend evidence is sparse, so generated weekend demand is an assumption,
not an observed weekend replay. A one-day trial evaluates one sampled demand
realization. Keeping demand seed 42 across validation isolates simulator
randomness; it does not validate independent historical days or populations.

When comparing different demand parameters, a fixed seed does not preserve
nested or monotone request samples: daily-intensity and trip draws share a
random-number stream. The multiplier changes the nominal mean correctly, but
changed draw consumption can alter later daily intensities. Use replicated
demand seeds for such comparisons. These calibration trials kept the demand
parameters and seed fixed; this limitation does not explain away their failed
waiting-fit checks.

## Dispatch and physical reservation holds

Initial taxi placement uses annual origin demand weights. Pending requests
are ordered by longest native waiting time, with request ID breaking ties.
Dispatch chooses the nearest available taxi by straight-line distance from its
current native projected position to the mapped origin; taxi ID breaks distance
ties. This is not a network shortest-travel-time optimizer. If current
coordinates remain unavailable after a fresh query, pending dispatch uses an
explicitly warned same-zone/taxi-ID fallback. Native demand diffusion is
disabled: pickup/dropoff uses the closest eligible native road endpoints.

With `--reservation-lookahead-seconds H`, all modeled reservations within the
next `H` seconds are assumed known. The source audit found 96.47% booked before
the service day, supporting an advance-information experiment without proving
that a specific `H` is correct. The supported range is 0–3,600 seconds; zero
disables this policy.

At a control boundary, expired holds are released and pending requests use the
remaining unheld taxis. Eligible idle, empty taxis with enough native battery
may then physically reposition to upcoming origins. Each taxi holds at most
one future reservation and each event receives at most one reposition attempt.
A repositioned taxi is withheld from ordinary dispatch until that reservation's
desired time, even if it arrives early. At expiry it returns to ordinary native
availability and dispatch; the hold does not guarantee arrival or assign a
passenger early. Charging remains active, and an unavailable taxi stays
unavailable. Missing projected positions skip reservation repositioning rather
than invent a location.

Control steps include reservation-window entry and desired-time boundaries, in
addition to the absolute dispatch cadence, resolved to native ticks. Requests
are injected only at their original desired time. The controller does not move
positions directly or offset waiting clocks. Native departure/recovery already
requeues vehicles at a road start with a modeled delay; the lane-list correction
preserves this behavior, which remains a movement-model limitation. Real empty
movement, vacant time and energy remain in the metrics. Inspect
`reservation_audit`: `released_late` counts taxis
unavailable when the hold expires, including moving or charging; it is not a
measured passenger lateness or arrival statistic. `released_after_desired` and
`max_release_delay_seconds` describe hold-release timing.

## Completed final training commands

These are the completed invocations. To reproduce them, choose new output
folders; preserve the interrupted and earlier-patch folders as diagnostics.
Their observations cannot validate this corrected runtime.

```powershell
& $transitPython -m demo.transit_dashboard.calibrate `
  --output output/transit-calibration-idle-fixed-17-600 `
  --service-date 2023-06-05 --start-time 00:00:00 --days 1 `
  --fleet-sizes 17 --wait-limits 5400 `
  --calibration-seeds 42 --demand-seed 42 --demand-multiplier 1 `
  --dispatch-interval-seconds 30 --reservation-lookahead-seconds 600 --collect-only

& $transitPython -m demo.transit_dashboard.calibrate `
  --output output/transit-calibration-idle-fixed-18-1200 `
  --service-date 2023-06-05 --start-time 00:00:00 --days 1 `
  --fleet-sizes 18 --wait-limits 5400 `
  --calibration-seeds 42 --demand-seed 42 --demand-multiplier 1 `
  --dispatch-interval-seconds 30 --reservation-lookahead-seconds 1200 --collect-only
```

`--collect-only` status `collected` means artifacts were written, not that the
candidate passed. Check each `evaluation.json`, complete horizon and native
availability. Adding `--preview` tests preparation/exports only and supplies no
eligible native calibration evidence.

## Selection outcome and validation gate

The declared rule considered only candidates that passed **both** training
checks, then minimized the normalized objective:
`wasserstein_seconds / 180 + service_rate_absolute_gap / 0.05`.
Exact ties favored the smaller fleet, then smaller reservation horizon. No
candidate met both checks, so the feasible set was empty. The best diagnostic
was recorded without advancing to validation. No validation/promotion command
was executed, and the bounded search has ended.

A future calibration claim would still require feasible training plus fresh
validation seeds passing every unchanged check. Neither failed training nor
earlier-patch/interrupted evidence can satisfy that requirement. Reusing metrics
does not change their failed evaluation or convert them into a calibrated proof.

`--reuse-training` is repeatable for distinct declared training configurations.
All files are checked before any new trial: exact source/runtime hashes,
complete operating configuration, top-level/configuration seeds, period,
live native version, horizon and reconciled completed-request observations.
Duplicate, off-grid, stale, incomplete or preview records are rejected. Previous
comparison verdicts are ignored and current comparisons are recomputed. Reuse
cannot be combined with `--collect-only` or `--preview`. Validation is always
fresh; imported training is explicitly marked as reused.

## Artifacts and interpretation

The root `calibration_summary.json` records trials, selection, tolerances,
seeds, checks and import provenance. Trial folders contain:

| File | Contents |
| --- | --- |
| `configuration.json` | Operating parameters, both seeds, period, source hashes and native runtime. |
| `native_run.json` | Owned native directory, port and pinned image; native logs remain in that directory. |
| `progress.json` | Stage, elapsed simulation/wall time and outcome counters. |
| `metrics.json` | Final native measurements, request journal, configuration and provenance. |
| `requests.csv` | Picked-up request journal, including `completed` and `on_board` status. |
| `history.csv` | Time series of dashboard metrics. |
| `experiment.json` | Complete plan, sampled events, history and results. |
| `evaluation.json` | Recomputed W1/CDF/service differences and pass/fail checks. |
| `waiting_distribution.csv` | Exact observed/native empirical CDF union, including zero mass, full tail and request counts. |
| `waiting_distribution.png` | Optional matplotlib figure for 0–120 minutes and the full range; missing dependency is noted in the evaluation. |
| `failure.json` | Error and partial timing evidence if a trial fails. |
| `reuse.json` | Imported metrics path/SHA-256 and original history/native artifact paths; states that no new simulation ran. |

Imported folders contain unchanged copied metrics plus new reuse, evaluation
and CDF files. Their other artifacts remain at the source paths in `reuse.json`.
Never-picked-up requests have no journal row. Generated events and totals remain
in the experiment and metrics. Calibration weights each **completed request**
once. The raw `microtransit` waiting metric weights all picked-up passengers,
including those still on board. Annual-demand dashboard scenarios now use the
`journeys` metric: passenger-weighted total wait across all legs of completed
original journeys. These measures need not agree; the historical diagnostic
above uses the raw pickup metric collected at that time.

Trials stop at the requested horizon with no automatic drain interval.
Unfinished requests remain in the service denominator; unfinished rides are
excluded from the completed-wait comparison. This can censor late requests.
Review generated, picked-up and completed counts alongside the CDF, reservation
audit and charging/position warnings. Mileage, vacant time and energy are
microtransit-only outputs, not fitted acceptance targets. Finite batteries and
the supplied modeled charger layout remain assumptions; this is not a measured
charging-inventory or bus-cost calibration.

## Promotion and dashboard use

Only passing training and every required validation run produce
`validated_profile.json`. `--promote` additionally writes
`baseline_data/calibrated_scenario.json`; failures leave an existing profile
untouched. Profiles include complete proof and bind the target, model, GTFS,
network, runtime code/configuration, charging/zone assets and pinned image.
Changing those inputs invalidates matching evidence.

For a future one-day profile that actually passes, its period can be inspected
with the command below. No such profile was produced by this search:

```powershell
& $transitPython -m demo.transit_dashboard --days 1
```

Startup verifies the profile, selects the calibration demand model and applies
fitted fleet, wait limit, dispatch cadence, reservation horizon, demand seed and
multiplier. The first training simulator seed is the default; explicit CLI
overrides take precedence. A matching scenario still produces a new realization,
not a claim that its new results have already passed. Changed controls, routes
or dates/duration are shown as an unvalidated scenario using a calibrated
reference. The ordinary seven-day default therefore extrapolates a one-day fit;
seven-day acceptance requires separate seven-day training and validation.

`--calibrated-profile PATH` selects another proof, and
`--ignore-calibration-profile` uses the ordinary annual baseline. Missing or
invalid proof cannot mark the baseline calibrated. Attaching to an existing
simulator cannot verify its image fingerprint, so loaded settings remain
unvalidated for that attached run.
