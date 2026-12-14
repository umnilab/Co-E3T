# Observed-week comparison: alpha = 0.75, distance-only selection

Both fresh native trials completed **168 hours**, February 18-24, 2025 in
America/Chicago service time. They received identical **900 requests /
923 passengers**, 20 six-seat taxis, simulator and demand seeds 42,
demand multiplier 1, and 30-second dispatch cadence. This is an **uncalibrated,
single-seed paired scenario comparison**.

Connecting eligibility is **first-mile + last-mile < 0.75 x direct road distance**,
with the separate total passenger-path detour cap **1.5**. Initial line/stop-pair
selection uses distance only. After actual access and the 60-second transfer
buffer, the passenger waits for the next qualifying same-line/stop-pair run
**without a bus-wait timeout**. Actual source support, the distance budget and
the finite study horizon still apply; no remaining qualifying departure triggers
a recovery taxi from the transfer stop. Taxi pending-queue patience remains
1,800 seconds. No new pickup or pooling policy was introduced.

| Metric | Door to door | Connecting, alpha = 0.75 | Difference |
| --- | ---: | ---: | ---: |
| Total microtransit vehicle mileage (miles) | 12,036.95 | 12,894.67 | +857.72 |
| Passengers reaching final destination (passengers) | 910 | 919 | +9 |
| End-to-end passenger service rate (%) | 98.59 | 99.57 | +0.98 pp |
| Average total waiting time (minutes) | 13.83 | 267.07 | +253.25 |
| Microtransit deadhead mileage (miles) | 7,666.37 | 9,721.52 | +2,055.15 |
| Total microtransit vacant time (vehicle-hours) | 3,246.38 | 3,270.39 | +24.01 |
| Net microtransit energy consumed (kWh) | 4,101.46 | 4,540.69 | +439.22 |
| Average end-to-end journey time (minutes) | 21.51 | 280.91 | +259.40 |

Total microtransit mileage **increased 7.13%**.
Fixed bus mileage/energy are excluded. Vehicle totals include actual taxi pickup,
occupied, charging and recovery movement. Vacant vehicle-hours include parked
time. Waiting and journey-time averages condition on completed original
journeys; failures and unfinished journeys remain in the service denominator.

## Passenger outcomes

| Original passenger outcome | Baseline | Connecting |
| --- | ---: | ---: |
| Completed direct taxi | 910 | 499 |
| Completed microtransit-bus-microtransit | 0 | 403 |
| Completed using recovery taxi after access | 0 | 17 |
| Abandoned | 13 | 4 |
| Still unfinished at cutoff | 0 | 0 |

**403 of 919 served passengers (43.85%)** completed the full
microtransit-bus-microtransit chain. Request-level counts are
**416** planned connections,
**395** completed three-leg journeys,
**484** initial direct fallbacks, and
**17** recovery requests after access.
The [passenger breakdown](journey_breakdown.json) counts each original person once.
The [transfer and waiting diagnostics](recovery_diagnostics.json) verify actual
run selection, recovery reasons, long/overnight waits, and unfinished journeys.

## Why waiting increased

Average total waiting across served passengers rose from
**13.83 to 267.07 minutes**.
For the **407 passengers who boarded a bus**, the bus-stage wait
from first-mile dropoff (including the 60-second transfer buffer) had a
**45.06-minute median**,
**9.39-hour mean**,
**56.90-hour 95th percentile**, and
**120.95-hour maximum**.
There were **80 passengers waiting over six hours**;
**62 crossed local midnight** while waiting.
These are simulated waits under the uncapped policy and exported bus supply,
not observed passenger waiting times or typical real-world bus headways.
The audit verified that each bound bus was the first qualifying future run at
the actual transfer release **within its selected route pattern**; no passenger
was left waiting after that bus departed. Of the 80 passengers waiting over six
hours, 24 had earlier supported runs on that pattern that all exceeded the
retained bus-distance budget; the other 56 had no earlier supported ordered stop
pair on the selected pattern. This is a gap in the exported qualifying supply,
not proof that real buses were absent. The implementation also binds to a route
pattern: six of those 56 passengers had an earlier distance-eligible run on another
pattern of the same published route and direction with identical stop IDs.
Those alternatives were excluded by the current pattern binding. This supply
representation and distance filter need attention before interpreting the long
tail as realistic service performance.
See the [long-wait supply analysis](long_bus_wait_diagnostics.json) and its
[reproducible analysis script](../../../../output/transit-comparison-alpha075-week-20261205/audit_long_bus_waits.py).
All 399 bus requests / 407 bus passengers boarded and alighted; four passengers
subsequently abandoned the final taxi leg. No bus-wait abandonments or active
unfinished journeys remained at cutoff. All 17 recovery taxi journeys completed:
14 had no remaining supported departure, and three had future in-horizon runs
that all exceeded the retained distance budget. High eventual completion
coexists with very poor travel times under unlimited waiting in this case.

