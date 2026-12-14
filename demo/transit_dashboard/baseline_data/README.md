# Birmingham baseline inputs

The default baseline uses every active route in the BJCTA 2023 GTFS feed,
together with an **annual empirical Ecolane demand model**. Demand is sampled
on every simulation day from that weekday's joint distribution of OD, time of
day and party size, with configurable mean requests per day and variability. It is not
a replay of a particular observed week. Run
`python -m demo.transit_dashboard --preview` from the repository root. Included
inputs remove the runtime dependency on the original OneDrive folder.

| Included input | Purpose |
| --- | --- |
| `google_transit_Birmingham_AL.zip` | Unchanged BJCTA feed version `20230512`: 18 routes, calendars, stops, shapes and stop timetables. |
| `paratransit_process/annual_demand_model.json` | Preferred demand input: joint empirical groups learned from the entire original July 2022–June 2023 workbook, with observed-day coverage and sparse daily counts for recalculating mean/variability after mapping. |
| `paratransit_process/annual_demand_model.manifest.json` | Source/output checksums, annual counts, weekday coverage, party/time distributions and exact model definitions. |
| `paratransit_process/ecolane_requests.csv` | Dated replay reference: 16,605 records for May 15–June 30, 2023, with source statuses, passenger counts, desired pickup times, OD and trip measures. |
| `paratransit_process/ecolane_requests.manifest.json` | Source/output checksums, selected columns, date coverage, status counts, daily audit and field definitions. |
| `birmingham_filtered_connected.net.xml.gz` | Full connected Birmingham SUMO network. Startup verifies and expands it to `data/Birmingham/facility/road/birmingham_transit_connected.net.xml`. |
| `network_manifest.json` | Network source, checksum and expected size. |
| `charging_stations/` | Birmingham charging-station inputs required by the native configuration; see its README. |
| `paratransit_process/paratransit_demand.csv` | Unchanged legacy combined extract for compatibility; not appended to either prepared model. |

The annual model retains observed joint OD/time/party groups rather than sampling
those dimensions independently. Fifteen-minute time bins introduce explicit
within-bin jitter. Source-present days, including observed days with zero
eligible requests, define the empirical daily-count denominator. Missing dates
are audited separately. After mapping endpoints and filtering parties above
vehicle capacity, the runtime recalculates daily means and variability from
retained counts separately for each weekday. The base mean is the equal-weight
average of the seven weekday means, and the CV control scales within-weekday
variation. Sparse weekend profiles are labeled; a weekday without any
source-present dates uses an explicitly audited pooled fallback.

The source covers July 2022–June 2023: 121,281 records, including 63,841 completed
requests, 54,121 cancellations and 3,319 no-shows. It has records on 296 of 365
dates, but completed weekend demand on only two dates. The unfiltered source-day
mean is 215.679 requests/day (CV 0.435077); runtime recomputes these after mapping
and the six-seat limit. In particular, 147 source records report parties above
six, including extreme values, and are excluded rather than silently capped.
The bundled network retains 45,526 annual requests. Its pooled audit mean is
153.804 requests/day with CV 0.440568 across the 296 source-present dates; these
are not the weekday-conditioned runtime control defaults. Runtime exports show
each weekday's fitted mean/std and the normalized seven-day defaults.

The annual model contains no customer/request/run/vehicle IDs, addresses,
telephone numbers or free-text notes. Geographic locations rounded to five
decimal places remain necessary for mapping; this is not a guarantee of
geographic anonymity. The dated reference CSV uses anonymous request/run tokens.
The legacy CSV retains its source run IDs and is kept separate.

`--transit-data` overrides `TRANSIT_DATA_DIR`, which overrides this folder.
The original combined CSV has less information than the bundled extract.

To reproduce the annual model, use a Python environment with `openpyxl`:

```powershell
python -m demo.transit_dashboard.prepare_baseline_data --annual `
  --transit-data "D:\OneDrive\OneDrive - purdue.edu\1_Project\Co-E3T\Transit_data"
```

The command reads the entire original workbook without modifying it. Omitting
`--annual` reproduces the older dated reference CSV for May 15–June 30;
`--start-date` and `--end-date` apply to that dated export. Normal dashboard use
reads prepared JSON/CSV and does not require `openpyxl`.

Read [DATA_AUDIT.md](DATA_AUDIT.md) for the source investigation, timetable
vintages, timestamp meanings, coverage and calibration limits.
[source_inventory.json](source_inventory.json) and
[demand_mapping_audit.json](demand_mapping_audit.json) retain the original source
inventory and historical June-week mapping diagnostic; they do not describe a
generated annual-model realization. The [dashboard README](../README.md) describes usage.
