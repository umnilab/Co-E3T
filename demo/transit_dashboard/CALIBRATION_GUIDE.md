# Proposed calibration and validation protocol

Prepared 2026-12-05. This is a methods proposal, not a calibration result. The alpha = 0.5 scenario comparison is a separate experiment; this guide does not report a new calibration fit.

The subsequent Monday–Friday experiment and its fitted cumulative waiting law
are documented in [WEEKDAY_EXPERIMENT.md](WEEKDAY_EXPERIMENT.md) and the
[executed notebook](notebooks/weekday_patience_calibration.ipynb). That study
reports a qualified fit with a remaining retrospective service-rate mismatch.
Statements about repository status below describe the December 5 proposal.

## Demand prediction calibration

Added December 12, 2026. The dashboard now includes a separate daily demand
prediction model in **Baseline validation → Demand prediction**. The existing
annual model samples historical joint origin/destination, pickup-time and party
distributions. The new [forecast model](demand_forecast.py) learns daily request
volumes from earlier dates and predicts a specified later period.

The default history is **365 calendar days** before the forecast start. A fixed
ridge regression fits weekday levels, adding a linear trend with at least
56 days of coverage and 28 observations, and annual sine/cosine terms with at
least 270 days of coverage and 120 observations. Calendar coefficients have
a fixed ridge penalty of 10; weekday levels are unpenalized. Predictions are
nonnegative expected request counts. A historical weekday mean is reported as
a benchmark. These settings are not selected using the validation results.

The live dashboard uses the **currently loaded, network-mapped, six-seat
eligible cohort**, including its active-weekday policy. For the default weekday
study, this means recorded attempts across completion, cancellation and no-show
statuses. It does not mean completed trips, passengers or unrecorded unmet
demand. Missing historical dates are excluded; source-present dates with zero
eligible requests remain observed zeros. Weekends excluded by the study design
receive zero forecasts by policy. A custom scenario without historical daily
counts cannot be forecast from unrelated bundled data.

Validation fits a separate model only on dates preceding the final **28
calendar days** of available history before the requested forecast start. It
reports observed-versus-predicted daily counts, MAE and RMSE in requests/day,
and WAPE as a percentage, for both regression and weekday-mean predictions.
WAPE is undefined when total observed requests are zero. The final forecasting
model is then refit using all available history before the forecast start.
Changing a holdout count cannot affect its prediction; it can affect the final
refit used for subsequent dates.

The bundled year runs **July 1, 2022–June 30, 2023**. Its default forecast starts
July 1, 2023. It cannot supply both a full year of training and a separate later
observed period: the retrospective check uses the available earlier portion
of the year, and predictions after June 30 have no observed validation data.
One annual cycle also cannot establish repeatable year-to-year seasonality.
Holidays, weather and service changes are not modeled. The February 2025 GPS
study remains a constructed scenario; these forecasts do not validate its
projected demand.

The history, start date, horizon and validation window are editable in the
dashboard. Export the JSON report from the same section or reproduce the
published mapped-cohort report from the existing audited daily counts:

```powershell
python -m demo.transit_dashboard.demand_forecast `
  --source demo/transit_dashboard/baseline_data/weekday/data_audit.json `
  --history-days 365 --validation-days 28 --horizon-days 7 `
  --output demo/transit_dashboard/baseline_data/weekday/demand_forecast.json