## Mileage accounting

| Mileage category | Baseline (mi) | Connecting (mi) | Change (mi) |
| --- | ---: | ---: | ---: |
| Carrying passengers | 4,370.58 | 3,173.15 | -1,197.42 |
| Driving to pickup | 7,122.94 | 9,390.83 | +2,267.89 |
| Driving to charge | 271.34 | 164.17 | -107.17 |
| Returning from charging | 272.09 | 166.53 | -105.57 |
| Cruising without an assignment | 0.00 | 0.00 | +0.00 |
| Other relocation | 0.00 | 0.00 | +0.00 |
| Parked or held idle | 0.00 | 0.00 | +0.00 |

The mileage audit status is **verified**. Counts and distances come from
native logs and cumulative counters; a geometric feeder saving is not a guarantee
of reduced fleet mileage. See the exact [mileage audit](mileage_breakdown.json).

Pickup legs increased **887 to 1,312**,
although their mean distance fell from
**8.03 to 7.16 miles**.
The logged decomposition is **+2,267.89 pickup miles**,
**-1,197.42 occupied miles**, and **-212.74 charging miles**.
The additional pickup mileage outweighed occupied and charging savings.
Cruising, other relocation, parking movement and unclassified mileage were zero;
both endpoint snapshots showed all 20 taxis parked, empty and unassigned.

## Verification and scope

The [paired native audit](paired_audit.json) passed: matching original demand and
bus supply, recorded source/runtime identity, alpha and detour constraints, and
actual native pickup/boarding/alighting/dropoff chains. Measured artifacts are
copied byte-for-byte from the raw pair. The [former alpha = 0.5 comparison](observed_alpha05_timetable_20261205/README.md)
is archived with its earlier timetable-feasible selection and 30-minute bus-wait
cap. Differences from that old connecting result mix the alpha change and the
policy change; the fresh door-to-door baseline here is the comparison control.
The fresh baseline's mileage also differs from the archived baseline by 1.10%
despite matching demand, injection clocks and bus contracts; the cause was not
established. See the [repeat-baseline evidence](../../../../output/transit-comparison-alpha075-week-20261205/baseline_comparison_with_previous.json).
This further limits inference from a single seed or from cross-version comparisons.

Demand uses annual 2022-23 Ecolane patterns projected onto February 2025 bus GPS,
with labeled Sunday GTFS fallback. This is not a contemporaneous historical
replay. Bus motion is exogenous and bus energy/charging are unmodeled. Actual
taxi travel and pickup delay remain uncalibrated; see the
[calibration guide](../../CALIBRATION_GUIDE.md). One paired seed does not quantify
statistical uncertainty. Waiting without a bus timeout can include overnight
or multi-day waits; interpret delay together with service and unfinished outcomes.

## Run and collect

From the repository root, choose a fresh output directory:

```powershell
$transitPython = ".\output\metsr_live_venv\Scripts\python.exe"
$transitPair = "output/transit-comparison-alpha075-reproduction"
& $transitPython -m demo.transit_dashboard.compare `
  --days 7 --service-date 2025-02-18 --bus-supply observed --gps-gap-policy timetable `
  --taxi-count 20 --seed 42 --demand-seed 42 --demand-multiplier 1 `
  --dispatch-interval-seconds 30 --max-wait-seconds 1800 --transfer-buffer-seconds 60 `
  --detour-ratio 1.5 --feeder-distance-ratio 0.75 --connection-selection distance_only `
  --output $transitPair
& $transitPython -m demo.transit_dashboard.audit_paired_experiment --pair $transitPair
& $transitPython -m demo.transit_dashboard.analyze_vehicle_mileage `
  --comparison $transitPair --output "$transitPair/mileage_breakdown.json"
```

Omitting `--max-bus-wait-seconds` gives the recorded no-timeout bus policy.
Actual raw output is
[`output/transit-comparison-alpha075-week-20261205/`](../../../../output/transit-comparison-alpha075-week-20261205/).
Wall times were **41.95 minutes** for baseline and
**50.85 minutes** for connecting service.
Each trial retains its configuration, source fingerprints, original journeys,
native request journals, vehicle counters, bus contracts and history.

Portable outputs: [summary JSON](summary.json), [metrics CSV](comparison.csv),
[native audit](paired_audit.json), [mileage audit](mileage_breakdown.json),
and [passenger breakdown](journey_breakdown.json).
Detailed [transfer and waiting diagnostics](recovery_diagnostics.json) preserve
passenger-weighted stage distributions and their exact native evidence.
Refresh the dashboard and choose **Load saved comparison** for this pair.
