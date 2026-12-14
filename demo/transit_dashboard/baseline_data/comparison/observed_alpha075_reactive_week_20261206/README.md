# Observed-week comparison: alpha 0.75, reactive feeders within 5 miles

Both fresh native strategies completed 168 hours, February 18-24, 2025 in
America/Chicago service time. They received the same **900 original requests /
923 passengers**, observed GPS bus replay with labeled Sunday GTFS fallback,
simulation and demand seeds 42, demand multiplier 1, and a 30-second dispatch cadence.
This is an **uncalibrated, single-seed paired scenario comparison**.

**Vehicle supply differs between strategies.** The door-to-door baseline retains
20 six-seat taxis. Connecting service keeps the same initial 20 for direct trips
and direct fallbacks, plus an initially empty, separate feeder pool. It created
**42 additional feeder taxis**; total registered vehicles were
**62**, with a peak of **62 vehicles present**
including the initial pool, parked taxis and charging taxis. These results compare the complete service policies;
they do not isolate a bus-connection effect at equal total fleet supply.

An available feeder can be reused only within **5 miles of the passenger pickup**,
using current projected map distance (not road-route mileage). The nearest
eligible available feeder is reused. If none qualifies, a new six-seat taxi is
created at the physically eligible bus stop minimizing native directed approach-route distance.
A pickup already at a bus stop uses that same stop when its native departure
endpoint can admit a taxi; otherwise it uses the closest eligible stop. Native spawn
coordinates are departure-road starts, so creation at a stop does not imply zero
pickup movement. Feeders park after dropoff and remain available; they are not
retired after each leg. There is no fixed upper limit on this additional pool.
The selector compares distances of the native routes returned under current
routing weights; it does not substitute straight-line distance for stop selection.
Explicit native `NO_ACCESSIBLE_ROUTE` answers exclude those candidates. Ambiguous
native errors stop the run and retain the complete query/response diagnostics.

Both fresh strategies use the same corrected native taxi pickup/departure
mapping. A mapped road must support an arriving trip, a departing trip, and a
physical default-taxi spawn. This prevents a source-only road from being used
as an unreachable taxi pickup target and avoids relying on the native vehicle's
silent destination fallback. Arrival mapping and observed bus trajectories are
unchanged. Both deployments passed a read-only check of
**2,223 zones and
2,058 unique pickup roads**, at tick 0,
with identical native endpoint metadata. Self-route checks validate endpoint
compatibility, not every possible origin-destination connection. See the
[preflight summary](endpoint_preflight_summary.json) and raw preflight evidence
linked below. Aborted attempts preceding this corrected pair are not included
in these results.

Connecting eligibility remains **first-mile + last-mile < 0.75 x direct road
distance**, with a separate total passenger-path detour cap of **1.5**. Initial
stop-pair selection uses distance only. After actual first-mile completion and
the 60-second transfer buffer, the passenger waits for the next qualifying
same-pattern, same-stop-pair run without a bus-wait timeout. Available exported
service, retained distance constraints and the finite horizon still apply.
Taxi pending-queue patience remains 1,800 seconds. Alpha and the 5-mile radius
are policy settings, not fitted calibration parameters.

| Metric | Door to door | Connecting, reactive 5-mile reuse | Difference |
| --- | ---: | ---: | ---: |
| Total microtransit vehicle mileage (miles) | 12,121.56 | 7,854.95 | -4,266.61 |
| Passengers reaching final destination (passengers) | 915 | 923 | +8 |
| End-to-end passenger service rate (%) | 99.13 | 100.00 | +0.87 pp |
| Average total waiting time (minutes) | 14.08 | 257.57 | +243.49 |
| Microtransit deadhead mileage (miles) | 7,693.23 | 4,676.41 | -3,016.83 |
| Total microtransit vacant time (vehicle-hours) | 3,244.91 | 8,748.55 | +5,503.64 |
| Net microtransit energy consumed (kWh) | 4,148.06 | 2,736.21 | -1,411.85 |
| Average end-to-end journey time (minutes) | 21.82 | 271.41 | +249.59 |
| Initial reusable taxi pool (vehicles) | 20 | 20 | +0 |
| Additional feeder taxis created (vehicles) | 0 | 42 | +42 |
| Total distinct microtransit taxis (vehicles) | 20 | 62 | +42 |
| Active microtransit taxis at horizon (vehicles) | 20 | 62 | +42 |
| Retired microtransit taxis (vehicles) | 0 | 0 | +0 |
| Peak concurrent microtransit taxis (vehicles) | 20 | 62 | +42 |

