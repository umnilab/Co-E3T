# Calibration source targets

`targets.json` contains observed reference distributions and cohort provenance.
It is a source target, not evidence that a simulation has passed calibration.
The completed bounded search is recorded in [run_summary.json](run_summary.json):
all six corrected-runtime training candidates failed waiting-distribution fit.
The model remains uncalibrated; no held-out seeds were used and no profile was
promoted. See the [experiment protocol](../../EXPERIMENT_PROTOCOL.md) for details.
The separate `../paratransit_process/calibration_demand_model.json` includes the
same eligible request attempts used to define the service-rate reference. The
ordinary `annual_demand_model.json` remains unchanged.

The user approved pickup lateness as the calibration measure. The target is
`max(0, reported pickup arrival - desired pickup)` in seconds. Desired pickup
means requested pickup, falling back to earliest pickup and then promised
pickup. This is not booking-to-pickup waiting time. The file preserves exact
second-value frequencies, the signed distribution, early-pickup counts and
optional passenger weights; the default objective weights each request once.

The service reference is a narrow recorded-request proxy:
`completed / (completed + canceled records explicitly coded Denial)`.
Other cancellation codes and no-shows are excluded. Distinct original Trip IDs
remain distinct attempts even if the same travel was subsequently rebooked.
This does not establish a population-wide true service rate or capture every
possible provider failure. Original identifiers are used only transiently for
duplicate-ID checks and are not exported.

The full source has 63,841 completed records and 2,081 explicit Denial records.
The six-seat limit, largest usable road component, 500 m endpoint snap and
same-zone exclusion retain 45,526 completed and 961 denied request attempts.
Thus the reference rate is **97.932755%**. The matching demand model retains
46,487 requests and 47,706 reported passengers across 296 source-present dates,
giving mean **157.050676 requests/day** and CV **0.439444**.

All 45,526 retained completed requests have lateness observations. Of these,
14,373 pickups were early; 16,183 are zero after clipping early pickups. The
nonnegative distribution has mean 893.746 seconds, median 480 seconds, 90th
percentile 2,460 seconds and 95th percentile 3,180 seconds. No histogram is
reconstructed from a mean or median, and no smoothing removes the point mass
at zero or the tail.

Acceptance recommendations were chosen before parameter trials: exact
Wasserstein-1 distance at most 180 seconds (three minutes mean absolute quantile
gap), and absolute service-rate gap at most 0.05. Exact maximum CDF gap remains
a diagnostic. These are declared engineering tolerances, not statistical
estimates from the workbook. Source targets and thresholds alone do not make
a scenario calibrated; simulation runs and recorded acceptance results are
required.

To reproduce the source artifacts with `openpyxl` and `pyproj` installed:

```powershell
python -m demo.transit_dashboard.prepare_calibration_targets `
  --transit-data "D:\OneDrive\OneDrive - purdue.edu\1_Project\Co-E3T\Transit_data"
```

Preparation reads the original workbook and bundled network, checks its
retained cohort against the actual runtime loader, and records workbook,
network and demand-model SHA-256 hashes. Normal dashboard use needs neither
the original workbook nor `openpyxl`.

`target_evidence.json` records the source-field audit and the calibration
slides' separate historical example. The slides refer to Eastzone DRT,
provide a raster waiting-time histogram, and supply no numeric histogram
data. Their values are not substituted for this Ecolane cohort.
