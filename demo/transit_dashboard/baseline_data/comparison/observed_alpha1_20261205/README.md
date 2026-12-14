# Archived observed-week comparison: alpha = 1.0

For the latest paired experiment, see [the current comparison](../README.md).

This experiment compares two microtransit strategies using the same original
demand, fleet, operating settings, and observed bus supply. It is a scenario
comparison, **not a calibrated baseline**.

**Recorded feeder ratio: α = 1.0.** These results predate the configurable alpha
control and used the strict feeder-distance reduction rule. New scenarios default
to α = 0.5; the saved values below are not results for that new setting. The
reproduction command explicitly selects 1.0 to retain this experiment's rule.

**Completed and audited:** both strategies reached 168 hours with identical
900 original requests / 923 passengers, bus supply, fleet, and seeds.
The connecting strategy used more microtransit mileage and served fewer
passengers in this paired run.

| Metric | Door to door | Connecting service | Difference |
| --- | ---: | ---: | ---: |
| Total microtransit vehicle mileage (miles) | 12,215.12 | 14,325.23 | +2,110.11 |
| Passengers reaching final destination (passengers) | 910 | 886 | -24 |
| End-to-end passenger service rate (%) | 98.59 | 95.99 | -2.60 pp |
| Average total waiting time (minutes) | 14.47 | 29.58 | +15.11 |
| Microtransit deadhead mileage (miles) | 7,839.66 | 10,726.84 | +2,887.18 |
| Total microtransit vacant time (vehicle-hours) | 3,246.28 | 3,259.76 | +13.48 |
| Net microtransit energy consumed (kWh) | 4,174.39 | 5,073.49 | +899.10 |
| Average end-to-end journey time (minutes) | 22.16 | 41.83 | +19.67 |

Total mileage increased **17.27%** and energy increased **21.54%**. The
strict [mileage audit](mileage_breakdown.json) reconciles both runs without
unclassified distance:

| Mileage category | Door to door (mi) | Connecting service (mi) | Change (mi) |
| --- | ---: | ---: | ---: |
| Occupied | 4,375.46 | 3,598.39 | -777.07 |
| Pickup | 7,303.49 | 10,293.62 | +2,990.12 |
| Charging outbound and return | 536.17 | 433.22 | -102.94 |
| Cruising / other relocation | 0.00 | 0.00 | 0.00 |

Completed pickup legs increased from **887 to 1,286**. Average pickup-leg
distance decreased slightly, from 8.23 to 8.00 miles, but the extra pickups
outweighed the occupied-distance saving. Both complete mileage logs record
zero cruising; all 20 vehicles were parked, stationary, empty, and unassigned
at each final snapshot. Vacant time includes this stationary time.

Of 900 requests, **431** initially qualified for connecting service and
**469** used direct fallback. **286** completed the full three-leg journey.
There were **134** recovery taxi requests after the first feeder, of which
132 completed. The connecting run had 37 abandoned original requests
(24 direct, 8 access, 2 bus, 2 recovery, 1 egress), compared with 13 in the
baseline. No original requests remained active at the cutoff. These counts
use requests; the service-rate table uses passengers, including parties.

The [recovery reconstruction](recovery_diagnostics.json) found that all 134
recovery requests missed their initially selected bus departure. At actual
release from the first feeder, 130 next eligible departures exceeded the
30-minute wait limit, and four had no later supported stop pair before the
horizon. No qualifying same-stop connection was overlooked by the recheck.
For these requests, mean taxi pickup wait was **23.37 minutes**; actual first-leg
elapsed time exceeded its distance/speed prediction by **21.19 minutes**.
The initial connection forecast omits taxi pickup delay, so schedule eligibility
at request time can be optimistic. These reasons are reconstructed from saved
source schedules, rather than recorded native cancellation cause codes.

The [paired native audit](paired_audit.json) passed: identical native demand
injection times, identical uploaded bus contracts, and all **4,198 bus runs**
completed in each strategy (3,531 GPS segments plus 667 labeled timetable
fallback runs). All **431** planned connections saved feeder distance; the
smallest saving was **3.853 m**, and the largest planned total-path ratio
was **1.499729**. All 287 native bus pickup/dropoff records reconcile with
their bound runs and original journey chains; one original journey
subsequently abandoned at the last feeder, leaving 286 completed connections.