![Recorded native weekly mileage, deadhead, completed passengers and vehicles present](performance_comparison.png)

The [plot manifest](performance_comparison.json) records the exact source hashes
and sample coverage. The four panels use the full recorded experiment histories,
without interpolation or replacement of missing values. Fleet-present counts
include parked and charging vehicles; they are not counts of moving or available
vehicles.

Fleet count rows distinguish the initial pool, cumulative new feeder births,
all registered vehicles, current active vehicles, retired vehicles, and peak
simultaneous active vehicles. Created counts exclude the initial pool; active
and peak counts include it. Mileage, deadhead, vacant time and energy include
all experiment taxis from their recorded creation times, including later
feeder births, pickup trips and charging. Fixed bus costs are excluded.
Vacant time includes parking. Average wait and journey time condition on
completed original passengers; failures and unfinished journeys remain in the
service-rate denominator. Transfer legs are never extra original passengers.

## Original passenger outcomes

| Original passenger outcome | Door to door | Connecting |
| --- | ---: | ---: |
| Completed direct taxi | 915 | 499 |
| Completed taxi-bus-taxi | 0 | 407 |
| Completed access then recovery taxi | 0 | 17 |
| Abandoned | 8 | 0 |
| Unfinished at the cutoff | 0 | 0 |

**407 of
923 served passengers
(44.10%)**
completed the full taxi-bus-taxi chain, across
399 original requests.

The [passenger breakdown](journey_breakdown.json) was reconstructed from the
raw original-journey records and checked against both completion denominators.

## Mileage and validation

| Mileage category | Door to door (mi) | Connecting (mi) |
| --- | ---: | ---: |
| Carrying passengers | 4,428.33 | 3,178.54 |
| Driving to pickup | 7,263.92 | 4,497.65 |
| Driving to charge | 213.54 | 89.61 |
| Returning from charging | 215.77 | 89.14 |
| Cruising without an assignment | 0.00 | 0.00 |
| Other relocation | 0.00 | 0.00 |
| Parked or held idle | 0.00 | 0.00 |

Mileage-audit status: **verified**. The native cumulative distance and available activity logs reconcile without an unclassified residual.
The [paired native audit](paired_audit.json) and
[reactive assignment audit](reactive_assignment_audit.json) passed. The
[mileage audit](mileage_breakdown.json) is bound to the exact comparison hash
and validates the dynamic fleet lifecycle evidence. Fingerprinted simulation
sources were held fixed across both runs; the recorded source/runtime hashes
identify the tested version. Consult each audit's stated
limits: saved assignment positions/certificates are not a complete independent
record of every rejected competitor position or every pruned lower bound.

The independent full-log audits observed **4 baseline and 1 connecting
charging-station departure recoveries**. These were empty charging-related
movements; neither audit found skipped departures, failed routes or passenger
pickup/dropoff remaps. All logged passenger endpoints reconciled with their
native requests. See the raw
[baseline independent native audit](../../../../output/transit-comparison-alpha075-reactive-radius5-mapped-week-20261206/baseline/independent_native_assignment_audit.json)
and [connecting independent native audit](../../../../output/transit-comparison-alpha075-reactive-radius5-mapped-week-20261206/intermodal/independent_native_assignment_audit.json).
The existing charging-departure recovery behavior remains a model limitation.

The [prior shared-fleet alpha-0.75 result](observed_alpha075_shared_20261206/README.md) is preserved
byte-for-byte with its original evidence. It is not relabeled as reactive service
or given a 5-mile reuse limit; the [archive context note](observed_alpha075_shared_20261206/ARCHIVE_NOTE.md)
explains its original paths and launcher defaults. The current result uses its own fresh baseline.
Differences from an older run can include code/runtime changes and are not an
isolated estimate of the reuse-radius effect.

Demand uses annual 2022-23 Ecolane patterns projected onto February 2025 GPS bus
supply; these are not contemporaneous historical observations. Bus motion is
exogenous and bus energy/charging are unmodeled. Pickup travel, delays, fleet
shifts and passenger behavior are not claimed to be calibrated. Unlimited bus
waiting and pattern-specific exported stop-pair coverage can produce overnight
or multi-day delays. One paired seed does not quantify statistical uncertainty.
See the [calibration guide](../../CALIBRATION_GUIDE.md). Old shared-case recovery
and long-wait diagnostics are retained only in their archive, not used as evidence
for the new reactive run.

