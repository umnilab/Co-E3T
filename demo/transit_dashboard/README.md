# Birmingham transit dashboard

Plan fixed transit and six-seat microtransit using the supplied Birmingham data.
The weekday study replays cleaned, timestamped vehicle observations for
**Monday–Friday, February 17–21, 2025**, in **America/Chicago** time. Monday uses
the complete February 24 GPS trace mapped back one week. Tuesday–Friday retain
their original dates. No weekend or timetable fallback enters this study.
The source collection
contains 53 observed bus IDs on 17 routes; the contemporary GTFS feed contains
18 routes and 57 ordered stop patterns. Observed runs retain their actual pattern
and direction. Selecting a route highlights it in **red** and shows its stops.
Annual microtransit demand is projected onto the selected weekdays; its source
year differs from the GPS week. Bus service costs are outside this demo.

The published `baseline_data/weekday_scenario.json` makes the weekday study and
its fitted effective-patience law the default. The dashboard reports its measured
fit errors and qualifications. The observed mapped cohort has **44.89% unserved
passengers**, counting all recorded weekday attempts, including cancellations
and no-shows. [Weekday protocol](WEEKDAY_EXPERIMENT.md) and the
[executed calibration notebook](notebooks/weekday_patience_calibration.ipynb)
explain the denominator, distribution fitting, native cancellation checks and
remaining differences between pickup lateness and passenger waiting.

The [five-seed replication guide](REPLICATE_ANALYSIS.md) documents the frozen
seeds 40–44 comparison, per-seed results, sample standard deviations and the
verification notebook. It keeps the existing seed-42 dashboard replay as a
recorded example rather than an average trajectory.

