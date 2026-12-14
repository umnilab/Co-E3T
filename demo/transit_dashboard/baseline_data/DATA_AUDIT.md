# Transit source audit

The source tree was inspected recursively on December 4, 2026, including deeply
nested workbooks, derived CSVs, notebooks and archive members. The scan found 594
files, including 99 CSVs, 12 XLSX workbooks, 2 XLS workbooks and 19 ZIP archives.
These counts include mirrored copies, not independent observations. The supplied
calibration slides were treated as methodological evidence; their historical
SMART results are not assumed to be targets for this Ecolane cohort.

## Annual empirical demand

The current default learns demand from the entire original July 2022–June 2023
workbook, then generates a new realization on every simulation day. The mean
requests per day and day-to-day variability are adjustable. The earlier dated
June 5–11 replay is retained below as a historical source/mapping diagnostic.
Its 933 requests are not the new generated-week total.

The portable `annual_demand_model.json` contains geographic locations rounded
to five decimal places and joint groups
`[origin, destination, 15-minute time bin, party size, count]`. Joint sampling
preserves observed OD/time/party associations; it does not assume independently
distributed origins, destinations and request times. Within-bin time jitter is
an explicit approximation, and the model does not preserve individual request
sequence dependencies.

The model also includes every calendar date's source coverage and sparse daily
group counts. An observed source day with no eligible demand remains an observed
zero. A date with no source records is not inserted as a proven zero. Runtime
road mapping and the six-seat party limit are applied to whole groups, then
the retained empirical mean and population standard deviation are recomputed
over source-present days separately for each weekday. Thus excluded geography
or large parties cannot leave an inflated demand target behind. The runtime mean
is the equal-weight average of the seven weekday means. Its CV is the RMS of
their within-weekday standard deviations divided by that mean; predictable
differences between weekdays are excluded from this variability control.

Weekend source coverage is sparse. The runtime now uses each weekday's retained
volume and joint trip profile and exposes the sparse weekend evidence. Missing
weekdays use an audited pooled fallback; observed zero weekdays remain zero.
Fixed-route service uses the chosen GTFS calendar independently.

The artifact omits original customer/request/run/vehicle identifiers, names,
addresses, notes and telephone numbers. Geographic coordinates still carry
location information. Per-group counts and sums support observed trip-measure
means after mapping; mapped medians are not inferred from those aggregates.
The annual manifest records hashes, source status counts, observed versus missing
day coverage, weekday statistics and all definitions.

### Annual source coverage and count statistics

The source contains 121,281 records: 63,841 completed, 54,121 canceled and 3,319
no-show. All completed records have usable desired pickup times, geographic
coordinates and positive integer reported party sizes before network and
capacity filtering. They become 6,582 joint groups at 1,629 unique rounded
locations in the portable model. No original Trip IDs are duplicated.

| Source weekday | Calendar days | Days with source records | Days with completed demand | Completed requests |
| --- | ---: | ---: | ---: | ---: |
| Monday | 52 | 52 | 51 | 11,315 |
| Tuesday | 52 | 52 | 52 | 13,442 |
| Wednesday | 52 | 52 | 52 | 14,121 |
| Thursday | 52 | 52 | 51 | 12,677 |
| Friday | 53 | 53 | 53 | 12,205 |
| Saturday | 52 | 18 | 1 | 34 |
| Sunday | 52 | 17 | 1 | 47 |
| Total | 365 | 296 | 261 | 63,841 |

Weekend records are present, but completed weekend demand occurs only on July
16, 2022 (34 Saturday requests) and July 17, 2022 (47 Sunday requests). Other
source-present weekend dates contain cancellations only. A separate weekend
OD/time profile would therefore be based on just one completed-demand date for
each weekday; the application exposes that limitation with its weekday profile.
There are 69 dates without source rows and 35 source-present dates without
completed demand. This distinction remains in the exported model.

Before road and capacity filtering, the 296 source-present dates have mean
**215.679 requests/day**, population standard deviation **93.837**, and CV
**0.435077**. These are source audit values, not runtime defaults after filtering.
Counting only the 261 positive-demand dates would give 244.602 requests/day;
treating all missing dates as zero would give 174.907. Neither alternative is
silently substituted for the documented source-present-day denominator.

