# Recorded dashboard comparison

The live dashboard offers **Passenger demand → Pickup share / Dropoff share**.
The equal-area rectangular grid uses projected SUMO metres, with 500 m, 1 km
or 2 km cells. A cell's share is its original requested passenger count divided
by the total original requested passenger count for the experiment. Unserved
requests stay in the denominator. Transfer legs are not counted again. Pickup
and dropoff views use identical cell boundaries and a shared colour scale.
Hover any occupied cell for its exact share; zoom to display percentage labels
inside cells. Missing mapped endpoints are explicitly disclosed.
Maps are north-up with east to the right; the metric scale bar tracks zoom.
Percentages describe passenger demand, not the fraction of map area or vehicles.

The **Compare recorded native runs** link opens `/replay.html`, a dashboard
comparison viewer. Load a paired replay JSON using its file picker. Both maps
use one simulation clock, pan/zoom together, and show the actual recorded native
positions. The player holds the latest available measurement; it never estimates
intermediate positions or turns trip endpoints into invented vehicle paths.

After audit, the paired JSON may be gzip-compressed and published atomically to
`baseline_data/comparison/replay.json.gz`. The dashboard then reveals
**Replay latest weekday comparison**, which opens `/replay.html?latest=1`.
That page fetches only the fixed read-only `/api/replay/latest` endpoint, whose
`Content-Encoding: gzip` header lets the browser decompress the artifact.
`/api/replay/latest/status` reports availability without loading the full file.
No request parameter is interpreted as a filesystem path. The manual file
picker remains available whether or not a latest recording is published.

## Record native position snapshots

`NativeReplayRecorder` in `visualization_recording.py` consumes the existing
METS-R snapshot after the simulator's batched position query and original-journey
metrics calculation. It issues no additional native queries. The experiment
runner can enable it using `replay_interval_seconds=30` (or 60). It creates:

- `replay_scene.json`: roads, representative route geometry, demand, stops,
  period, simulation seed, service strategy, and applied patience law.
- `replay_frames.jsonl.gz`: ordered measured frames, with coordinates, vehicle
  identity/cohort and current performance metrics.
- `replay_recording.json`: recording cadence and frame count.

All recorded frames remain in this archive, including nighttime. Observed buses
with unavailable GPS positions are omitted for that frame; their positions are
not filled in. The requested interval is a minimum sampling interval; each
frame retains its actual simulator tick and elapsed seconds.

## Assemble and capture the paired result

Run from the repository root, replacing the example run directory:

```powershell
.\output\metsr_live_venv\Scripts\python.exe -m demo.transit_dashboard.visualization_recording `
  --baseline output/weekday-pair/baseline `
  --connecting output/weekday-pair/intermodal `
  --output output/weekday-pair/paired_replay.json

node --preserve-symlinks --preserve-symlinks-main demo/transit_dashboard/record_comparison.js `
  --replay output/weekday-pair/paired_replay.json `
  --output output/weekday-pair/video `
  --overview-seconds 30 --start 25200 --seconds 40 --speed 120
```

Assembly checks identical original demand, simulation seeds, patience policies,
network geometry and horizons. The capture script serves only dashboard replay
assets on a temporary localhost port, uses installed Chrome, and writes a
1920 × 1080 WebM video, an H.264 MP4 when the local encoder is available,
PNG frames, a `video_poster.png`, and a `capture_manifest.json`. The manifest
includes the probed video duration, paths and encoding output.

The film shows a pickup-share overview, weekday 06:00–19:00 movement with
nighttime skipped, a detailed movement window, a dropoff-share map and the final
performance totals. When matching journey records exist, the detail segment
automatically follows one original passenger party that completed a genuine
first-mile/bus/last-mile connection and completed its baseline journey. Its
selection is labelled illustrative, not an average trip. `--journey ID` chooses
an explicit matched party; `--journey none` keeps a general fleet detail segment.
The final results view is explicitly labelled as a jump to
the experiment's end. `--start` and `--speed` are simulation seconds and simulated
seconds per video second. Optional `--detail-view x,y,scale` sets the detail map
centre in projected metres and its pixels-per-metre scale. `--route route-id`
highlights an actual bus route. `--overview-seconds 0` skips the overview.