The minimum saving confirms that the current rule accepts any positive
feeder saving above numerical tolerance. It does not impose a material
saving margin or account for extra pickup travel at route selection.
This measured result does not establish a calibrated or superior strategy.

Recorded trial wall times were **40.58 minutes** for baseline and **53.26
minutes** for connecting service. A Java runtime crash before any intermodal
demand was generated was archived; the successful retry reused the verified
baseline with unchanged settings and source fingerprints. See
[startup_retry.json](../../../../../output/transit-comparison-observed-week-20261205/startup_retry.json).
The failed startup is not included in those trial timers.

Portable artifacts: [summary JSON](summary.json), [metric CSV](comparison.csv),
[native audit](paired_audit.json), [mileage audit](mileage_breakdown.json), and
[recovery diagnostics](recovery_diagnostics.json). The reconstruction code is
saved with the raw pair as
[`audit_recoveries.py`](../../../../../output/transit-comparison-observed-week-20261205/audit_recoveries.py).

## Reproduce the scenario

Run from the repository root in the configured Python environment. This fully
explicit command uses a fresh output directory; it does not overwrite or restart
the completed recorded experiment.

```powershell
$transitPython = ".\output\metsr_live_venv\Scripts\python.exe"
& $transitPython -m demo.transit_dashboard.compare `
  --service-date 2025-02-18 --start-time 00:00:00 --days 7 `
  --bus-supply observed --gps-gap-policy timetable `
  --bus-gps-path demo/transit_dashboard/baseline_data/bus_gps/observed_service.json.gz `
  --taxi-count 20 --seed 42 --demand-seed 42 --demand-multiplier 1 `
  --dispatch-interval-seconds 30 --max-wait-seconds 1800 `
  --detour-ratio 1.5 --feeder-distance-ratio 1.0 --transfer-buffer-seconds 60 `
  --connection-selection timetable_feasible `
  --max-bus-wait-seconds 1800 --access-speed-mps 8.33 `
  --output output/transit-comparison-observed-week-reproduction
```

Each strategy gets its own native simulator. The runner requires both runs to
reach the same finite horizon, reconciles original passenger counts, and checks
identical original OD/time/party records plus input/runtime fingerprints before
producing a comparison. `--resume` accepts only completed trials with matching
settings and hashes; it cannot turn an unfinished native run into completed
evidence. Use a new output directory for a changed scenario.

| Setting | Recorded value |
| --- | --- |
| Study period | February 18, 2025 00:00 through February 25 00:00; 168 hours |
| Service timezone | America/Chicago |
| Bus supply | `observed_replay` |
| GPS gap policy | `timetable`: explicitly modeled GTFS fallback for missing collection periods |
| Microtransit fleet | 20 vehicles, 6 seats each |
| Simulator / demand seeds | 42 / 42 |
| Demand multiplier | 1 |
| Native timestep / controller interval | 0.2 seconds / 30 seconds |
| Initial taxi placement | Annual origin-demand weights |
| Dispatch | Oldest pending request, then nearest available taxi |
| Reservation lookahead | 0 seconds |
| Pending taxi / bus queue limits | 1,800 / 1,800 seconds |
| Transfer buffer | 60 seconds |
| Feeder travel prediction speed | 8.33 m/s |
| Maximum planned total-path detour | 1.5 × direct road distance |
| Feeder distance ratio (α) | 1.0 in this recorded run; new scenario default is 0.5 |

## Connection eligibility

The door-to-door baseline uses one taxi journey per original request. Connecting
service chooses an ordered boarding/alighting pair on one bus line, with supported
service at both stops. Among feasible pairs, it minimizes access plus egress road
distance so the line is near both trip endpoints.

Two separate distance conditions apply:

```text
planned first-mile taxi distance + planned last-mile taxi distance
    < direct microtransit road distance