```

The [published forecast report](baseline_data/weekday/demand_forecast.json)
uses 241 observed weekdays through June 2 for its June 3–30 holdout (20
observed weekdays). It reports:

| Method | MAE (requests/day) | RMSE (requests/day) | WAPE |
| --- | ---: | ---: | ---: |
| Calendar regression | 21.43 | 25.72 | 6.65% |
| Historical weekday mean | 22.59 | 27.56 | 7.01% |

This is a 5.1% relative MAE reduction on one retrospective split, not evidence
of accuracy on another year. The July 1–7 predictions refit on all 261 observed
weekdays in the source year. The live default cohort produces the same daily
predictions and holdout metrics as this audited report.

Four fixed benchmarks now use exactly the same earlier observations as the
regression: the overall historical mean, historical weekday mean, last observed
matching weekday, and mean of the latest four observed matching weekdays. All
predictions remain fixed throughout each holdout window. There is no update from
later observations within a window and no choice of methods based on its errors.

Six nonoverlapping 28-calendar-day windows, January 14–June 30, 2023, cover 120
observed weekdays. Available training grows from 141 to 241 observed weekdays;
these are not six full-year training samples. Average errors over all dates are:

| Method | MAE (requests/day) | RMSE (requests/day) | WAPE |
| --- | ---: | ---: | ---: |
| Calendar regression | 30.85 | 38.75 | 9.42% |
| Recent four matching weekdays | 32.01 | 40.85 | 9.78% |
| Historical weekday mean | 32.03 | 40.13 | 9.78% |
| Overall historical mean | 33.62 | 42.50 | 10.27% |
| Last observed matching weekday | 40.32 | 50.17 | 12.31% |

The model has 3.61% lower MAE than the strongest aggregate benchmark, the recent
four-weekday mean, but wins only four of six windows against that benchmark.
All windows and losses remain in the exported report. This evidence supports
a modest average improvement within the source year, not universal superiority.

The [spatial validation](baseline_data/weekday/forecast_od/od_report.json) uses
the reference map's EPSG:32616 extent and 2.75 km cells. Pre-June-3 joint O/D
shares for each weekday allocate each held-out daily forecast; the same mapped
six-seat request cohort supplies observed cells. The June check totals 6,442
observed and 6,417.9 predicted requests. Origin and destination share total
variation is 10.64% and 10.70%, respectively. These are request-weighted maps,
whereas older calibration maps used passenger weights. The spatial allocation
assumes earlier weekday O/D patterns persist; it is not a separately trained
destination model. It never uses held-out O/D locations to fit its shares.

Regenerate the spatial evidence after regenerating the forecast report:

```powershell
python -m demo.transit_dashboard.forecast_od
```

The CLI also accepts a mapped annual-model audit or a prepared annual model.
An unmapped prepared model is explicitly labeled as a different population.
Forecasting does not mutate trip sampling, fitted patience, fleet settings or
simulation calibration status. Demand forecasting and service calibration must
each be checked on their own targets before forecasts drive a policy study.

## Recovered schedules and GPS replay

`--bus-supply observed` retains the recorded GPS trajectory replay. Its supported
stop events control boarding and drop-off, while bus movement is exogenous.
The default weekday comparison and five-seed demo use this mode.

`--bus-supply recovered` instead reconstructs stop timetables from the same
cleaned GPS evidence. Source-supported arrival/departure clocks remain anchors.
Missing stops inside a run use per-pattern timing weights; endpoint timing is
extrapolated at most 30 minutes per end, with unsupported cases excluded. Each
clock records its evidence basis. The native simulator controls routing, road
travel, boarding, energy and charging; recovered departures are earliest-service
targets, so buses may run late. No GPS trajectory is uploaded in this mode.

The full weekday source supplies 3,095 runs. Recovery retains 2,974 and excludes
121 for excessive endpoint extrapolation, over 49 route patterns. Its independent
line fleets total 101 modeled buses, sized by overlapping target intervals.
This does not recreate the 53 observed vehicle identities or cross-route blocks,
terminal-return reserve or charging reserve. Recovery is a supply reconstruction;
native travel times, dwell and fleet feasibility still require validation.
The recorded replay calibration is never promoted to a recovered-mode result.

A separate [native movement check](../../output/transit_schedule_recovery_20261212/native_smoke_route1/motion_smoke.json)
completed the 07:00–08:00 route-1 period with three recovered runs and three
physical buses. All three changed measured positions across 121 samples each.
This zero-demand functional check verifies native execution without GPS replay;
it does not validate timetable adherence or passenger performance.

Use `--preview --bus-supply recovered` to inspect the recovered source, then
omit `--preview` for native execution. `--bus-supply gtfs` remains the separate
published-timetable option. Source-bound replay and recovered plans are read-only
in the dashboard; demand and microtransit fleet settings remain configurable.

**Calibrate the door-to-door baseline against comparable historical operations, validate it on independent dates, and then freeze its shared parameters for the connecting-service experiment.** The feeder ratio alpha is a policy choice, not a parameter to fit until the connecting scenario reproduces the baseline. Without observations of the proposed connecting service, its end-to-end performance remains a counterfactual prediction.

The distinction matters: verification establishes that the implementation follows the intended model; operational validation assesses accuracy for a stated real-world use. Historical data withheld from model construction provide a separate validation test. [Sargent, Winter Simulation Conference, 2000](https://informs-sim.org/wsc00papers/009.PDF).

## Repository evidence at the time of this proposal

- The baseline is **not calibrated**. The six historical corrected-runtime candidates in [EXPERIMENT_PROTOCOL.md](EXPERIMENT_PROTOCOL.md) failed the declared distribution-fit requirement. The best diagnostic W1 was 382.706 seconds against 180 seconds; no validation seeds were used and no profile was promoted. `baseline_data/calibrated_scenario.json` is absent. Subsequent demand, supply, and runtime changes also prevent those old runs from validating the current model.
- [calibrate.py](calibrate.py) searches fleet size and queue wait limit, with fixed dispatch/lookahead settings for each invocation. Its validation changes simulator seeds on the same sampled demand period; it does **not** implement historical-date holdout. The annual demand model was built from the available year, not a training-only split.
- Its [evaluator](calibration_profile.py) compares completed **taxi requests**, using completed taxi waiting journals and completed/generated taxi requests. Reusing it unchanged for connecting service would count feeder legs rather than original journeys.
- GPS replay and native journey/mileage audits establish reconstruction and execution consistency. Replaying input positions is not an independent validation of bus travel dynamics. Ecolane demand is July 2022–June 2023; bus GPS is February 2025. The current combined week is therefore a constructed scenario. Missing Sunday GPS is supplemented by explicitly modeled GTFS service under the default gap policy. See [BUS_GPS_ANALYSIS.md](BUS_GPS_ANALYSIS.md).

The detailed [empirical data inventory](../../output/transit-alpha05-calibration-data-review.md) records the source counts, distributions, cohort definitions, and available fields.

## Newly checked mileage and shared-service evidence

The [raw workbook audit](../../output/transit-alpha05-azuga-mileage-review.md)
adds concrete calibration candidates that were omitted from the prepared annual
demand extract. Its [aggregate evidence](../../output/transit-alpha05-azuga-mileage-review.json)
reconciles all 63,841 completed records and the exact 45,526 mapped completions.

- All **45,526 mapped completions** have positive `Actual Trip Distance`.
  `Trip Reported Mileage` is positive on **44,109** and zero on **1,417**.
  Reported mileage equals drop-off minus pickup odometer on every mapped record;
  these are duplicated evidence. `Actual Trip Distance` differs from that value
  on most records. Verify the field definitions and units before fitting either.
- Azuga has **25,611 movement segments** and **18 exact vehicle-ID matches** to
  Ecolane, associated with ClasTran. There are **2,000 shared vehicle-date keys**;
  same-ID/same-date linkage covers **18,634 mapped completions**. Actual Azuga dates
  are **August 6, 2022-July 31, 2023**, differing from the workbook filename.
  Its distance unit is not declared in the inspected workbook metadata.
- Of **44,641** valid mapped onboard intervals, **31,490** overlap another recorded
  trip on the same vehicle by more than five minutes. This is evidence consistent
  with shared service, subject to clock and identity verification. It is not a
  verified pooled-passenger percentage. Current taxi dispatch has no incremental
  shared-ride insertion, so use a defensible nonshared cohort or represent the
  observed pooling behavior before fitting against the full service.

Do not sum passenger distances as fleet mileage: overlapping riders can count
the same vehicle movement repeatedly. Whole Azuga vehicle-day totals also include
activity outside the mapped request subset. Construct a matched full-activity
vehicle-day cohort or independently separate the excluded movement. Passenger
onboard distance and total vehicle-day mileage require separate targets.

The reproducible, read-only analysis code is in this dashboard folder:

```powershell
.\output\metsr_live_venv\Scripts\python.exe -m demo.transit_dashboard.inspect_mileage_sources
```

It reads the two identified source workbooks, verifies the mapped cohort, and
writes aggregate findings under `output/`; it does not change simulation inputs
or establish a calibrated mileage target.

## 1. Establish comparable observations before fitting

Use complete operating dates with joined request, vehicle, dispatch, and movement records. Keep source hashes, filtering reasons, timezone (`America/Chicago`), service date, and request/party/vehicle identifiers. Separate missing coverage from observed zero demand. FHWA specifically recommends contemporaneous demand and performance observations; data from different periods can make discrepancies impossible to resolve. [FHWA, Data Collection and Analysis](https://ops.fhwa.dot.gov/publications/fhwahop18036/chapter2.htm).

| Quantity | Required definition and comparison |
| --- | --- |
| Demand | Reproduce eligible request attempts, origin/destination, desired service time, party size, and advance-booking information. Retain explicit denial/cancellation reasons and rebooking links. First test operations with the observed daily request trace; test the stochastic weekday/time-of-day generator separately. |
| Available supply | Use shifts/logon/logoff and vehicle status to measure concurrent vehicles available, occupied, charging, or out of service. The Ecolane summary has 48 distinct completed vehicle IDs, daily mean 19.0 and maximum 31 on days with completions; these are not concurrent fleet counts. GPS bin counts also measure vehicles seen, not available seats. |
| Route distance | Compare corresponding occupied, pickup deadhead, and other empty segments from odometer or quality-controlled GPS. Keep direct shortest-road distance, actual passenger path, and total fleet mileage separate. Passenger trip-distance fields require a verified unit and definition before becoming targets. |
| Travel time | Compare matching pickup-to-dropoff or road-segment intervals by hour, weekday, distance, and OD region. Separate movement from boarding/alighting dwell and schedule holding. Do not infer realistic travel times from matching distance alone. |
| Pickup lateness | Preserve signed `actual pickup arrival - desired pickup`; also report the clipped nonnegative version and its zero mass. Current desired-time precedence is requested, then earliest, then promised. These clocks are not necessarily interchangeable and should be stratified/audited. |
| Passenger waiting | Requires an observed passenger-ready/queue-entry timestamp and pickup/boarding event. Booking-to-pickup, arrival lateness, and ready-to-board waiting are different measurements. Current generation-to-pickup simulation waiting is only comparable to source lateness under an explicit readiness assumption. |
| Service rate | Keep the same request population and horizon on both sides. Existing source target is 45,526 completed / (45,526 completed + 961 explicit denials) = 97.932755%; it excludes other cancellations/no-shows. The ordinary completed-only demand model cannot be used to reproduce that denominator. Report passenger-weighted rates separately. |

The source operator's capacity, pooling, advance reservations, mobility assistance, and dispatch practices must also match the baseline being calibrated. The current pending-request dispatcher assigns one request to an available taxi and removes that taxi from its available list; this path has no incremental shared-ride insertion policy. Six seats constrain party capacity and do not establish observed pooling behavior. Verify any historical shared rides with linked vehicle/trip records before attributing long onboard times to pooling. Likewise, 20 vehicles supplied throughout 168 hours cannot validate observed vacant time without matched on-duty exposure; daily vehicle counts do not establish continuous availability.

## 2. Calibrate a small, identifiable set of baseline mechanics

Fix measured demand and supply first. Check network mapping and travel distances, then time-of-day travel speeds and dwell, then assignment/dispatch and advance-information behavior. Fit only uncertain parameters within defensible observational bounds. Known fleet shifts, capacity, and service rules should be inputs; changing fleet size or demand multiplier to compensate for incorrect routing produces an ambiguous fit. This follows FHWA's recommendation to distinguish known inputs from adjustable parameters and keep the latter limited. [FHWA, Model Calibration](https://ops.fhwa.dot.gov/publications/fhwahop18036/chapter5.htm).

Use multiple targets: travel-time/distance distributions, signed and nonnegative pickup lateness, completion rate, and hourly fleet occupancy/empty activity. Inspect median and tail errors by weekday and period, not just annual means. Require each critical target to pass a prespecified tolerance; a good average score must not hide a failed service or tail-delay check. Existing 180-second W1 and five-percentage-point service tolerances are engineering choices, not confidence intervals inferred from the source.

Fleet-shift replay, matched historical traces, and the complete multi-target scorecard are proposed extensions, not capabilities already supplied by the current calibration CLI. Energy needs independent propulsion, charging-meter/SOC, and vehicle-use observations; otherwise report modeled energy without claiming energy calibration. Bus replay energy is currently unmodeled.

For connecting service, validate **feeder pickup delays and onboard travel times**
by operating condition. The recorded alpha-0.5 pair used an initial distance/speed
forecast that omitted pickup delay, which could make its planned departure
infeasible after actual pickup. The subsequently revised default chooses the
stop pair by distance alone and waits without a bus-wait cap for a qualifying
departure after actual access. It therefore does not require an arrival forecast
for initial selection. Calibration of actual taxi travel and pickup delay remains
necessary for credible waiting and transfer outcomes. Pickup distance remains
outside `first-mile + last-mile < alpha × direct distance`. The saved alpha-0.5
comparison was not rerun or relabeled after this policy change.

## 3. Separate historical holdout from stochastic replication

Declare calibration and untouched validation **dates** before fitting; use complete weeks with adequate weekday/weekend coverage, and document seasonal or operational changes. Build demand distributions and parameter estimates only from training dates. A possible split within the available year is July–March for fitting and April–June for final testing, subject to coverage review; the final test period must not guide parameter selection. If model selection needs a development set, reserve that separately. This applies historical-data validation to the local dataset. [Sargent, 2000](https://informs-sim.org/wsc00papers/009.PDF).

The current annual artifacts already use the full year, and the reneging analysis has inspected and refitted on its April–June holdout. Rebuilding training-only profiles permits a clearly labeled retrospective backtest, but these months cannot be treated as a new untouched confirmatory test. A later independently collected period is preferable for final confirmation.

Use multiple random seeds as an additional uncertainty axis, not a replacement for date holdout. For policy comparisons, start with four replications per condition, estimate variability, and increase the count to achieve a declared confidence/precision target; FHWA gives this approach for alternatives analysis. Report paired outcome differences across common dates and demand realizations, with confidence intervals. Identical simulator seeds alone do not guarantee synchronized random draws when connecting service creates additional legs. [FHWA, Alternatives Analysis](https://ops.fhwa.dot.gov/publications/fhwahop18036/chapter6.htm).

Define end-of-horizon treatment in advance: preserve unfinished requests in service denominators, distinguish incomplete from denied/abandoned, and state whether any clearing period is allowed. Completed-only delay statistics can improve merely because long-waiting passengers are no longer served.

The [current baseline repeat audit](../../output/transit-comparison-alpha05-week-20261205/baseline_comparison_with_previous.json)
illustrates why repeated-run evidence matters: the earlier and current baselines
had identical requests, injection clocks and bus contracts, yet differed by
0.366% in mileage. Only the recorded orchestration fingerprint changed, while
native image/patch and effective runtime hashes matched. Neither baseline has
bus connections, so this is not evidence of an alpha effect, and the cause is
not established by these aggregate audits.

## 4. Do not equate cancellation with identified reneging


The existing [reneging analysis](reneging.py) is labeled `exploratory_proxy_fit`, and does not enable a fitted patience distribution in the simulator. True reneging requires a known waiting start and a confirmed decision to leave that queue. Administrative cancellation, advance cancellation, no-show, denial, and rebooking are not interchangeable events.

Collect passenger-ready time, cancellation time/reason, offered ETA and updates, pickup time, and observation end. Estimate patience only after event labels are validated. Pickups can censor latent patience only under justified censoring assumptions; service and cancellation may depend on the same rider or operating conditions. Model timing uncertainty explicitly where only intervals are known. These distinctions follow the statistical meaning of censoring, not a claim that cancellation timestamps identify patience. [NIST, Censoring](https://itl.nist.gov/div898/handbook/apr/section1/apr131.htm).

## 5. Freeze the baseline, then evaluate connecting policies

After baseline holdout checks pass, freeze input/model/native hashes, demand realization, fleet/capacity, placement/shift rules, dispatch, traffic, and energy assumptions across paired scenarios. Vary alpha and the declared connection policy as experiment factors. The rule is `first-mile + last-mile < alpha × direct microtransit distance`; bus distance is excluded from that saving test, and total planned path detour remains separately constrained. Pickup deadhead, recovery, missed connections, charging, and actual completed journeys determine realized outcomes, so this eligibility rule cannot guarantee fleet mileage savings.

Use original passengers/journeys as the common denominator. Report mileage, served passengers, service rate, waiting, deadhead, vacant time, energy, journey duration, and connection/recovery outcomes; decompose waiting into feeder, bus, and final pickup stages. Preserve incomplete outcomes and mileage that cannot be attributed to finished native logs. Report both totals and mileage per completed passenger.

Connecting-service external validation ultimately needs a pilot or comparable real transfer data: accepted/declined offers, actual transfer arrivals, bus boarding/capacity, missed connections, recovery, and passenger outcomes. FTA has evaluated real first/last-mile services using operational activity and survey evidence; its results are an evaluation precedent, not Birmingham calibration targets. [FTA Report 0239 summary](https://www.transit.dot.gov/sites/fta.dot.gov/files/2022-12/FTA0239-Research-Report-Summary.pdf).

The next reproducible package should contain a cohort/data dictionary, date-split manifest, supply-availability profiles, parameter bounds, target definitions, training and holdout scorecards, seed/uncertainty table, and source/runtime hashes. Until those checks pass, label dashboard outputs **observed-data-informed scenario results, uncalibrated**, including the current alpha-0.5 paired run.