The **Baseline validation → Demand prediction** section fits a calendar model
to historical daily requests and predicts later dates. It defaults to a
365-calendar-day history window, a 28-day chronological validation period and
a seven-day forecast. See [demand prediction calibration](CALIBRATION_GUIDE.md#demand-prediction-calibration)
for the model, evaluation protocol and reproducible command. Predictions are
expected request counts; they do not automatically replace the scenario's
sampled trips or establish calibrated service performance.
The [calibration slide addendum](slides/output/demand_forecast_calibration.pptx)
covers the historical fit, later-date validation and next-week forecast.
Four demand benchmarks and six chronological test windows are now shown in the
same section, along with observed and predicted origin/destination request maps.
The integrated [calibration and scenario deck](../../output/transit_weekday_native_seeds40_44_20261207/deliverables/Transit_Calibration_and_Scenarios_20261212.pptx)
combines demand, waiting behavior, transit scheduling and the recorded policy demo.

Use the **Demand grid** layer to view requested pickup or dropoff percentages
in equal-area cells. The denominator includes all original passengers, including
unserved demand. [Recorded comparison playback](VISUALIZATION_REPLAY.md) uses
actual native positions, with a shared simulation clock and a focused passenger
example. It retains the native frame archive and exports WebM and MP4 video.

The map's **Microtransit service zones** checkbox displays bounded Voronoi cells
around the microtransit demand-zone centers. It starts off and adds no center
dots. These conceptual catchments use projected straight-line distance, clipped
to the network extent; they are not road-travel catchments or native/administrative
boundaries and do not change dispatch or demand. The polygons remain behind roads,
vehicles, and the red selected route. `/api/service_zones` supplies cached display
geometry and rebuilds it only when demand-center coordinates or the network change.

## Run

All transit-demo extensions live in [helpers](helpers/README.md), including the
demo client, native-overlay launcher, dispatch, matching, metrics and map helpers.
Both transit demos import these local helpers; shared `models/` and `utils/`
retain their repository behavior. No shared files need to be patched to run this
demo. The helper guide also explains how the relocation affects source hashes
for completed experiments.

From the repository root with Python 3.10 or newer and the repository
requirements installed. The existing local live environment can be selected
with:

```powershell
$transitPython = ".\output\metsr_live_venv\Scripts\python.exe"
```

Use `python` in place of `& $transitPython` when another configured environment
is active.

```powershell
# Inspect routes and sampled demand without a simulator.
& $transitPython -m demo.transit_dashboard --preview

# Recover stop timetables from GPS and inspect native bus schedules.
& $transitPython -m demo.transit_dashboard --preview --bus-supply recovered

# Launch a fresh METS-R simulation.
& $transitPython -m demo.transit_dashboard

# Choose annual demand parameters.
& $transitPython -m demo.transit_dashboard --preview --demand-multiplier 1.5 --simulation-seed 42

# Keep unknown GPS periods unavailable instead of filling them from GTFS.
& $transitPython -m demo.transit_dashboard --preview --gps-gap-policy unavailable

# Select the earlier physical GTFS bus runtime and historical period explicitly.
& $transitPython -m demo.transit_dashboard --preview --ignore-calibration-profile --bus-supply gtfs --service-date 2023-06-05 --days 7
```

Open **http://127.0.0.1:8090**; use `--port` for another port. Preview does not
fabricate vehicles or service outcomes. Geographic mapping requires `pyproj`
from the repository requirements. Live mode requires Docker and METS-R.

Each live launch owns a fresh METS-R container and cleans up that container on
exit. Other running simulations remain untouched. The HTTP port, inputs,
network and native extension are checked during startup. The full Birmingham
graph can take several minutes to initialize; `startup_ready_timeout` is 900
seconds in [config.json](config.json). `--attach` connects to an existing
simulator and leaves it running on exit; it must support six-seat vehicles and
the native lifecycle metrics extension.

Applying the plan also rebuilds the native road-to-zone assignments. Zone
creation is sent once and can wait up to five minutes for its response. If an
older dashboard reports only `addZone`, stop it and relaunch the command above
to start a fresh simulator before applying again: the earlier timeout may have
already created zones, so refreshing the browser cannot repair that run.

The dashboard checks a promoted profile's evidence and input fingerprints before
claiming calibrated settings. Missing or mismatched proof produces pending or
unvalidated status. Source targets alone do not establish that a native run has
calibrated; the workflow below requires measured trials and independent checks.

## Observed bus supply and missing observations

The portable [GPS analysis](BUS_GPS_ANALYSIS.md) documents source hashes,
timestamp interpretation, stale/duplicate filtering, trip and ordered-stop
matching, inferred arrival/dwell uncertainty, fleet activity, and rebuild commands.
The prepared bundle under `baseline_data/bus_gps/` works without the original
drive. `--bus-gps-path PATH` selects another prepared bundle.

The default `--bus-supply auto` selects observed supply for dates covered by the
bundle, including the automatic start date. An explicit historical date outside
that range uses the legacy GTFS runtime. `--bus-supply observed` requires observed
coverage; `--bus-supply gtfs` explicitly selects the physical timetable runtime.
The selected mode and gap policy are recorded in experiment results.

For the older seven-day February 18–24 study, **February 23 has no GPS observations,
but its GTFS exception calendar declares service.** With the weekday profile
disabled, `--gps-gap-policy timetable` adds clearly labeled modeled
GTFS runs for that unknown day. They are not observed trips. Fallback resources
are assigned from source GTFS blocks, with overlapping block runs split into
separate modeled vehicles; these identities and counts are not an observed fleet
inventory. `--gps-gap-policy unavailable` leaves the day without usable bus
connections. No missing stops or long within-run GPS gaps are filled with
invented observed arrivals.

Observed bus positions follow projected GPS traces, with bounded interpolation,
and boarding/dropoff are processed by the native simulator at supported stop
events. Stops are mapped to the native road network for microtransit access.
Bus movement is **exogenous replay**: taxis do not delay the buses, and bus energy,
charging, and physical road traffic interactions are not modeled. Capacity is an
explicit simulation assumption, not an inference from the vehicle inventory.
Inferred stationary dwell is not verified door-open time. The dashboard's energy,
mileage, deadhead, and vacant-time metrics still measure the native microtransit
fleet. Neither the GPS reconstruction nor a comparison establishes calibration.

Historical calibration and comparison artifacts below retain their original
physical GTFS bus runtime and dates. They are not results for observed replay.

The fixed replay topology is read-only. The map shows one longest pattern per
route; all supported patterns remain available for service. Routine browser
responses contain geometry and counts, while **Export experiment** includes
full stop timetables and a reference/hash for the separate GPS bundle. Reproduce
replay with that bundle and the CLI period options, rather than importing the
export as an editable `--scenario`.

Six-seat microtransit parks when unassigned. It can still travel empty to a
pickup, an assigned relocation, or charging. The historical comparison's
[mileage audit](baseline_data/comparison/historical_gtfs_2023_week/mileage_breakdown.json) found zero
cruising in both strategies: pickup mileage increased from 6,711.63 to 7,499.67
miles while occupied mileage decreased from 4,279.97 to 3,289.47 miles. First-mile
travel remains incurred when a later connection fails. The dashboard shows
this decomposition separately from the new GPS-supply scenario.

Rebuild that audit from the original logged runs:

```powershell
& $transitPython -m demo.transit_dashboard.analyze_vehicle_mileage `
  --comparison output/transit-comparison-week-20261204 `
  --output demo/transit_dashboard/baseline_data/comparison/historical_gtfs_2023_week/mileage_breakdown.json
```

## Calibrate and collect results

For the current Monday–Friday study, use the [weekday protocol](WEEKDAY_EXPERIMENT.md)
and [executed notebook](notebooks/weekday_patience_calibration.ipynb). The selected
reference uses 18 initial taxis and a lognormal cumulative waiting budget with
median 20 minutes and log-space sigma 3. Training passes the declared passenger
service and waiting-proxy checks. The April–June retrospective service gap is
3.63 percentage points against a 3-point tolerance, so the dashboard labels this
a **fit with remaining mismatch**. The same frozen law and original-party draws
apply to both policies. [Current comparison](baseline_data/comparison/README.md)
contains the measured results and audit links.

### Historical fixed-threshold study

The [earlier calibration proposal](CALIBRATION_GUIDE.md) and the workflow below
describe the previous demand cohort and physical GTFS bus runtime. Their results,
thresholds and promotion rules remain available for historical inspection.

Use the [experiment protocol](EXPERIMENT_PROTOCOL.md) for reproducible commands,
fixed acceptance checks, training selection, evidence reuse and artifact details.
**That bounded search ended without a passing calibration.** All six
corrected-runtime candidates failed waiting-distribution fit. The best diagnostic
is **17 vehicles with zero lookahead**: 160/160 completed requests, but W1
382.706 seconds exceeds the 180-second limit. The final 17/600 and 18/1,200
follow-up also failed (W1 1,358.498 and 1,157.217 seconds); both passed service
rate and all picked-up passengers completed. No more trials were run, seeds
43 and 44 were not used, and no profile was promoted. The protocol links the
measured evidence and unchanged acceptance rules.
Those six trials describe the earlier pooled demand generator and bus runtime.
The weekday study above replaces that pooled demand and bus runtime and reports
its own observed denominator, native trials and remaining fit errors.
The portable [six-trial summary](baseline_data/calibration/run_summary.json)
contains recomputed evaluations, all seven performance metrics and provenance.

Acceptance requires exact empirical **Wasserstein-1 waiting distance ≤ 180
seconds** and absolute **request-service-rate difference ≤ 0.05** in training
and every held-out run. The exact maximum CDF gap is diagnostic only. The
[source targets](baseline_data/calibration/README.md) preserve zeros and long
tails. The waiting reference is **nonnegative pickup lateness**, a declared
proxy for simulated generation-to-pickup waiting. The service reference is
**completed / (completed + explicit Denial)** using request attempts; other
cancellation codes and no-shows are excluded. It is not a population-wide
service-rate estimate.

The separate calibration demand model includes 45,526 completed and 961 denied
mapped requests, giving a 97.932755% source reference rate. Its mean is
157.050676 requests/day and CV 0.439444 across 296 source-present dates. Missing
source dates are not zero-demand observations. Pooled annual sampling and
sparse weekend coverage remain assumptions, as described below.

Dispatch uses `oldest_request_nearest_available`: longest native wait first,
request-ID ties, then the nearest available taxi by current projected
straight-line distance, with taxi-ID ties. Initial placement uses annual origin
demand weights. `--reservation-lookahead-seconds H` optionally allows physical
empty repositioning for reservations assumed known H seconds ahead. A taxi
holds at most one future reservation and remains withheld until desired time;
expiry returns it to ordinary native availability and dispatch. Passenger
injection and waiting clocks are unchanged. The protocol explains native timing,
charging, audit counters and the source basis for this assumption.

`--collect-only` exports observations without promotion; `--preview` has no
native service evidence. `--reuse-training METRICS_JSON` can reuse a completed,
exactly matching training trial while validation runs fresh. It checks source,
runtime, operating parameters, seed, period and completed native observations
before any trial, and records the import explicitly.

Only passing training plus all required validation can promote a profile.
Startup verifies that proof before loading its calibration model and fitted
settings. Explicit CLI settings take precedence. Changed controls, routes or
periods are shown as an unvalidated scenario using a calibrated reference.
A one-day profile does not validate the usual seven-day dashboard period;
run the dashboard with `--days 1` to inspect the fitted period, or collect
separate seven-day evidence. Each dashboard run is a new realization.
Use `--calibrated-profile PATH` for another proof or
`--ignore-calibration-profile` for the ordinary annual baseline.

To inspect the **best unvalidated diagnostic setting** with the same
completed-plus-Denial demand population, select that model explicitly:

```powershell
& $transitPython -m demo.transit_dashboard `
  --annual-model demo/transit_dashboard/baseline_data/paratransit_process/calibration_demand_model.json `
  --ignore-calibration-profile --bus-supply gtfs --service-date 2023-06-05 --start-time 00:00:00 --days 1 `
  --taxi-count 17 --max-wait-seconds 5400 --dispatch-interval-seconds 30 `
  --reservation-lookahead-seconds 0 --demand-seed 42 --demand-multiplier 1 --simulation-seed 42
```

`--annual-model PATH` takes precedence over ordinary and profile-selected model
paths. It does not create calibration evidence. If its input fingerprint differs
from a loaded proof, fitted settings are rejected and the explicitly selected
model remains in use. `--ignore-calibration-profile` skips fitted settings while
preserving an explicit model. Without either override, defaults are unchanged.

## Performance metrics and downloads

Mileage, deadhead, vacant time and energy cover only the microtransit taxis
created by the dashboard; fixed-bus costs and unrelated vehicles are excluded.
For the annual-demand scenarios, passenger cards count original journeys through
final native dropoff, including bus transfers when applicable. Measurements use
native movement and passenger lifecycle counters; preview and unavailable native
measurements display as unavailable.

| Metric / JSON field | Unit | Definition |
| --- | --- | --- |
| Total vehicle mileage / `total_vehicle_mileage_miles` | miles | Physical movement along roads and connectors, including occupied and empty movement. |
| Served passengers / `served_passengers` | passengers | Passengers who reached their destination and completed native dropoff. |
| Service rate / `service_rate_percent` | percent | 100 × original passengers reaching their final destination / original generated passengers to date. Calibration separately uses completed requests / generated requests. |
| Average passenger wait / `average_waiting_time_seconds` | seconds in JSON; minutes on screen | Passenger-weighted sum of waits before every leg pickup for completed original journeys, including transfer buffers and controller delay. |
| Deadhead mileage / `total_deadhead_mileage_miles` | miles | Movement with no passenger physically on board. Matched reservations alone do not make a vehicle occupied. This is empty-running mileage. |
| Total vacant time / `total_vacant_time_seconds` | vehicle-seconds in JSON; vehicle-hours on screen | Sum of time without passengers, including parked, driving-to-pickup, cruising and charging intervals. |
| Total energy / `total_energy_kwh` | kWh | Native net consumed energy since creation; regenerative recovery subtracts. Charging input is not counted as consumed energy. |

The raw `microtransit` result retains taxi-leg counts and generation-to-pickup
waiting samples, including rides still on board. The `journeys` result supplies
the original-passenger cards and paired comparison; do not sum its feeder legs
as separate served passengers. Legacy inputs without journey tracking retain
the raw taxi-metric definition.

Use the dashboard download links or these local endpoints:

| Endpoint | Export |
| --- | --- |
| `/api/results` | Metrics JSON, picked-up request journal and calibration status. |
| `/api/requests.csv` | The picked-up request journal described above. |
| `/api/export.csv` | Full metric history as CSV. |
| `/api/export` | Complete experiment JSON with plan, generated demand, history and results. |
| `/api/calibration` | Source/demand checks and calibration report. |
| `/api/demand_forecast` | Historical training coverage, later-day predictions and chronological validation against a weekday-average baseline. Optional query parameters: `forecast_start`, `history_days`, `horizon_days`, `validation_days`. |
| `/api/demand_forecast/od` | Published June 2023 spatial validation: observed O/D cells and predictions allocated from earlier weekday shares. `/api/demand_forecast/od.png` serves its map. |
| `/api/bus_observations` | GPS cleaning, coverage, observed IDs and half-hour fleet counts. |
| `/api/mileage_audit` | Historical paired-run mileage decomposition. |
| `/api/bus_analysis` | Reproducible GPS analysis documentation. |

For example, while the dashboard is running:

```powershell
Invoke-WebRequest http://127.0.0.1:8090/api/results -OutFile output/transit-results.json
Invoke-WebRequest http://127.0.0.1:8090/api/requests.csv -OutFile output/transit-requests.csv
```

## Annual demand model

Demand uses the original Ecolane workbook for **July 1, 2022–June 30, 2023**.
The ordinary baseline below uses completed requests. A verified promoted profile
or an explicit `--annual-model` can select the separate completed-plus-Denial
calibration model described above.

| Annual input | Count |
| --- | ---: |
| Source records | 121,281 |
| Completed requests | 63,841 |
| Cancellations / no-shows excluded | 54,121 / 3,319 |
| Requests retained after capacity/network filters | 45,526 |
| Retained source passengers | 46,633 |
| Source-present dates used for daily moments | 296 |
| Dates without source records | 69 |

The portable model aggregates joint origin, destination, 15-minute pickup-time
bin and party-size frequencies. Sampling whole groups preserves their
association. Timestamps are sampled uniformly inside each selected time bin.
The annual model contains no names, addresses, original request IDs or run IDs.

Native demand diffusion is disabled for this demo: each mapped OD zone uses its
closest eligible departure or arrival road instead of a randomly selected
neighboring road. Dispatch distances use the mapped origin position; actual
pickup and dropoff occur at the native road endpoints.

The annual demand panel controls:

- **Base mean requests/day:** expected full-day volume before scaling, 0–5,000.
  This is the equally weighted average of the seven weekday means, calculated
  after road mapping and six-seat capacity filters. Changing it scales every
  weekday mean proportionally. The ordinary baseline defaults to **125.058**
  requests/day averaged across Monday–Sunday.
- **Demand multiplier:** slider from 0× to 3× in 0.05 increments. Effective
  mean = base mean × multiplier, capped by validation at 5,000 requests/day.
  It preserves the weekday and time-of-day profiles and relative variability.
- **Within-weekday variability (CV):** root-mean-square of the seven weekday
  standard deviations divided by the seven-day mean. It excludes differences
  between weekday means. The empirical default reproduces the observed weekday
  standard deviations; changing CV scales them together. CV zero retains
  weekday volume differences while removing random daily-intensity variation.
  The ordinary baseline default is **0.268738**.
- **Demand sampling seed:** integer 0–4,294,967,295, default 42.

Daily volume uses that weekday's mean and standard deviation in a mean-preserving
lognormal draw, followed by unbiased integer rounding. CV zero gives a fixed
integer count for each weekday; fractional means still require
stochastic rounding. A sampled week need not exactly match the configured
mean/CV. The same parameters and seed reproduce its events independently of
stepping or pauses. Samples above 200,000 requests are rejected, not truncated.

Daily volume and trip sampling use separate seeded streams for each calendar
date. At a fixed demand seed and CV, increasing the multiplier retains each
day's existing sampled trips and adds trips; it cannot reduce that day's count.
Changing the window preserves the same events on overlapping dates. Use several
demand seeds to measure uncertainty. The `annual_weekday_v2` generator intentionally
changes samples from the earlier pooled model; exports record its version.

The slider previews the expected daily volume; choose **Generate demand** to
replace the sampled events before applying the plan. Regeneration is atomic and
controls lock after deployment. The weekday table shows the expected mean and
standard deviation together with source coverage; generated totals remain
modeled scenario inputs, not historical observations for the selected dates.
At the defaults and seed 42, June 5–11 generates **825 requests / 846 passengers**:
154, 150, 178, 181, 162, 0 and 0 requests by day. The sampled weekend zeros do not
establish that true weekend demand was zero.

Each weekday samples its own joint origin/destination, 15-minute time bin and
party-size distribution. Annual weekend evidence is sparse: each weekend day
type has completed trips on only one date, so its small fitted volume and trip
profile carry an explicit warning. Missing historical dates are excluded from
that weekday's denominator; source-present dates with no retained eligible
requests remain zero. A weekday with no source-present dates uses an audited
pooled fallback. Partial days retain events inside the chosen window only.

The **Simulation seed** text box and **Set seed** button control the native
simulator independently of demand sampling. Enter an integer from 0 to
2,147,483,647 before applying the plan. A live dashboard-owned session prepares
a fresh simulator for a changed seed; deployment then locks it. An attached
simulator's seed is fixed by its original launch. Changing demand sampling
does not silently change the native simulation seed.

Filters exclude 147 parties above six seats, 18,142 unmappable requests and 26
same-zone requests. Some very large source parties suggest administrative
aggregates, but their meaning is unverified; counts are never truncated or
substituted. See the [data audit](baseline_data/DATA_AUDIT.md).

## Routes and microtransit

The default observed replay retains all supported service patterns and displays
one longest pattern per route. GPS stop-event timings and source vehicle IDs
drive actual service; the map selection does not remove the other patterns.

In the historical 2023 GTFS mode, each route's pattern maximizes distinct stops, then total stop occurrences;
stop IDs break remaining ties. The 18 patterns contain 659 stop occurrences.
Only actual dated GTFS trips belonging to those patterns operate internally.
This is the requested representative-route plan, not the entire agency
schedule; some longest variants have few dated trips. Unsupported calendar
windows are rejected.

For that historical physical-bus mode, imported stop order and per-stop times remain paired internally. Timetables
are queued before buses depart holding routes. Startup positioning and vehicle
availability can delay achieved departures. No observed bus passenger OD table
is supplied, so fixed-route passenger demand is not invented.

Microtransit uses the taxi request, dispatch, movement and completion APIs,
with **six passenger seats per vehicle**. Its initial fleet of 20 is a scenario
assumption, adjustable before deployment. Dispatch assigns each pending party
using the oldest-request/nearest-available rule described above. If native
positions remain unavailable after a fresh query, a warned fallback prefers a
vehicle in the origin zone, then the lower vehicle ID. Six seats constrain party size; this change does
not add a shared-ride insertion optimizer.

The upstream simulator hard-codes four taxi seats. For live launches,
[microtransit_runtime.py](microtransit_runtime.py) compiles an isolated extension
from the selected image in a disposable container and tests the native capacity
methods. Verified classes are mounted read-only into the new demo container.
The original image and other running simulations remain unchanged. Ordinary
API callers still default to four seats; the demos explicitly request six.

The compiler uses Java tools already in the image. Cache entries under ignored
`output/transit_microtransit` are keyed by image identity and patch hash. The
image digest is pinned to match its compiled classes. Unsupported source changes
fail during extension preparation. Deployment checks the native capability and
creation responses before claiming six-seat operation. The extension is also
used by [transit_cosim](../transit_cosim/README.md).

## Portable data and operation

Required runtime inputs are in [baseline_data](baseline_data/README.md); no
external drive or OneDrive connection is needed. Source precedence is
`--transit-data`, `TRANSIT_DATA_DIR`, then the bundled folder. Invalid explicit
overrides fail visibly. Annual mode needs the GTFS ZIP and annual model JSON;
the older CSVs remain for optional replay compatibility only.

Bundled road and charging assets are verified and expanded into the ignored
Birmingham data directory. Endpoints must be within 500 m of an eligible road
in the connected component. The network does not cover all annual demand.
The supplied charger-at-bus-stop layout is a modeling assumption, not observed
infrastructure; finite batteries and charging can affect operations.

Apply the plan, then advance or **Run to period end**. Weekly default UI steps
are one hour in preview and five minutes live; event timing and the 30-second
dispatch cadence are preserved. The horizon stops the run. Unfinished trips
remain unfinished.

The map polls completed native snapshots while an advance is running, instead
of waiting for the whole five-minute batch. Polling does not advance simulation
time or invent intermediate movement; positions update at the dispatch/snapshot
cadence. A midnight start can show parked taxis until morning demand begins.
Scheduled buses reserve future runs and retain their exact departure ticks,
including runs following long overnight gaps.

Enable **Microtransit service zones** above the map to show a separate Voronoi
layer for the 999 mapped microtransit demand-zone centers. It defaults off and
draws below roads, selected routes, stop markers and vehicles; it adds no center
dots. Cells use straight-line distance in projected meters and are clipped to
the network's rectangular extent. They are visual demand catchments, not road
travel-time areas, capacity assignments or administrative service boundaries.
The layer does not change simulation zones or routing. Geometry is cached and
available from `/api/service_zones`; changing the mapped centers invalidates it.

The [native movement check](../../output/weekday-vehicle-progress-verification.json)
deployed all 18 routes with the seven-day horizon, then ran 06:00–07:00. It
observed 51 intermediate completed map frames, movement by 19 buses and both
taxis assigned requests, and progress response times below 0.22 seconds. This
is a one-hour functional check, not a full-week experiment or calibration.
The [demand control check](../../output/weekday-demand-http-verification.json)
verifies the weekday statistics, CV-zero behavior and multiplier through HTTP.

Exports distinguish annual training evidence from sampled inputs. Daily/hourly
checks compare due and injected requests; they do not compare a generated week
with historical counts or establish calibrated service behavior. Experiment JSON
contains settings, sampled events, plan and full history. Native calibration
and result collection use the commands and artifacts described above.

Advanced compatibility options remain: `--scenario` for a saved plan, `--demand`
for event/uniform inputs, and `--synthetic` for the old illustrative starter.
A custom demand file clears the annual-model label. These options have no raw
demand editor in the dashboard.
# Annual observations and reneging notebook

The dashboard now displays portable **full-source** Ecolane observations for
July 2022–June 2023: outcome counts, weekday demand, distinct vehicle IDs, daily
recorded supply, and a pickup-lateness distribution. These are separate from
the geographically mapped, six-seat simulation population. Stop markers and
labels on the map follow the selected route; hidden stops cannot intercept clicks.

The source contains 121,281 request records: 63,841 completed, 54,121 canceled,
and 3,319 no-show. There are 48 distinct Vehicle IDs in completed records;
daily counts average 19.0 and peak at 31 over 261 days with completed trips.
Vehicle IDs are counted directly, rather than inferred from Run IDs. They do
not measure simultaneous availability, shifts, vehicle capacity, or owned fleet.
Only aggregate counts are bundled, with no original identifiers.

Open [`notebooks/reneging_calibration.ipynb`](notebooks/reneging_calibration.ipynb)
for the executed source audit, plots, censored likelihood, chronological holdout,
100 service-date bootstrap replicates, and event-definition sensitivity. The
notebook fits an **exploratory cancellation-time proxy**, not a verified behavioral
reneging law. Requested/planned pickup is not observed passenger-ready time, and
Cancel Time is not verified abandonment time. Of 152 post-start Late Cancel
records, one is excluded because vehicle arrival was already recorded, leaving
151 candidate events. Completed pickups censor patience; no-shows, denials,
administrative corrections, and pre-start cancellations are not abandonment events.

The selected Weibull proxy has shape about 1.359 and scale about 1,708 minutes;
its probability by 30 minutes is about 0.41%. **Do not interpret the scale as
validated mean patience or extrapolate the tail.** The exponential comparator
performs marginally better on held-out likelihood, and a broader cancellation
definition increases the 30-minute estimate to about 1.18%. The notebook explains
these limitations. The proxy is not applied to the simulator and does not change
the baseline's simulation-calibration status or its existing waiting limit.

Run from the repository root (PowerShell; use an equivalent Python environment
on other systems):

```powershell
.\output\metsr_live_venv\Scripts\python.exe -m pip install -r demo/transit_dashboard/notebooks/requirements.txt
.\output\metsr_live_venv\Scripts\python.exe -m demo.transit_dashboard.prepare_observations 'D:\OneDrive\OneDrive - purdue.edu\1_Project\Co-E3T\Transit_data'
.\output\metsr_live_venv\Scripts\python.exe -m demo.transit_dashboard.reneging --bootstrap 100 --seed 42
.\output\metsr_live_venv\Scripts\python.exe -m demo.transit_dashboard.notebooks.execute
```

Source preparation is optional unless refreshing the original workbook. The
notebook and dashboard otherwise use `baseline_data/observations/` and work
without the original drive. The notebook execution helper uses this Python and
temporary local kernel settings without installing a global Jupyter kernel.
Optional analysis dependencies are not imported by the dashboard server.

Collect `summary.json` (annual aggregates), `reneging_cohort.json` (anonymous
date/time/outcome frequencies), `reneging_fit.json` (parameters, uncertainty,
holdout, and sensitivity), and the executed notebook. Download the dashboard
view through `/api/observations` and the notebook through `/api/reneging.ipynb`.
The source workbook hash binds the cohort, fit, and displayed summary; mismatched
source hashes are rejected. All source reads are non-mutating.
# Door-to-door versus microtransit–bus–microtransit comparison

The service-strategy selector uses the same generated original requests for both
scenarios. `Door to door` serves each request with a six-seat taxi. `Intermodal`
finds an ordered boarding/alighting pair on one bus line, then uses a
taxi for each feeder leg. The new dashboard/CLI default uses an **elastic feeder
pool** in addition to the initial taxi pool. The feeder pool starts empty. An
available feeder is reused for an access, egress or transfer-recovery request;
reuse chooses the closest current projected vehicle position **within 5 miles
of pickup**, including the boundary. The radius uses straight-line distance in
the projected map coordinates from the vehicle's actual current position,
not its birth stop or a road-route distance. If no available feeder is within
that radius, including when idle feeders are farther away,
a six-seat feeder is created at the fixed-transit stop with the shortest current
native pickup-route distance to that leg's pickup location. This search considers
all supported bus stops and uses native road/connectors, not straight-line
distance. Native departure eligibility excludes mapped stop roads where a taxi
cannot enter a usable lane; exports retain the excluded stops and reasons.
A pickup already at a fixed bus stop creates its feeder there when its mapped
road is eligible; otherwise the nearest eligible bus-stop spawn is selected.
Native creation uses the mapped stop zone's departure-road start; exports retain
the selected stop, native route and actual spawn coordinates for inspection.
Dynamic pickup/departure mappings require roads that a taxi can both approach
and leave, with a usable lane for the native 5.5 m vehicle. This prevents a
source-only road from being accepted as a pickup and silently remapped near its
far end during dispatch. The same mapping rule applies to both scenarios.
After dropoff, the feeder parks and stays available for later feeder
requests. There is no fixed upper limit on this pool. The initial reusable pool
continues to handle direct requests and initial door-to-door fallbacks.
Set `--feeder-reuse-radius-miles` (0–100, default 5) to change the spatial reuse
radius; 0 permits only a feeder at the pickup location. This radius governs
reuse only: new-stop selection still uses native pickup-route distance. Existing
feeders outside the radius stay parked/available for other requests. The explicit
value `unlimited` (or `none`) reproduces the earlier unrestricted reuse policy.
Recorded reactive runs lacking this field retain that historical unlimited
meaning; the radius does not apply to `--feeder-fleet-policy shared`.

This changes the supply assumption as well as the trip pattern. Both scenarios
start with the same initial pool, but connecting service can add vehicles.
Reports therefore distinguish the initial pool, additional feeders created,
total distinct taxis, active taxis, and peak concurrent taxis. An improvement
with reactive feeders is not an equal-fleet routing comparison. Mileage, vacant
time and energy include the additional feeders, including their parked time;
creation does not count fictitious depot travel before their modeled birth.

Use `--feeder-fleet-policy shared` to retain the historical policy where access,
egress, direct and recovery trips compete for the same fixed pool. Saved runs
without this field remain interpreted as `shared`; historical result files are
unchanged and do not describe the new reactive policy.

Initial connection selection minimizes **access plus egress
road distance** among pairs satisfying the distance conditions below. It does
not screen predicted feeder arrival against departure times or favor an earlier
departure to break a distance tie. The selected line must support both stops in
the correct order; a line merely passing near both endpoints is insufficient.
The default detour threshold is **1.5 times direct road distance**:

`(access road distance + along-line bus distance + egress road distance) / direct road distance <= 1.5`

A second condition controls the allowed **microtransit feeder distance**:

`access road distance + egress road distance < α × direct microtransit road distance`

Set **Feeder distance ratio (α)** in the dashboard before deploying the fleet.
The default is **0.5**, requiring the two feeders together to be strictly shorter
than half the direct distance. The slider ranges from 0 to 1; **1.0 reproduces the
previous feeder-distance saving threshold**, and 0 leaves no qualifying bus
connections. The separate total-path detour default remains 1.5.
Both the dashboard launcher and paired runner accept `--feeder-distance-ratio`.

Fixed-route bus mileage is excluded from this saving calculation. Both conditions
must hold, and the margin below `α × direct distance` must exceed floating-point
tolerance. Alpha, its feeder-distance budget, the actual planned feeder ratio,
and the saved meters and fraction are recorded per original request and retained when the connection
is rechecked after access. Pickup deadhead, charging, recovery trips and actual
taxi routing are measured in the final fleet totals; the planned feeder saving
does not guarantee a reduction in total fleet mileage.

The threshold is adjustable. This is a planned distance ratio, not a travel-time
guarantee. For initial selection with observed supply, the geometric reference
is the shortest supported run-trace distance for that ordered stop pair, without
an initial departure-time filter. After the first mile, each candidate actual
bus run must still satisfy the total-distance budget using its own GPS polyline
between supported boarding and alighting events. The planner retains sparse
stop visits and never treats a missing visit as a usable connection. GPS noise,
short-gap interpolation, and taxi routing can still change realized detour.
Labeled timetable fallback uses its published GTFS shape distance.
For physical GTFS buses, distance follows supplied directed route links when
present, otherwise shortest directed paths between successive ordered stops.
That native runtime can choose paths by travel time rather than minimum distance.
Neither mode guarantees a cap on realized passenger detour. Planning distances
are not a measured per-journey traveled-distance target.
Road lengths include partial first/last roads. Backward movement on a one-way
road needs an actual directed return path. The planner does not use a nearest-K
shortcut that could silently discard a feasible stop pair. SciPy sparse routing
accelerates the full 128,564-road graph; `pip install -r requirements.txt` includes
this dependency. A bounded 64-tree cache avoids retaining a full graph tree for
every request, and adjacent bus-stop paths use an early-stopping local search.

After actual first-mile completion and the transfer buffer, the passenger waits
for the next qualifying run on the **same selected line and ordered stop pair**.
The default has **no bus-wait timeout**; the former 30-minute cap no longer
applies. A later run still needs supported visits to both stops and must satisfy
the distance budget. Real service availability and the finite study horizon
remain constraints. If no qualifying stop pair exists initially, the passenger
uses a direct taxi. If no qualifying run remains before the horizon after access,
a recovery taxi takes the passenger from the actual transfer stop to the
destination. Native pickup/dropoff journals advance each stage; a prediction
does not complete a passenger leg. All fallback counts are reported.

New configurations record `connection_selection="distance_only"` and
`max_bus_wait_seconds=null`. The optional legacy CLI selection
`--connection-selection timetable_feasible` and a finite
`--max-bus-wait-seconds` preserve the earlier behavior for reproduction. The
dashboard keeps explicitly launched legacy settings and labels their policy.
Saved comparisons lacking a selection field retain the historical
timetable-feasible interpretation and their recorded wait cap. In particular,
the published alpha-0.5 week used the earlier policy; it is not evidence for this
new distance-only, unlimited-bus-wait policy.

Run a measured paired comparison from the repository root:

```powershell
.\output\metsr_live_venv\Scripts\python.exe -m demo.transit_dashboard.compare `
  --days 7 --taxi-count 20 --seed 42 --detour-ratio 1.5 `
  --feeder-distance-ratio 0.75 --feeder-fleet-policy reactive_bus_stop `
  --feeder-reuse-radius-miles 5 `
  --output output/transit-comparison-week-alpha075-reactive-radius5
```

For a shorter native verification, replace `--days 7` with
`--duration-hours 4 --start-time 06:00:00`. Other controls include
`--demand-seed`, `--demand-multiplier`, `--dispatch-interval-seconds`,
`--max-wait-seconds`, `--max-bus-wait-seconds`, `--transfer-buffer-seconds`,
`--feeder-fleet-policy`, `--feeder-reuse-radius-miles`, and `--access-speed-mps`. The same context, original OD/time/passenger records,
initial pool size and placement, timetable, simulator/demand seeds, and control cadence
are used for both fresh isolated native runs. No preview outcome is accepted.
`--taxi-count 20` means 20 initial reusable taxis in each scenario; reactive
connecting service can create additional feeders and retain them. To reproduce
the archived alpha-0.75 shared-pool policy, use `--feeder-fleet-policy shared`
and a fresh output directory. Matching historical behavior also requires its
recorded implementation/native fingerprints; changing only the flag does not
make an old run resumable after code changes.
The comparison defaults to the observed GPS week and labeled timetable gap
fallback. Use `--gps-gap-policy unavailable` for observed-only supply, or
`--bus-supply gtfs --service-date 2023-06-05` to select the earlier physical
GTFS scenario. Reports include the effective bus mode, gap policy and timezone;
saved older reports without these fields are explicitly interpreted as the
historical `gtfs_native` mode. Replay bus energy and charging are unmodeled.

The taxi `--max-wait-seconds` setting controls abandonment from the native
pending queue. Once a taxi is assigned, the request leaves that queue; travel
to pickup can therefore make the actual passenger wait exceed this setting.
It is not a guaranteed pickup-time cap or a calibrated reneging function.
The paired runs retain identical queue settings and report actual pickup waits.

Result collection:

- `baseline/` and `intermodal/`: original native trial configuration, metrics,
  per-journey lifecycle records, request samples, and history.
- Each run also exports final native bus/taxi journals and a compact observed-run
  contract with exact stop ticks, source bus IDs and trajectory hashes.
- `vehicle_lifecycle.json`: initial/reactive cohort, creation tick, optional
  retirement tick, spatial reuse radius, and distinct/concurrent fleet counts. Final taxi journals
  include every created taxi; terminal rows remain available for audit even if
  an explicitly retired taxi leaves the native active query set. The current
  reactive policy parks and reuses its feeders instead of retiring them.
- `comparison.json`: portable aggregate report for loading in the dashboard.
- `comparison.csv`: metric values, intermodal-minus-baseline differences, units,
  and percentage changes (undefined for a zero baseline).

Only original passengers reaching their final destination count as served.
Waiting time sums all pre-pickup waits for completed journeys, including transfer
buffers and controller delay. The report includes end-to-end journey time,
planned/realized bus use, direct fallbacks, recovery taxis, abandoned and incomplete
journeys, in addition to the seven requested metrics. Mileage, deadhead, vacant
time and energy remain **microtransit-fleet-only**; fixed buses run the same
timetable in both cases and their service costs are excluded.
There is no observed fixed-route passenger OD input, so buses have no background
passenger demand in either scenario. Their available capacity therefore does not
represent competition from existing bus riders. Matching simulator seeds makes
runs reproducible, but the different leg sequences can consume random draws in
different orders; this is not a guarantee of identical vehicle trajectories.

Both runs must reach the same finite horizon. There is no automatic clearance
period: incomplete passengers remain in the service-rate denominator. Read
waiting/journey-time changes alongside service rate, because averages condition
on completed journeys. One paired seed is not statistical evidence of superiority
and does not establish calibration.

Existing output directories are not overwritten. `--resume` can reuse completed
trials only when source/native fingerprints and all requested settings match;
incomplete or mismatched trials require a fresh directory. The comparison checks
the original demand digest and rejects mismatched initial pools, seeds, periods, control
settings, sources, or native runtimes before calculating differences. Fingerprints
include the observed GPS bundle, its analysis code, the supply mode and gap policy,
the reactive-stop selector and native-routing bounds, and the complete native patch set. Old evidence cannot silently resume under the
new bus runtime.

## Performance diagnosis and measurements

The small fleet still runs on the full Birmingham network: approximately
290,768 connector roads and 56,894 intersections. Initial graph construction and
partitioning therefore take minutes independently of fleet size. During stepping,
the measured overhead included worker synchronization on empty roads, unnecessary
public-demand OD/cache work when all requests were injected externally, repeated
large zone responses, and copying map/history state. The browser also imposed a
250 ms pause after every advance, adding about 8.4 minutes to a week with
300-second advances.

The dashboard now uses **one worker with active-road stepping retained**
(`N_THREADS=1`, `N_PARTITION=8`, `MULTI_THREADING=true`,
`ACTIVE_ROAD_STEPPING=true`). Empty-road barriers and empty built-in demand work
have guarded fast paths; vehicle admissions, transfers and external requests
remain active. Zone queries request only the four counters needed by the
dashboard when the native runtime advertises support. Unused binary trajectory
output is disabled; the map and metrics still use native queries and journals.
The browser pacing delay and discarded compact-state copies were removed.

An isolated native benchmark used the full network, 1,658 deployed zones, 44 buses
and 17 six-seat taxis, a 0.2-second timestep, and 30-second controller intervals.
Each measured window covered 1,200 simulated seconds. The deployed window was
the first 20 minutes of the midnight timetable, with **zero generated requests**
and nine roads holding future bus departures:

| Measurement | Original runtime, 8 workers | Patched runtime, 1 worker |
| --- | ---: | ---: |
| Empty-network advance | 2.57 s | 0.378 s |
| Deployed advance | 17.70 s | 10.62 s |
| Native STEP calls within deployed advance | 6.83 s | 5.10 s |
| Zone-counter query calls | 4.91 s | 1.05 s |
| Response traffic | 61.6 MB | 12.3 MB |
| Initial network setup | 430.5 s | 354.9 s |

These combined changes reduced wall time by 40% and response traffic by 80% in
that measured deployed window. It is one cold midnight observation per version,
not a busy-week speed estimate or a service-quality comparison. Individual
changes were not isolated, and the patched result predates the additional Python
frame optimization below. Raw evidence is in
[`transit-performance-audit.json`](../../output/transit-performance-audit.json) and
[`transit-performance-patched-one-thread.json`](../../output/transit-performance-patched-one-thread.json).

Separately, preview profiling identified repeated whole-frame/history copying.
Published frames now retain immutable snapshots and copy only mutable inputs;
public responses still return independent data. Mean snapshot time was
42.50 ms across 4,676 snapshots in the saved 37-hour
[before sample](../../output/transit-preview-before-copy-fix.json), compared with
5.39 ms across 20,624 snapshots in the
[completed seven-day preview](../../output/intermodal-preview-http-verification.json).
The latter generated 825 requests and 459 intermodal plans. The different
windows make this a descriptive per-frame comparison. Preview has no native
vehicle service, so these numbers do not establish passenger outcomes or native
week-long speed.

The larger native extension also exceeded Windows' command-line limit when each
class had its own Docker mount. It now packages the verified class bytes into one
read-only JAR, placed before the base simulator on the classpath. Cached archives
are checked for exact entries and contents before reuse; this changes packaging,
not the native class implementations.

A portable aggregate record with settings, limitations and source hashes is
bundled at [`baseline_data/performance/summary.json`](baseline_data/performance/summary.json).
For new runs, dashboard state exposes cumulative `performance` phase timings;
native experiment folders also contain `performance.json` with RPC timing and
traffic. Nested phase timings overlap and must not be summed. Use the completed
paired native run for active-week performance and scenario outcomes.

### Historical physical-GTFS full-week timings

Both trials completed all 604,800 simulated seconds on 2026-12-04 with 20
six-seat taxis, simulation/demand seed 42, demand multiplier 1, and the same
825 original requests (846 passengers). Both used the patched runtime and the
later Python frame optimization. These active-week observations are separate
from the midnight before/after benchmark above:

| Measurement | Door-to-door baseline | Intermodal |
| --- | ---: | ---: |
| Recorded trial wall time | 3,454.94 s (57.58 min) | 2,800.06 s (46.67 min) |
| Timed simulation advances | 3,045.43 s | 2,533.34 s |
| Simulated seconds per advance wall second | 198.6 | 238.7 |
| Snapshot work | 1,782.87 s (58.54% of advance time) | 1,558.90 s (61.54%) |
| Native STEP calls | 1,059.31 s (34.78%) | 772.93 s (30.51%) |
| Dispatch work | 144.74 s (4.75%) | 102.14 s (4.03%) |
| Snapshot count | 20,676 | 20,978 |
| RPC count | 254,612 | 259,316 |
| RPC response traffic | 9.62 GB | 10.75 GB |
| Generated taxi-leg requests | 825 | 1,028 |

The intermodal run generated more taxi-leg requests and response traffic, while
its recorded wall time was lower. These are sequential observations with
different workloads: run order, cache warmth and host load were not controlled.
The differences do not establish a causal scenario speedup or a full-week
before/after optimization effect. Taxi-leg requests measure controller workload;
transfer legs are not additional original passenger journeys.

Snapshot collection remains the largest measured phase in both runs. Mean
snapshot time was 86.23 ms for the baseline and 74.31 ms for intermodal. JSON
decoding across all RPCs used 189.46 and 185.96 seconds, respectively. Socket
waiting outside STEP calls was about 1,481.58 and 1,169.79 seconds; this includes
native query generation and data transfer, so it does not isolate network
bandwidth. Repeated state/counter/journal retrieval is therefore the next area
to profile. Aggregate RPC records do not attribute traffic to individual message
types, and native scheduler phase profiling was disabled for these trials.

Evidence: baseline [metrics](../../output/transit-comparison-week-20261204/baseline/metrics.json),
[RPC profile](../../output/transit-comparison-week-20261204/baseline/performance.json),
and [configuration](../../output/transit-comparison-week-20261204/baseline/configuration.json);
intermodal [metrics](../../output/transit-comparison-week-20261204/intermodal/metrics.json),
[RPC profile](../../output/transit-comparison-week-20261204/intermodal/performance.json),
and [configuration](../../output/transit-comparison-week-20261204/intermodal/configuration.json).
Trial timers include native startup and deployment but exclude shared context
preparation, final output-file writes and container cleanup. Phase and RPC timings
overlap and must not be summed. The portable performance summary preserves exact
values and hashes for all six full-week evidence files.

## Historical trip matching notebook (alpha = 0.75)

Open the executed [historical matching notebook](notebooks/historical_matching_alpha075.ipynb)
to inspect the stop-pair algorithm and native METS-R road routes. It uses actual
completed Ecolane trips from **July 11–17, 2022**, including recorded demand on all
seven days. Of 1,376 completed source requests, **1,056 requests / 1,065 passengers**
map within 500 m of the bundled network. The source extract and mapping exclusions
are retained; no annual-profile demand is generated for this calculation.

For this same cohort, native direct-route distance totals **4,193.91 miles**.
The minimum eligible feeder routes plus direct fallbacks total **2,575.16 miles**,
a **38.60% reduction**, with **606 requests** selecting a bus connection. This is
occupied-route arithmetic: pickup/deadhead, charging, dispatch, recovery and
service failures are not simulated. The earlier fleet comparison below remains
separate and unchanged.

The notebook shows the full matching code, ranked stop pairs, every request's
selected distances, native segment paths, example route plots, and a separate
run of the production Python matcher. Native queries include full endpoint roads
and connectors and use routing-weight-optimal paths; the Python matcher uses
clipped projected geometry. The minimum is over all supported ordered stop pairs
using native returned distances, not a claim of globally shortest physical road
paths. The existing February 2025 bus geometry is held fixed against the 2022
historical OD week; this is a spatial counterfactual, not a contemporaneous replay.

Run All uses the bundled native cache and requires neither Docker nor the D: drive:

```powershell
.\output\metsr_live_venv\Scripts\python.exe -m demo.transit_dashboard.notebooks.execute `
  --notebook demo/transit_dashboard/notebooks/historical_matching_alpha075.ipynb
```

To refresh the native evidence, then independently verify it:

```powershell
.\output\metsr_live_venv\Scripts\python.exe -m demo.transit_dashboard.matching_analysis `
  --collect-native --alpha 0.75 --detour 1.5
.\output\metsr_live_venv\Scripts\python.exe -m demo.transit_dashboard.verify_matching_evidence
```

The optional [historical extractor](prepare_historical_matching_week.py) reads the
original workbook without changing it. [Per-trip results](baseline_data/matching_week/trip_comparison.csv),
[daily results](baseline_data/matching_week/daily_comparison.csv),
[source manifest](baseline_data/matching_week/source_manifest.json), and
[independent evidence audit](baseline_data/matching_week/matching_evidence_audit.json)
are saved alongside the compressed native responses. The audit verifies 9,069
native routes, 475,524 recomputed bounds and 58,479 supported ordered stop pairs.
Source identities, addresses and original trip/vehicle IDs are omitted from the
extract; worksheet row numbers permit local source verification.

## Published observed-week reactive comparison (alpha = 0.75, 5-mile reuse)

Both fresh native trials completed 168 hours with seeds 42 and identical
900 original requests / 923 passengers. Connecting selection uses distance
only, alpha 0.75, a 1.5 full-path detour cap, and no bus-wait timeout. GPS replay
includes labeled Sunday timetable fallback. Both trials use the corrected
pickup-road mapping; all 2,223 zones and 2,058 unique pickup roads passed the
native preflight, with identical endpoint metadata across the strategies.

| Metric | Door to door | Connecting |
| --- | ---: | ---: |
| Microtransit mileage (mi) | 12,121.56 | 7,854.95 |
| Served passengers | 915 | 923 |
| Service rate | 99.13% | 100.00% |
| Average total wait (min) | 14.08 | 257.57 |
| Deadhead mileage (mi) | 7,693.23 | 4,676.41 |
| Vacant time (vehicle-hours) | 3,244.91 | 8,748.55 |
| Net energy consumption (kWh) | 4,148.06 | 2,736.21 |
| Total distinct taxis | 20 | 62 |

Connecting mileage fell **35.20%**, deadhead mileage **39.21%**, and energy
**34.04%**. Pickup legs increased from 892 to 1,316, but their average distance
fell from 8.143 to 3.418 miles. Cruising and parked movement were zero in both
trials. Fixed bus mileage and energy are excluded from these taxi totals.

The connecting fleet created **42 additional six-seat feeders** and reused
feeders for 790 subsequent assignments. Every reuse was within the five-mile
projected-distance limit. These vehicles remain parked and reusable after
dropoff, so their vacant time is included. This compares different supply
policies: it is not an equal-total-fleet routing experiment.

Of 923 served passengers, **407 (44.10%)** completed the full connecting chain,
499 traveled directly, and 17 completed an access leg followed by a recovery
taxi. Baseline had eight abandoned passengers; neither case had other unfinished
journeys. Bus-stage waiting contributes **248.85 of the 257.57 average minutes**
in connecting service. Among its bus passengers, the median bus wait is 42.97
minutes and the 95th percentile is 56.94 hours. These simulated waits reflect
the uncapped policy and exported stop-pair coverage, not observed passenger waits.

See the [complete results and run commands](baseline_data/comparison/README.md),
[comparison chart](baseline_data/comparison/performance_comparison.png),
[native audit](baseline_data/comparison/paired_audit.json), and
[mileage breakdown](baseline_data/comparison/mileage_breakdown.json).
The [former shared-pool alpha = 0.75 result](baseline_data/comparison/observed_alpha075_shared_20261206/README.md)
and [earlier alpha = 0.5 result](baseline_data/comparison/observed_alpha05_timetable_20261205/README.md)
retain their original evidence and policies in their archives.
These are **uncalibrated, single-seed results**; see [CALIBRATION_GUIDE.md](CALIBRATION_GUIDE.md).
Refresh and choose **Load saved comparison** to display this pair. Start a fresh
demo instance before another live simulation to use the native mapping fixes.
The optional **Microtransit service zones** toggle retains the demand-center Voronoi layer.

## Historical one-week comparison with physical GTFS buses

This historical result is archived in
[`historical_gtfs_2023_week/summary.json`](baseline_data/comparison/historical_gtfs_2023_week/summary.json).
Both native trials finished 168 hours with 20 six-seat taxis, simulation and
demand seed 42, multiplier 1, 30-second dispatch intervals, 60-second transfer
buffers, and a 1.5 maximum **planned** distance ratio. They received identical
825 original requests / 846 passengers. This is an **uncalibrated diagnostic
comparison under the earlier physical-bus assumptions**, before GPS replay and
the explicit feeder-mileage saving rule.

| Metric | Door to door | Connecting service |
| --- | ---: | ---: |
| Microtransit mileage (miles) | 11,397.95 | 11,019.35 |
| Served original passengers | 832 | 568 |
| End-to-end service rate | 98.35% | 67.14% |
| Total waiting, completed journeys (minutes) | 15.66 | 22.22 |
| Microtransit deadhead mileage (miles) | 7,117.98 | 7,729.88 |
| Microtransit vacant time (vehicle-hours) | 3,250.12 | 3,270.80 |
| Net microtransit energy (kWh) | 3,884.86 | 3,866.92 |
| End-to-end time, completed journeys (minutes) | 23.82 | 30.60 |

The small mileage reduction accompanies much lower completed service and does
not establish an operating benefit. Of 459 planned connections, 10 abandoned
during access; 118 needed recovery taxis (115 completed); 331 attempted a bus
leg, of which 85 completed all remaining legs and 246 abandoned while waiting
for a bus. Of 366 initial direct fallbacks, 360 completed.

Native logs contain no compatible bus arrival during any of those 246 failed
bus waits. A separate check found no request generated while a compatible bus
was already dwelling at its boarding stop. All 85 successful bus legs match
the correct bus, route, stops and pickup/dropoff timestamps. Imported schedules
were not reliably realized: the intermodal run logged 1,119 first-to-second-stop
segment starts against 1,679 scheduled runs; the baseline logged 1,095. In the
intermodal run, bus charger queues had median 1.73 hours and maximum 34.15 hours,
plus median charging time 1.40 hours. Charging materially disrupted service.
Thus these results do **not** establish that connecting service inherently
underperforms; bus availability and charging assumptions need validation before
policy conclusions. Excluding bus operating costs does not disable their native
charging behavior.

All 459 planned ratios met the limit (maximum 1.499491), but actual driven paths
differed: 47 of 85 completed connections exceeded 1.5 times the planner's direct
road distance. Against the matching baseline's actual direct mileage, 11 of 84
exceeded 1.5; one matching baseline journey was abandoned. The current control
is a **planning bound**, not an enforced bound on realized mileage.

The independent [journey audit](baseline_data/comparison/historical_gtfs_2023_week/journey_audit.json) and
[bus-supply audit](baseline_data/comparison/historical_gtfs_2023_week/bus_supply_audit.json) include source
hashes and detailed checks. Raw trials, the [comparison CSV](../../output/transit-comparison-week-20261204/comparison.csv),
per-journey/per-leg audit tables and reproducible audit scripts are retained in
`output/transit-comparison-week-20261204/`. Run the same paired command above
with a fresh output directory to collect another scenario. Start a fresh
dashboard session to load the changed native runtime and service controls;
existing simulations are not modified.