### Reported party-size quality

The source has 147 completed records with reported parties above six, across
31 dates and all 12 months. Twelve report extreme party sizes of 191–637. These
are source values, not a numeric conversion of an identifier. Their 7,399
reported passengers materially inflate the unfiltered annual passenger total
of 73,083, so that total must not be interpreted as verified individual riders.
The remaining 63,694 requests report 65,684 passengers before geographic
filtering. The preparation preserves source values for audit; runtime excludes
parties above the configured six-seat capacity and recomputes demand moments.
It does not cap those parties to six or infer replacement counts.

A second typed read of the original workbook confirms that all 147 values equal
one plus the source Other Passengers, Companions and Children fields. Each of the
12 extremes occurs on the final weekday of a different month and equals one
plus a Companions value of 190–636. This pattern suggests possible administrative
aggregation, but the available fields do not establish its meaning. It is not
an extraction or integer-conversion error.

### Current network-retained annual profile

With the bundled full Birmingham network, main-component road eligibility,
500 m maximum endpoint snap and six-seat capacity, runtime retains **45,526
source requests and 46,633 reported passengers** at 999 demand zones. In filter
order, 147 requests exceed capacity, 18,142 have an unmapped OD endpoint and 26
collapse to the same mapped zone. These counts reconcile to the 63,841 valid
source requests; the smaller historical June-week audit below is separate.

Recomputing the retained counts across the same 296 source-present dates gives
the pooled audit mean **153.804054 requests/day** and **CV 0.440568**. The
`annual_weekday_v2` runtime instead fits separate weekday means, standard
deviations and joint trip profiles, and reports their seven-day normalization.
The earlier pooled generator's 953-request seed-42 week is historical evidence,
not the current sample. Independent per-date volume and trip streams preserve
overlapping dates and make increasing the multiplier monotonic at fixed CV/seed.

## Timetable and historical comparison week

The default timetable covers every active route for **Monday June 5–Sunday
June 11, 2023**, with calendars applied separately each day. Generated annual
demand is combined with this representative timetable; it is not a simultaneous
historical demand replay. The earlier route-100 morning example is superseded.

| Source | Dated coverage | Implication |
| --- | --- | --- |
| `google_transit_Birmingham_AL.zip`, version `20230512` | May 15, 2023–May 11, 2024 | Selected feed: 18 routes, 1,137 stops and 1,653 feed trip definitions. Ordinary weekdays have 667 trips, Saturday 493, Sunday none; exceptions still apply. |
| `gtfs_Alabama_Birmingham_Birmingham Jefferson County Transit Authority.zip`, version `20201204` | Calendar dates December 14, 2020–December 4, 2022 | Earlier feed: 21 routes, 1,317 stops, 3,523 trip definitions; cannot supply a dated June 2023 timetable. |
| Expanded `Data/Data/GTFS data/Birmingham Max GTFS`, version `20240531` | June 3, 2024–May 31, 2025 | Later feed, not interchangeable with June 2023. |
| Top-level fixed-bus GPS products | Verified `simulation_input.json` timestamps February 17–25, 2025 | Different observation period. Its 498 route/run/vehicle groups, or 494 groups in final/compressed variants, are not individual dated GTFS trips. |

The 2025 GPS evidence can support a separate fixed-bus validation study with a
matching timetable. Combining it with June 2023 requests would not constitute a
simultaneous observed service baseline.

## Original Ecolane demand

The primary source is `Ecolane Reservation and Trip Data July 2022 - June 2023.xlsx`,
sheet `SMART Trip Data`, under
`Transit/Transit/Code-Data-Analyses/ClasTran SMART Data/ClasTran SMART Data/Ecolane Data/`.
It contains **121,281 records and 101 fields**, July 1, 2022–June 30, 2023, with no
duplicate original Trip IDs: 63,841 completed trips, 54,121 cancellations and
3,319 no-shows.

The calibration-specific field audit additionally examines `Cancel Type`:
2,081 canceled records are explicitly coded `Denial`. They have valid desired
pickup times, coordinates and source party sizes at or below six. The separate
calibration model includes these records as denied request attempts; it leaves
the ordinary completed-only annual demand model unchanged. See
[calibration/README.md](calibration/README.md) for its matched cohort, exact
pickup-lateness distributions and narrowly defined completion/denial proxy.
The three top-level Trip Status values alone do not reveal these denial codes.

