# Archived observed-week comparison: alpha = 0.5, timetable-feasible selection

Both native strategies completed **168 hours**, February 18-24, 2025 in
America/Chicago service time. This is an **uncalibrated paired scenario comparison**.
They received identical 900 original requests /
923 passengers, 20 six-seat microtransit vehicles,
simulator/demand seeds 42, and the same GPS bus replay with labeled Sunday GTFS fallback.

The connecting rule is **first-mile + last-mile < 0.5 × direct road distance**.
Pickup deadhead and fixed bus mileage are excluded from eligibility; fixed bus
costs are excluded from reported fleet costs. The separate full-path detour cap
is 1.5. All vehicle costs below include the actual microtransit movement, including
pickup, charging and recovery travel. Alpha is a policy parameter, not a fitted
calibration parameter.

| Metric | Door to door | Connecting service | Difference |
| --- | ---: | ---: | ---: |
| Total microtransit vehicle mileage (miles) | 12,170.38 | 12,544.62 | +374.24 |
| Passengers reaching final destination (passengers) | 910 | 914 | +4 |
| End-to-end passenger service rate (%) | 98.59 | 99.02 | +0.43 pp |
| Average total waiting time (minutes) | 14.46 | 17.44 | +2.98 |
| Microtransit deadhead mileage (miles) | 7,799.69 | 8,492.61 | +692.92 |
| Total microtransit vacant time (vehicle-hours) | 3,246.13 | 3,253.06 | +6.92 |
| Net microtransit energy consumed (kWh) | 4,149.05 | 4,337.35 | +188.30 |
| Average end-to-end journey time (minutes) | 22.16 | 26.78 | +4.62 |

Total microtransit mileage **increased 3.08%**
relative to the paired baseline. End-to-end service changed by
**+0.43 percentage points**;
average total wait changed by **+2.98 minutes**.
Time averages condition on completed original journeys; failures remain in the
service-rate denominator. Vacant vehicle-hours include parked time.

## What happened to mileage and transfers

| Mileage category | Door to door (mi) | Connecting service (mi) | Change (mi) |
| --- | ---: | ---: | ---: |
| Carrying passengers | 4,370.69 | 4,052.01 | -318.68 |
| Driving to pickup | 7,298.45 | 8,005.06 | +706.60 |
| Driving to charge | 249.71 | 239.03 | -10.68 |
| Returning from charging | 251.52 | 248.51 | -3.01 |
| Cruising without an assignment | 0.00 | 0.00 | +0.00 |
| Other relocation | 0.00 | 0.00 | +0.00 |
| Parked or held idle | 0.00 | 0.00 | +0.00 |

There were **887** completed taxi pickup legs in the baseline and
**1012** in connecting service. A completed door-to-door journey normally
has one taxi pickup; a completed connecting journey has one at each feeder.
Actual fleet costs are therefore distinct from the planned passenger-leg distance
used in the alpha rule. The mileage audit status is **verified**.
Occupied mileage changed by **-318.68 miles**, while pickup
deadhead changed by **+706.60 miles**. These measured categories
explain why a shorter planned feeder path does not ensure lower fleet mileage.

| Original journey outcome | Door to door | Connecting service |
| --- | ---: | ---: |
| Generated requests | 900 | 900 |
| Generated passengers | 923 | 923 |
| Completed original requests | 887 | 891 |
| Initially planned bus connections | 0 | 121 |
| Completed three-leg journeys | 0 | 81 |
| Initial direct fallback requests | 0 | 779 |
| Recovery taxi requests after access | 0 | 37 |
| Abandoned original requests | 13 | 9 |

These outcome counts use requests, while the service-rate table counts passengers.
Native journals verify actual pickup, bus boarding/alighting, and final dropoff;
transfer legs are not counted as additional original passengers.

All **37** recovery journeys completed. Reconstructing
the schedule at actual feeder completion found that all their original planned
bus departures had already passed: **36**
had no next distance-eligible departure within the 30-minute bus-wait limit, and
**1**
had no later supported stop pair before the horizon. For these recovery cases,
mean access pickup wait was **19.63 minutes**;
the initial distance/speed forecast omits that delay. These reasons are an audit
reconstruction from the recorded schedule, not recorded passenger cancellation
causes. All **84** boarded bus rides reached
their alighting stop; **3**
then abandoned the last-mile taxi leg. There were no bus-wait abandonments.