(planned first-mile taxi distance + selected bus-run distance
    + planned last-mile taxi distance) / direct road distance <= 1.5
```

The first condition is **strict**: equal feeder and direct distances do not
qualify. Bus mileage is excluded from that microtransit saving test but included
in the total passenger-path detour test. The selected bus-run distance follows
its GPS polyline, or the published shape for labeled GTFS fallback. Sparse GPS
stop visits are not treated as full trips with invented intermediate arrivals.

Feeder arrival predictions must allow the transfer buffer and a connection
within the bus-wait limit. Native passenger lifecycle records determine actual
pickup, boarding, alighting, and final service. Ineligible requests use direct
microtransit. After the first feeder completes, an unavailable connection may
trigger a recovery taxi from the transfer stop. Abandonments and unfinished
journeys remain reported.

The saving condition does not predict pickup deadheading, charging travel,
native taxi route choice, or later failed connections. Those are measured fleet
costs. A planned saving does not guarantee lower total fleet mileage.

## Metric definitions

Vehicle costs cover only the trial's microtransit fleet. Bus costs are excluded;
observed replay does not model bus energy or charging. Passenger metrics count
original journeys, never feeder or bus legs as additional passengers.

| Metric | Definition |
| --- | --- |
| Total vehicle mileage | Native taxi movement, occupied and empty, in miles |
| Served passengers | Original passengers reaching their final destination through native dropoff |
| Service rate | Served original passengers / all original generated passengers × 100 |
| Average waiting time | Passenger-weighted sum of all waits before leg pickups for completed original journeys, including transfer buffers and controller delay |
| Total deadhead mileage | Taxi movement with no passengers physically aboard, including pickup and charging travel; reservations alone are not occupancy |
| Total vacant time | Sum of unoccupied vehicle time, including parked, moving, and charging intervals |
| Total energy consumption | Native net taxi energy consumed; regeneration subtracts and charging input is not counted as consumption |
| Average journey time | Passenger-weighted request-to-final-dropoff time for completed original journeys |

The portable comparison displays waiting/journey time in minutes and vacant time
in vehicle-hours; raw trial metrics retain seconds. Differences are connecting
service minus door-to-door. A negative value is lower, not automatically better.
There is no extra clearance period after the horizon: unfinished and abandoned
passengers remain in the service-rate denominator, while time averages condition
on completed journeys. Read service rate and unfinished counts alongside costs
and average times.

## Result collection and evidence

The recorded raw root is
[`output/transit-comparison-observed-week-20261205/`](../../../../../output/transit-comparison-observed-week-20261205/).
Within that root, the runner writes:

- `baseline/` and `intermodal/`: `configuration.json`, `native_run.json`,
  `native_run_contract.json`, `progress.json`, and, when complete, `metrics.json`,
  `requests.csv`, `history.csv`, `experiment.json`, `journeys.json`, and
  `performance.json`. Native bus journals and per-taxi cumulative counters are
  additionally saved as `native_bus_journals.json` and `native_taxi_metrics.json`
  when the corresponding native queries are available.
- `comparison.json` and `comparison.csv`: the validated paired report and metric
  table, written only after both trial results pass the pairing checks.
- Each `native_run.json` points to the exact native simulation directory. Its
  `agg_output/0_0/` contains the available request, vehicle-trip, bus, charging,
  and unfinished-trip logs; filenames contain native run timestamps. Do not
  substitute a different run with a similar name.

The baseline's recorded native directory is
`output/transit_calibration_2b4195fe4b_20261205_062229_seed_42/`.
The connecting run's recorded native directory is
`output/transit_calibration_ecb008eec2_20261205_070605_seed_42/`. The historical `transit_calibration_` directory prefix is an output
naming convention and does not indicate successful calibration.

Rebuild the native and mileage audits with:

```powershell
& $transitPython -m demo.transit_dashboard.audit_paired_experiment `
  --pair output/transit-comparison-observed-week-20261205

& $transitPython -m demo.transit_dashboard.analyze_vehicle_mileage `
  --comparison output/transit-comparison-observed-week-20261205 `
  --output output/transit-comparison-observed-week-20261205/mileage_breakdown.json
```