Unlike the previous combined CSV, the workbook retains requested, earliest and
promised pickup; booking time; source passenger counts; statuses; reported actual
pickup/dropoff; onboard duration; direct-duration estimate; pickup OTP; and OD
coordinates. The dated reference extract retains all 16,605 records in the May 15–June 30
overlap with GTFS, including canceled/no-show records for audit. Status filtering
happens in the importer. The extract is approximately 3.25 MB.

Anonymous request/run tokens replace identifiers. Customer IDs, addresses, phone
numbers, notes and original run/vehicle IDs are omitted. Coordinates remain for
mapping. Original files are never modified.

### Historical weekly source and retained coverage

| Date | Original records | Completed source requests | Mapped replay requests |
| --- | ---: | ---: | ---: |
| Monday June 5 | 460 | 136 | 88 |
| Tuesday June 6 | 474 | 297 | 220 |
| Wednesday June 7 | 542 | 269 | 214 |
| Thursday June 8 | 525 | 285 | 213 |
| Friday June 9 | 495 | 273 | 198 |
| Saturday June 10 | 0 | 0 | 0 |
| Sunday June 11 | 0 | 0 | 0 |
| Total | 2,496 | 1,260 | 933 |

The source week contains 1,191 cancellations and 45 no-shows. Its 1,260 completed
requests represent 1,334 passengers; mapping retains 933 requests and 952
passengers. No separate supply-side-failure Trip Status category is present; the
historical replay did not classify cancellation subcodes. It follows the
slides' completed-plus-supply-failure definition where observed, but cannot
reconstruct absent unmet demand. A 100% historical completion rate within a
completed-only cohort would be a selection artifact, not an independent target.

Zero weekend rows mean no records in this workbook, not proof of zero real
demand. Saturday fixed service still follows GTFS; Sunday has no scheduled trips.
Weekday trips are not repeated onto weekends.

### Prepared fields and timestamp meanings

| Prepared field | Original field / rule | Meaning |
| --- | --- | --- |
| `trip_date` | `Trip Date` | Historical service date. |
| `pickup_time` | Requested pickup, else earliest pickup, else promised pickup | Desired service time; `pickup_time_basis` records the fallback. |
| `passengers` | `Total Passengers` | Positive source integer; missing/invalid counts remain unavailable. |
| `status_group` | `Trip Status` | Completed/supply-issue eligible; canceled/no-show excluded; unknown status is not inferred. |
| `actual_pickup_arrival_time` | `Reported Pick-up Arrival Time` | Reported vehicle arrival. |
| `actual_pickup_time` | `Reported Pick-up Departure Time` | Reported departure after pickup. |
| `actual_dropoff_time` | `Reported Drop-Off Arrival Time` | Reported dropoff arrival. |
| `actual_trip_minutes` | Positive `Trip Act. OB-time (minutes)`, completed trips only | Explicitly reported onboard time. |
| `actual_trip_duration_minutes` | Positive `Actual Trip Duration`, completed trips only | Preserved separately; it differs from onboard time. |
| `direct_estimated_minutes` | Positive `Direct Estimated Duration` | Source direct-duration reference, used in minutes; no new shortest-path estimate is substituted. |
| `detour_ratio` | Onboard minutes / source direct estimated minutes | Defined ratio for completed records with both values. |
| `pickup_lateness_minutes` | Actual pickup arrival minus desired pickup | Signed service delay, not booking-to-pickup waiting time. |
| `source_pickup_otp_minutes` | `Pick-up OTP (minutes)` | Native punctuality measure, kept separate because its reference differs. |

`Order Time` may precede travel by days; it is not a same-day request arrival.
Before mapping, the week uses 672 requested-pickup times and 588 earliest-pickup
fallbacks for completed trips. The legacy CSV instead used actual departure with
scheduled-departure fallback. Using the original source changes both timing and
passenger counts.

Observed calibration summaries are recomputed after mapping to match the replay
cohort. Source extremes remain visible with sample counts and are not silently
trimmed to match the slide example. Pending wait, completed-trip wait, desired
pickup delay and native OTP have different clocks/populations.