## Audit evidence and interpretation

The [paired native audit](paired_audit.json) passed, including identical injected
demand and bus contracts, source/runtime fingerprints, all realized bus runs,
the strict alpha threshold, total-path detour, native transfer chains, and metric
reconciliation. It checked **121** planned connections.
The [mileage audit](mileage_breakdown.json) binds its identity to this exact comparison.
The [recovery diagnostics](recovery_diagnostics.json) reconstruct connection
eligibility at actual feeder completion from the exact recorded bus contracts.

The [earlier alpha = 1.0 result](../observed_alpha1_20261205/README.md) is archived
separately with its own evidence. It is not relabeled as alpha = 0.5. The current
pair uses the revised alpha-capable code and fresh native runs for both strategies.
One paired seed does not quantify statistical uncertainty or demonstrate calibration.
The [baseline repeat check](../../../../../output/transit-comparison-alpha05-week-20261205/baseline_comparison_with_previous.json)
found identical original demand, native injection times and bus contracts across
the previous and current baselines, but a 0.366% mileage difference. The
orchestration fingerprint changed; native image, patch and effective runtime
fingerprints did not. This does not establish the cause, and neither baseline
uses bus connections. The comparison above uses its own fresh paired baseline;
the repeat difference is not attributed to alpha.

Demand represents annual 2022-23 Ecolane patterns projected onto February 2025
bus supply, not simultaneous historical observations. Bus motion is exogenous;
bus energy and charging are unmodeled. Initial feeder-time predictions omit taxi
pickup delay, and missed connections can cause recovery trips. The native bus
waiting-age clock has minute-resolution updates. These assumptions are preserved
in the recorded runs rather than changed after observing their outcomes.

For how to calibrate against observations, see the
[calibration and validation guide](../../../CALIBRATION_GUIDE.md). Existing source
targets and the exploratory cancellation/reneging fit are not a calibrated baseline.

## Reproduce and collect

Run from the repository root in the existing Python environment, with a fresh
output directory:

```powershell
$transitPython = ".\output\metsr_live_venv\Scripts\python.exe"
$transitPair = "output/transit-comparison-alpha05-reproduction"
& $transitPython -m demo.transit_dashboard.compare `
  --days 7 --service-date 2025-02-18 --bus-supply observed --gps-gap-policy timetable `
  --taxi-count 20 --seed 42 --demand-seed 42 --demand-multiplier 1 `
  --dispatch-interval-seconds 30 --max-wait-seconds 1800 `
  --connection-selection timetable_feasible `
  --max-bus-wait-seconds 1800 --transfer-buffer-seconds 60 `
  --detour-ratio 1.5 --feeder-distance-ratio 0.5 `
  --output $transitPair

& $transitPython -m demo.transit_dashboard.audit_paired_experiment `
  --pair $transitPair
& $transitPython -m demo.transit_dashboard.analyze_vehicle_mileage `
  --comparison $transitPair `
  --output "$transitPair/mileage_breakdown.json"
```

The actual raw pair is
[`output/transit-comparison-alpha05-week-20261205/`](../../../../../output/transit-comparison-alpha05-week-20261205/).
Each trial includes configuration, source hashes, original journeys, native
request journals, cumulative vehicle counters, bus contracts, history and timing
profiles. Its `native_run.json` identifies the exact native log directory.
Recorded wall times are 44.85 minutes for
baseline and 47.27 minutes for connecting service.

Portable outputs: [summary JSON](summary.json), [metric CSV](comparison.csv),
[paired audit](paired_audit.json), [mileage audit](mileage_breakdown.json), and
[recovery diagnostics](recovery_diagnostics.json).
Refresh the dashboard and choose **Load saved comparison** to display this pair
and its matching mileage breakdown. The optional **Microtransit service zones**
layer remains the 999-cell demand-center Voronoi layer.
