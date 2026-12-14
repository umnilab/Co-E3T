# Observed MAX bus service

The dashboard's observed-supply bundle is reconstructed from the raw MAX vehicle
location CSV. It preserves source vehicle identity, bounded GPS traces, and
supported stop visits. It is an **observed-supply replay**, with estimated stop
passage times where necessary. It is not a calibration of bus traffic dynamics,
charging, energy consumption, passenger occupancy, or the agency's complete fleet.

## Reproduce the analysis

From the repository root:

```powershell
.\output\metsr_live_venv\Scripts\python.exe -m demo.transit_dashboard.prepare_bus_gps `
  --transit-data "D:\OneDrive\OneDrive - purdue.edu\1_Project\Co-E3T\Transit_data"

.\output\metsr_live_venv\Scripts\python.exe -m unittest demo.transit_dashboard.tests.test_bus_gps -v
```

The preparer also accepts `--network-file`, `--output`, `--max-gap-seconds`, and
`--max-staleness-seconds`. It reads the source directory and writes only the
selected output directory. The default output is `baseline_data/bus_gps/`:

- `observed_service.json.gz`: the portable stops, full route patterns, observed
  vehicle segments, sparse stop events, timestamped GPS traces, and provenance.
- `summary.json`: source/code/network hashes, cleaning counts, daily coverage,
  and half-hour observed fleet activity without the large trajectory payload.
- `daily_activity.csv` and `observed_fleet_30min.csv`: inspectable aggregate tables.
- `gtfs_2025.zip`: the accompanying GTFS feed, including stop times, shapes,
  calendar exceptions, and trip/block membership.

The runtime can use these prepared files without the original OneDrive folder.
The compressed payload has a fixed gzip timestamp, and the GTFS archive has
fixed entry timestamps. Identical source paths, contents, settings, and analysis
code therefore produce reproducible payloads. Source records include SHA256 and
byte size. The historical derived JSON dictionaries in the supplied folder are
not used as ground truth: their route/run/vehicle keys omit the service date and
can combine observations across long gaps.

## Time and coverage

`LastUpdated` contains UTC epoch milliseconds, for example
`/Date(1739808411000-0600)/`. The epoch is already UTC; the `-0600` suffix must
**not** be subtracted again. The GTFS agency timezone is `America/Chicago`.
The collection's naive `timestamp` values behave as UTC polling times: median
poll-minus-observation lag is 11.07 seconds, the 90th percentile is 21.18 seconds,
and the maximum is 898.34 seconds. Replay uses `LastUpdated`, not polling time.

The raw observations span February 17, 2025 at 10:06:51 local through February 25
at 15:48:04 local. The recommended seven-day window starts **February 18, 2025**,
avoiding the partially collected first Monday and final Tuesday. It still has
an unresolved Sunday gap.

| Local date | Vehicles with retained fresh GPS | Replay segments | Published GTFS trips | Coverage |
| --- | ---: | ---: | ---: | --- |
| 2025-02-17 | 45 | 439 | 667 | Collection starts at 10:06 local |
| 2025-02-18 | 51 | 645 | 1,147 | Observations present |
| 2025-02-19 | 47 | 629 | 667 | Observations present |
| 2025-02-20 | 44 | 623 | 667 | Observations present |
| 2025-02-21 | 48 | 575 | 667 | Observations present |
| 2025-02-22 | 40 | 436 | 480 | Observations present |
| 2025-02-23 | 0 | 0 | 667 | No GPS observations; service is unknown |
| 2025-02-24 | 45 | 623 | 667 | Observations present |
| 2025-02-25 | 44 | 460 | 1,147 | Collection ends at 15:48 local |

The zero on February 23 means **zero observed vehicles**, not demonstrated zero
service. `calendar_dates.txt` explicitly adds service `1002` on that Sunday.
That service has 667 published trips. Tuesday's 1,147 trips likewise reflect
the supplied calendar exceptions; they are published trips, not observed run
counts. A labeled GTFS fallback is an explicit scenario assumption. Its trips
must remain distinguishable from GPS-derived service. An observed-only scenario
must preserve the Sunday coverage gap.

Half-hour fleet activity counts unique vehicle IDs with at least one retained,
fresh GPS observation in each half-open bin. An ID seen several times contributes
once. These are **bin-based observed counts**, not simultaneous available buses,
complete agency inventory, or evidence that every observed bus was accepting
passengers. Empty bins have `has_gps_observations=false`; they do not certify no
service. Source dates outside the collection are also unsupported.

## Cleaning and reconciliation

The source has 609,164 rows and 53 distinct observed vehicle IDs across 17 routes.
The preparer retains only identifiers and fields needed for service analysis;
driver names and other staff fields are not exported.

| Mutually exclusive row outcome | Rows |
| --- | ---: |
| Bad GPS or communications status | 1,346 |
| Observation older than 120 seconds, or more than 5 seconds in the future | 1,262 |
| Duplicate vehicle ID and GPS observation timestamp after quality filtering | 78,841 |
| Retained unique fresh observations | 527,715 |
| Total | 609,164 |

Duplicate timestamps retain the first collected observation. Conflicting
coordinates at an identical vehicle/timestamp are counted separately if present.
Valid coordinates must be finite and within the configured Birmingham bounding
box. The current source has no additional invalid-coordinate exclusions.

Each vehicle's observations are sorted by GPS time. A new segment starts at a
route, direction, block, or trip-token change, a gap exceeding 90 seconds, or a
spatial jump implying more than 45 m/s. This source produces 3,890 identity
changes, 1,087 observation gaps, and one spatial-jump split. Its 5,031 resulting
segments reconcile to 4,430 retained segments, 95 with fewer than three GPS
points, and 506 with fewer than two supported stop visits. No missing segment
is filled from GTFS and no vehicle is moved between disconnected segments.

Retained replay has 511,756 trace points and 132,790 stop events. The typical
segment has 112 GPS points and 25 supported stops; maxima are 407 and 76.
Segments are not claimed to be complete trips. The median supported-stop fraction
is approximately 85% of the matched full pattern.

## Route, stop, and road matching

The matching GTFS source is
`Data/Data/GTFS data/Birmingham Max GTFS`, whose calendar covers June 3, 2024
through May 31, 2025. The older 2023 feed is not used for GPS matching. The newer
feed contains 18 routes, 57 distinct route/direction/ordered-stop patterns, and
1,224 stops. All full patterns remain in the bundle, including patterns with no
qualifying observed segment; the 17 observed routes therefore do not imply that
the eighteenth route does not exist.

The source's numeric `TripId` matches the hexadecimal token after `t` in many
GTFS trip IDs. This is a provider-specific encoding, not a general GTFS rule.
Matching requires **route ID, block ID, decoded trip token, and active service
calendar**, rather than the trip token alone. The same numeric token occurs on
many routes and blocks. This identity match supports 3,736 retained segments.
The remaining 694 use route, source direction, geographic stop proximity, and
chronological stop order to choose among that route's GTFS patterns. Their
`pattern_match_method` remains explicit; no numerical confidence probability
is invented.

The supplied `shapes.txt` has the malformed first header `)shape_id`. The
preparer repairs exactly that known header to `shape_id` in the portable ZIP,
records the repair, and retains the original source SHA256. Other source values
are unchanged.

GPS coordinates are projected into the native SUMO network's geographic CRS.
They are **actual projected GPS coordinates**, not a shortest-path route and not
a claim of exact directed-road map matching. Bounded linear interpolation between
observations supplies replay positions. Each stop's original WGS84 coordinates
and projected `gps_x/gps_y` remain available. Its native access point `x/y` and
`road_id` are snapped to an eligible road in the largest strongly connected
native component. All 1,224 source stops map successfully; snap distance has
median 4.76 m, 90th percentile 9.50 m, and maximum 158.57 m. Road/network hashes
bind these coordinates to the prepared map.

Map geometry for an observed pattern comes from its representative segment with
the most supported stops, then most GPS points. All qualifying runs remain in
the service data, including shorter patterns and the opposite direction.
Patterns without observed runs retain published GTFS shape geometry with that
basis explicitly labeled. Repeated visits to the same stop retain distinct
`pattern_index` values; the runtime can assign separate native occurrence aliases
without losing the original stop ID.

## Stop-event evidence and uncertainty

Stop events are inferred in GTFS order from observations within the same bounded
segment. They are sparse: an unobserved stop has no invented arrival time.

- **Stationary observations near a stop:** at least two nearby samples within
  45 m with reported speed at most 3 mph. Arrival and departure are the first and
  last supported stationary sample times. This supports 12,419 events. It does
  not prove the doors were open throughout a layover.
- **Nearest observed passage:** a nearby sample within 45 m, without supported
  dwell. Arrival equals departure at the closest sample time. This supports
  54,095 events.
- **Short interpolated passage:** the GPS segment passes within 25 m of a stop,
  with a gap of at most 90 seconds and a chord of at most 500 m. Arrival equals
  departure at the interpolated closest-approach time. This supports 66,276 events.

Each event records its method, minimum geographic distance, arrival/departure
estimate, and lower/upper observation-time bounds. An actual nearby visit takes
precedence over an interpolated crossing within the same observation bracket.
Events must advance in both pattern order and time. Boarding availability during
an inferred stationary interval is a replay modeling assumption, not an observed
door-open or passenger-pickup event.

Each event also carries cumulative distance along the observed GPS polyline,
including separate arrival and departure distances. These permit a bus-leg
distance estimate from the selected run rather than the earlier shortest-road
approximation. GPS noise and straight interpolation between samples remain
measurement limitations. These distances do not measure energy use.

Validation checks timestamp interpretation, deduplication, stale records,
calendar exceptions, observation gaps, spatial jumps, short-pass interpolation,
stationary dwell bounds, repeated-stop ordering, fleet-bin boundaries, and the
known header repair. The full bundle was also checked for strictly increasing
trace times, nonoverlapping runs for each source vehicle, bounded gaps, ordered
stop events, time bounds contained within their observed segment, and successful
native stop mappings.

The observed IDs establish vehicles seen during this collection, not a verified
inventory or propulsion classification. The legacy active-vehicle workbook is
not used to infer propulsion or capacity. Replay capacity remains an explicit
scenario setting. Occupancy fields in these observations do not establish usable
background passenger demand. Annual microtransit demand comes from a different
year, so using its weekday patterns with February 2025 buses creates a scenario,
not a simultaneous historical demand-and-supply replay.

## Native integration validation

The bounded native check used February 18, 2025, **06:00–10:00 America/Chicago**,
20 six-seat taxis, simulation/demand seed 42, demand multiplier 1, a 1.5 planned
detour limit, and a 60-second transfer buffer. This window has no timetable
fallback. The whole run took **315.094 wall seconds**, including simulator
startup and deployment. It is an integration check, not a full-week comparison.

All **188 uploaded GPS service segments completed** on their **40 stable source
vehicle identities**. Across 580 snapshots there were 17,856 active-position
checks; the maximum difference between the queried native position and bounded
source interpolation was **0.01342 m**. All **37 native bus pickups and 37 bus
dropoffs** matched the selected `observedRunId`, source vehicle, route, stop
zones, boarding interval, and exact alighting tick. Eight original journeys
were still incomplete at the horizon; completed bus legs alone do not count as
completed passenger journeys. Of 86 generated passengers, 78 had reached their
final destination, including 33 completed three-leg intermodal requests.

Observed buses stayed off traffic lanes and returned null battery and energy
measurements. Their motion is exogenous; this check does not establish a bus
energy model or a response to simulated congestion. All 20 microtransit taxis
reported the explicit `park_when_unassigned` policy. The native parking probe
separately checks 1,000 real road phases with zero movement/energy and advancing
vacant time, while preserving pickups, charging, and unfinished relocation.

The saved endpoint mileage audit finds **zero completed cruising legs** and
11 taxis parked with zero speed, no passengers, and no assignments. Their
distance counters reconcile with finished-trip logs to numerical precision.
Across the full fleet, native counters report 1,534.6455 miles versus
1,495.3604 miles in completed-trip logs. The 39.2851-mile residual belongs to
movement not flushed into those logs at the cutoff; the simulator's
`UnfinishedTripLog` is empty. It remains explicitly **unclassified**, so this
audit does not claim that all-run cruising mileage is proven zero. The native
parking-policy regression and this endpoint observation are separate evidence.

The portable summary is `baseline_data/bus_gps/native_validation.json`. It
retains the exact live run's runtime fingerprint and orchestration/source
hashes, artifact hashes, and a separately labeled later native probe. The live
run used patch `d5ef6f86846b0b855ac5a6b21e04493b3bfa9b3bfc665ec68cb7a44bb2e90422`.
The final native patch
`e498f8580b6e92db4fc97a256430dec9249719e3542f36ccd149f0b0f14ebde8` adds an
explicit rejection of the unsupported legacy `assignRequestToBus` API on
observed buses before mutating the waiting queue. The dashboard uses run-bound
pending requests, so that API was not exercised in the live run. The later
patch passed the full native probe; no live measurements are relabeled with
its fingerprint.

The original collector and evidence are preserved under `output/`:

```powershell
python output/validate_observed_native.py
```

The collector owns and cleans one isolated simulator. Its fixed output path
must be empty before a new collection; existing trials are not overwritten.
To recheck saved evidence without launching a simulator:

```powershell
python -m demo.transit_dashboard.audit_observed_native `
  --run output/transit-observed-native-20261204-4h `
  --final-cache output/transit_microtransit/1495810c348cea53-e498f8580b6e92db `
  --taxi-audit output/transit-observed-native-20261204-4h/taxi_mileage_audit.json `
  --output demo/transit_dashboard/baseline_data/bus_gps/native_validation.json
```

The detailed directory includes `native_run_contract.json`,
`native_bus_journals.json`, `native_taxi_metrics.json`, `validation.json`, and
the usual trial configuration, journey, metric, and performance artifacts.
The read-only auditor rechecks all native bus lifecycle rows and retained pose
samples. The full position-check count is the live collector's aggregate;
only representative pose rows are retained for subsequent replay checks.
`taxi_mileage_audit.json` records the completed-log reconciliation, endpoint
parking evidence, residual limitation, and source hashes. Its original
read-only reproducer is `python -m output.audit_observed_taxi_mileage`.