## Historical weekly mapping exclusions

The supplied full connected SUMO network has 128,564 driveable roads and 128,369
eligible roads in its largest strongly connected component. All 1,137 required
GTFS stops map within approximately 191 m. The prior smaller network left some
fixed stops beyond 500 m and is not used for the full-network baseline.

Independent exact point-to-polyline distances reproduce **933 mapped and 327
excluded** eligible requests. All selected source coordinates are finite,
geographically valid and projectable.

- 318 excluded requests have an endpoint more than 500 m from **any** driveable
  road in the supplied network.
- 15 have an endpoint near a road outside the usable main component or otherwise
  ineligible for a stop. Six requests overlap the two reasons.
- The 502 excluded endpoint occurrences represent 98 distinct locations; 386
  endpoint occurrences are outside the network bounding rectangle.
- Median distance to any driveable road among excluded endpoint occurrences is
  7.89 km; the maximum is 25.06 km.

These are predominantly geographic/network coverage gaps. The 500 m threshold
is retained: relocating endpoints several kilometers would change the trips.
No demand is extrapolated. [demand_mapping_audit.json](demand_mapping_audit.json)
contains aggregate counts, distance bins and method, without individual locations
or source identifiers.

The recursive/archive inventory found only two ready SUMO network files, sharing
the same geographic boundary. Broader road representations do exist in
`map_data/400k/shp`, the nested connected-county road data, and the top-level
regional `birmingham_road.shp`. These GIS/graph inputs require conversion and
validation of SUMO lanes and directed connectivity before simulation. They are
not substituted for a runnable network or used to justify longer snapping.

## Remaining source families

| Source | Findings |
| --- | --- |
| Original Ecolane Stop Info workbook | 110,324 operational stop records over July 2022–June 2023. The selected week has 2,155 records with actual arrival/departure/GPS. Includes stops, pull-outs, pull-ins and breaks; not extra passenger demand. |
| Azuga workbook | Two sheets with 9,411 and 16,200 vehicle ignition segments, not passenger requests. The legacy notebook reads only the first worksheet by default. |
| BJCTA original/updated/geocoded CSV variants | 165,891 rows each, of which 52,278 lack Trip Date. Valid dates are June 1, 2022–February 28, 2023; no dated overlap with this June week. Variants are not independent observations. |
| Thirteen monthly `Updated Demand Response Data_2023/trip-export-*.csv` files | Only pickup/dropoff street, street number, ZIP code and purpose. No daily date, time, status or coordinates. A filename month cannot recover individual service dates. |
| `one_week_*.csv` and August feasibility outputs | Derived subsets for August 1–6, 2022, ranging from 973 to 1,763 rows. Access/egress and feasible-transit values are modeled results. |
| `feasibility_20236.csv` and `_with_time.csv` | 2,385 derived records over 22 June 2023 weekdays, filtered from the combined CSV. They do not restore original statuses/passenger counts. |
| Hourly APC and stop APC workbooks | Stop/hour boarding/alighting aggregates over July 2022–June 2023, not individual dated OD requests. |
| BRT workbook | Monthly ridership/stop totals for October 2022–June 2023, not dated passenger OD events. |

No observed fixed-route OD event table was found for the selected week. Fixed
timetables therefore run without invented fixed-route passenger requests.

## Mirrors, archives and provenance

Preparation reads the canonical `Transit/Transit` workbook once. Its
`Data/Data/Transit` mirror is not appended. SHA-256 checks matched the original
workbook, combined demand CSV, June monthly export and repeated 2023 GTFS copies.
`Transit.zip` contains no file members absent from the extracted tree; `Data.zip`
contains the corresponding broader source families. `available_transit.zip` and
`transit_schedule-selected.zip` contain derived feasibility/schedule files;
`busy_week.zip` contains only `feed_info.txt`.

[source_inventory.json](source_inventory.json) records the structured inventory.
The extract [manifest](paratransit_process/ecolane_requests.manifest.json) records
source/output hashes, selected columns, original/exported coverage, status
counts, per-day rows and definitions. [prepare_baseline_data.py](../prepare_baseline_data.py)
reproduces the extract using a typed reader. Preparation needs `openpyxl`; normal
dashboard operation reads the bundled CSV without it.