## Reproduce and collect

From the repository root, choose a fresh output directory and execute the same
frozen runner used for this result. It runs both native strategies, both
deployment endpoint preflights, the paired native and mileage audits, and the
journey waiting-time diagnostics before writing its completion marker:

```powershell
$transitPython = ".\output\metsr_live_venv\Scripts\python.exe"
$transitPair = "output/transit-comparison-reactive-radius5-reproduction"
& $transitPython output/transit-comparison-alpha075-reactive-radius5-mapped-week-20261206/run_frozen_pair.py --output $transitPair
& $transitPython -m demo.transit_dashboard.audit_reactive_fleet --pair $transitPair
& $transitPython output/plot_reactive_week_comparison.py --pair $transitPair
```

The runner contains the exact settings below and preserves its own source hash.
The plot helper requires both passed `endpoint_preflight.json` files; the runner
creates those files through read-only queries after normal deployment. Reusing
an existing output directory is rejected.

For **standard paired metrics without the runner's endpoint-preflight artifacts**,
the equivalent ordinary CLI is shown separately. Choose another fresh output
directory. This alternative does not provide the preflight files required by
the gated plot helper above:

```powershell
$transitPython = ".\output\metsr_live_venv\Scripts\python.exe"
$transitPair = "output/transit-comparison-reactive-radius5-metrics-only"
& $transitPython -m demo.transit_dashboard.compare `
  --days 7 --service-date 2025-02-18 --bus-supply observed --gps-gap-policy timetable `
  --taxi-count 20 --seed 42 --demand-seed 42 --demand-multiplier 1 `
  --dispatch-interval-seconds 30 --max-wait-seconds 1800 --transfer-buffer-seconds 60 `
  --detour-ratio 1.5 --feeder-distance-ratio 0.75 --connection-selection distance_only `
  --feeder-fleet-policy reactive_bus_stop --feeder-reuse-radius-miles 5 `
  --output $transitPair
```

Omitting `--max-bus-wait-seconds` preserves unlimited bus waiting. Raw evidence:
[`output/transit-comparison-alpha075-reactive-radius5-mapped-week-20261206/`](../../../../output/transit-comparison-alpha075-reactive-radius5-mapped-week-20261206/). Each trial contains its configuration,
original journeys, native vehicle counters, fleet lifecycle, bus contracts,
performance profile and `native_run.json` pointing to native logs. The additional
reactive-assignment audit uses the repository module shown above. The exact
[executed run command](../../../../output/transit-comparison-alpha075-reactive-radius5-mapped-week-20261206/run_command.txt) and
[source-freeze record](../../../../output/transit-comparison-alpha075-reactive-radius5-mapped-week-20261206/source_freeze.json) are retained
with this raw pair.
The raw [baseline endpoint preflight](../../../../output/transit-comparison-alpha075-reactive-radius5-mapped-week-20261206/baseline/endpoint_preflight.json)
and [connecting endpoint preflight](../../../../output/transit-comparison-alpha075-reactive-radius5-mapped-week-20261206/intermodal/endpoint_preflight.json)
retain every queried zone record and pickup self-route response. The hook ran
after the ordinary deployment method, issued read-only queries without stepping,
and restored the normal method afterward; its runner source is included in the
source-freeze record.

Portable outputs: [summary JSON](summary.json), [metric CSV](comparison.csv),
[paired audit](paired_audit.json), [mileage audit](mileage_breakdown.json),
[reactive assignment audit](reactive_assignment_audit.json), and
[original passenger breakdown](journey_breakdown.json), plus the
[endpoint preflight summary](endpoint_preflight_summary.json). Measured summary/CSV/audit
files are copied byte-for-byte; the passenger table and this note are derived.
The [comparison plot](performance_comparison.png) and its
[provenance manifest](performance_comparison.json) are copied from the raw pair
after hash validation.
Reload the dashboard and choose **Load saved comparison** to refresh both the
comparison and its matching mileage audit. The optional **Microtransit service
zones** toggle continues to show the demand-center Voronoi layer beneath routes.