The audit binds itself to the comparison's creation time, settings, strategies,
source hashes, original-demand digest, and file hash. It verifies cumulative
native mileage against trip logs. Both current trials pass strict reconciliation.
For other trials, the explicit `--allow-unclassified` option is available when
independently saved vehicle counters support a residual missing from available
logs. The `verified_with_unclassified` status preserves that mileage as
**unclassified**, with no invented travel purpose, leg count,
or energy split. Zero logged cruising does not prove zero whole-run cruising
when such a residual exists.

This folder's `summary.json`, `comparison.csv`, `paired_audit.json`, and
`mileage_breakdown.json` are the archived alpha = 1.0 artifacts. The dashboard reads
the report through `/api/comparison` and the mileage audit through
`/api/mileage_audit`; a local `comparison.json` can also be loaded in the UI.
The UI labels an audit as belonging to the displayed comparison only when its
identity matches. Earlier physical-GTFS results remain intact under
[`historical_gtfs_2023_week/`](../historical_gtfs_2023_week/).

Source reconstruction and its evidence are documented in
[`BUS_GPS_ANALYSIS.md`](../../../BUS_GPS_ANALYSIS.md). Prepared GPS/GTFS artifacts
are in [`../bus_gps/`](../../bus_gps/); annual demand inputs are in
[`../paratransit_process/`](../../paratransit_process/). Source hashes, analysis code,
effective configuration, orchestration, and the composite native patch bind the
run to these inputs. Rebuilding or changing them requires new evidence.

## Optional service-zone map layer

Enable **Microtransit service zones** above the map to display Voronoi cells
around the microtransit demand-zone centers only. The layer starts off, adds no
center dots, and stays behind roads, vehicles, and the selected red route.
Cells use projected straight-line distance and are clipped to the network's
bounding rectangle. They are conceptual demand catchments, not road-travel
catchments or native/administrative boundaries, and they do not change dispatch.
`/api/service_zones` supplies cached geometry.

Display validation is recorded in
[`output/transit-voronoi-browser-check.json`](../../../../../output/transit-voronoi-browser-check.json)
and [`output/transit-voronoi-geometry-check.json`](../../../../../output/transit-voronoi-geometry-check.json):
999 bounded cells, no demand-center markers, one geometry fetch across repeated
toggles, and exact map restoration after disabling once Canvas readback settles.
These are display checks, not simulation outcome evidence.

## Interpretation limits

- Bus positions are exogenous GPS replay. Taxi traffic does not delay buses;
  bus congestion, charging, energy, and return-to-route behavior are not simulated.
- February 23 has no GPS observations but published GTFS service. Its fallback
  trips and modeled vehicle resources are assumptions, not observed supply.
- Stop passages and stationary dwell are inferred from bounded observations;
  stationary GPS does not verify open doors. Replay uses an assumed 40-seat bus
  capacity without observed background passenger OD/occupancy demand.
- Annual microtransit observations come from July 2022–June 2023. Projecting their
  weekday patterns onto February 2025 buses is not a simultaneous historical
  demand-and-supply replay.
- Taxi queue limits are not guaranteed pickup-time limits or a calibrated
  reneging function. Once assigned, a request may wait longer while its taxi
  travels to pickup. Taxi charging infrastructure and operating behavior remain
  modeled assumptions.
- The native bus waiting-age clock advances in 60-second zone-refresh increments.
  The two bus-wait abandonments expired about 15-19 seconds before 1,800 elapsed
  seconds and 6-7 seconds before their bound buses arrived. This timing precision
  limitation is preserved in the recorded experiment and recovery diagnostics.
- Planned path distance and actual movement may differ. A first-mile trip still
  consumes mileage if a later connection fails. Missing log classifications are
  reported explicitly rather than assigned a convenient explanation.
- One paired seed does not establish superiority, statistical uncertainty, or
  calibration. Matching seeds also does not force identical stochastic vehicle
  trajectories when the strategies generate different leg sequences.