Passenger focus uses `journeys.json` and native pickup samples to identify
vehicles, boarding/alighting stops and actual lifecycle times. O/D markers
identify original origin/destination, and B/A identify bus boarding/alighting.
A gold ring highlights a measured carrying vehicle; pre-pickup highlighting is
allowed only when an explicit reactive assignment time was recorded. Taxi IDs
known only from pickup samples never imply an earlier assignment. Abandonment
and unfinished trips have distinct stage labels. Long intervals with neither
scenario carrying the selected passenger can be skipped in the film; every
such clock jump is labelled. Both maps always retain the same simulation clock.

The replay caption reads the period, initial fleet counts, six-seat capacity,
connection alpha, reuse radius and patience parameters from the loaded run. A
lognormal law displays its median budget and log-scale sigma. These are latent
patience budgets, distinct from the completed-passenger waiting-time distribution.
The dashboard calibration panel labels that distinction and shows the latent
budget's P10/P50/P90 alongside the observed completed-trip lateness CDF.
Its completed-passenger chart overlays exact passenger-weighted empirical step
CDFs from `observed.waiting_reference` and `simulated_waiting_reference.study`.
If the study curve is unavailable, retrospective-cohort or training evidence is
explicitly labelled as such. The internal `holdout` key is retained for the
retrospective cohort, which informed refinement and is not independent validation.
The time-axis selector offers 60/120/240 minutes or the full
tail; any percentage beyond the selected range is disclosed. The overlaid
completed-passenger curves are separate from the latent patience-budget table.

Automatic video focus additionally requires at least two distinct measured
onboard coordinates and at least 100 m displacement from the first measurement
in **each** baseline, first-mile, bus and last-mile ride. The eligible example
nearest the median completed-connection duration is selected. This avoids an
apparently static ride caused by a single snapshot or numerical coordinate
jitter. The paired replay records sample counts, distinct-coordinate counts,
and the actual first/farthest frame indices, ticks, clocks and coordinates.
The capture manifest repeats these under `focused_motion_audit`; an explicit
`--journey auto` capture fails if no eligible measured-motion example exists.
No positions are interpolated or inferred from origin/destination endpoints.
The viewer also logs the actual native coordinates painted for each onboard
focus ring. `focused_render_motion_audit` verifies that every ride visibly drew
at least two different measured coordinates, with at least three pixels of
screen displacement inside the unobscured map. Panning the map without changing
the native position cannot satisfy this check. Automatic capture reports a
failure if the film did not show those changes, so the clip can be slowed or
reframed and recorded again using the same immutable native data.

For the planned final weekday pair, assemble and record only after both native
scenarios have completed and passed the result audit:

```powershell
.\output\metsr_live_venv\Scripts\python.exe -m demo.transit_dashboard.visualization_recording `
  --baseline output/transit_weekday_calibration_20261206/comparison_final/baseline `
  --connecting output/transit_weekday_calibration_20261206/comparison_final/intermodal `
  --output output/transit_weekday_calibration_20261206/comparison_final/paired_replay.json

node --preserve-symlinks --preserve-symlinks-main demo/transit_dashboard/record_comparison.js `
  --replay output/transit_weekday_calibration_20261206/comparison_final/paired_replay.json `
  --output output/transit_weekday_calibration_20261206/comparison_final/video `
  --overview-seconds 30 --seconds 45 --journey auto
```

There is no fixed seven-day horizon in this workflow. Overview segments derive
the actual recorded start date, start time and horizon, and omit Saturday/Sunday.

The manifest records source replay path, viewport, sampled simulation windows,
video timing, final text metrics and browser errors. Its `content_start_seconds`
identifies the first fully loaded comparison frame for optional video trimming.

Playwright is loaded from `output/scenic_browser_check/node_modules/playwright`
unless `--playwright` overrides it. Its small video encoder is installed under
`output/scenic_browser_check/browsers`; the script uses that workspace location.
The optional H.264 encoder is found under
`output/video_encoder/imageio_ffmpeg/binaries`, or supplied with `--ffmpeg`.
The recording is a screen capture of the native-snapshot dashboard, not a live
wall-clock simulator recording. This distinction lets the full calibrated
experiment run efficiently while preserving measured movement for inspection.
