"""Build the readable, executable historical matching audit notebook."""
from pathlib import Path
import inspect
import nbformat as nbf

from demo.transit_dashboard import matching_analysis as analysis


def main():
    cells = []
    def md(text):
        cells.append(nbf.v4.new_markdown_cell(text.strip()))
    def code(text):
        cells.append(nbf.v4.new_code_cell(text.strip()))

    md(r"""
# Historical-week audit of direct and connecting microtransit mileage

**Historical requests: July 11–17, 2022. Default α = 0.75.**

This notebook answers: for the same observed trips, what **occupied route
distances** does METS-R report for direct service versus the minimum eligible
first-mile + last-mile connection? It queries/caches native **METS-R routes and distances**,
enumerates every supported ordered bus stop pair, and exposes the matching code.
It does not run a taxi dispatcher or estimate empty pickup travel.

For request $r$, let $D_r=d(O_r,D_r)$, $A_{r,b}=d(O_r,b)$ and
$E_{a,r}=d(a,D_r)$ be **native returned route distances**. A stop pair $(b,a)$
must occur in order on one bus pattern, satisfy
$A_{r,b}+E_{a,r}<\alpha D_r$ and
$A_{r,b}+B_{b,a}+E_{a,r}\le1.5D_r$. Choose the minimum $A+E$.
If no pair qualifies, use direct service. Bus distance $B$ is excluded from
microtransit mileage; it only enters the separate passenger-detour check.

Thus each accepted connection saves more than 25% of its direct occupied
distance at α = 0.75. **This aggregate cannot increase** when unmatched trips
retain their direct route. Total fleet mileage can increase because it also
includes driving to pickups, charging and recovery movements.
""")
    md(r"""
## Reproduce

The delivered notebook is executed. **Run All** uses bundled historical rows and
cached native route responses; Docker and the original D: drive are not required.
The source spreadsheet is read only. Original passenger/trip/vehicle identifiers,
names and addresses are omitted; source worksheet row numbers remain for checking.

From the repository root:
```powershell
.\output\metsr_live_venv\Scripts\python.exe -m demo.transit_dashboard.notebooks.execute `
  --notebook demo/transit_dashboard/notebooks/historical_matching_alpha075.ipynb
```
The optional refresh switches below regenerate the source extract or start one
isolated, paused METS-R instance. No vehicles or demand are deployed; only that
owned instance is stopped afterward. Existing simulations are untouched.
""")
    code(r'''
from pathlib import Path
import sys, json, gzip, math, hashlib, subprocess
import numpy as np
import pandas as pd
import matplotlib.pyplot as plt
from IPython.display import display, Markdown

ROOT = next(p for p in [Path.cwd(), *Path.cwd().parents]
            if (p / "demo/transit_dashboard/config.json").is_file())
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from demo.transit_dashboard.matching_analysis import read_json, sha256, road_pair_key
from demo.transit_dashboard.helpers.source_provenance import verify_recorded_source
DATA = ROOT / "demo/transit_dashboard/baseline_data/matching_week"
OUTPUT = ROOT / "output/historical-matching-notebook"
OUTPUT.mkdir(parents=True, exist_ok=True)

ALPHA = 0.75
DETOUR_LIMIT = 1.5
REFRESH_SOURCE = False
REFRESH_NATIVE = False
# Explicit historical source verification after helper relocation; None requires current bytes.
# The archive verifies recorded source hashes only, never native/data hashes or a rerun identity.
from demo import study_path
SOURCE_ARCHIVE = None if REFRESH_NATIVE else study_path("output/transit_dashboard_localization_20261207/original_sources")
METERS_PER_MILE = 1609.344
if REFRESH_SOURCE:
    subprocess.run([sys.executable, "-m", "demo.transit_dashboard.prepare_historical_matching_week"], cwd=ROOT, check=True)
if REFRESH_NATIVE:
    subprocess.run([sys.executable, "-m", "demo.transit_dashboard.matching_analysis",
                    "--collect-native", "--alpha", str(ALPHA), "--detour", str(DETOUR_LIMIT)], cwd=ROOT, check=True)
    subprocess.run([sys.executable, "-m", "demo.transit_dashboard.verify_matching_evidence"], cwd=ROOT, check=True)

source = read_json(DATA / "source_manifest.json")
historical = read_json(DATA / "historical_trips.json")
inputs = read_json(DATA / "matching_inputs.json.gz")
native = read_json(DATA / "native_route_table.json.gz")
bounds = read_json(DATA / "native_lower_bounds.json.gz")
native_manifest = read_json(DATA / "native_routes/manifest.json")
evidence_audit = read_json(DATA / "matching_evidence_audit.json")
assert evidence_audit["status"] == "passed"
source_provenance = []
for filename, expected in evidence_audit["file_sha256"].items():
    recorded_path = (DATA / filename).resolve()
    if recorded_path.is_relative_to(DATA):
        assert sha256(recorded_path) == expected, f"Evidence changed: {filename}. Rerun verify_matching_evidence."
    else:
        source_provenance.append(verify_recorded_source(ROOT, recorded_path.relative_to(ROOT),
            expected, source_archive=SOURCE_ARCHIVE))
assert sha256(DATA / "historical_trips.json") == source["artifact"]["sha256"] == inputs["historical_sha256"]
assert sha256(DATA / "matching_inputs.json.gz") == native["input_sha256"]
assert 0 <= ALPHA <= native["alpha_max"] and 1 <= DETOUR_LIMIT <= native["detour_max"], "Refresh native routes for larger budgets"
for filename, expected in native_manifest["files"].items():
    assert sha256(DATA / "native_routes" / filename) == expected, filename
print("Historical data and native route-cache hashes verified.")
''')
    md("""
## Historical cohort and bus geometry

The week contains source records on all seven calendar days. It includes the
only positive-demand Saturday and Sunday in this annual extract, so it is **not
claimed to be a typical operating week**. Only historically completed trips are
used; this is not a sample from the dashboard's annual demand generator.

Coordinates are projected to the bundled Birmingham network and snapped to an
eligible road within 500 m, without 20 m zone aggregation. Unmapped trips are
reported below. Both alternatives use exactly the same retained requests.

The comparison holds the dashboard's **February 18–24, 2025 bus patterns** fixed
against these 2022 OD records. This is a spatial counterfactual, not a
contemporaneous 2022 bus replay. GPS-supported stop pairs and the labeled Sunday
timetable fallback determine the pair universe. Departure times are not screened.
""")
    code('''
hist = pd.DataFrame(historical["trips"])
mapped = pd.DataFrame(inputs["trips"])
daily = pd.DataFrame(source["daily"]).set_index("date")[["source_rows", "retained_requests", "retained_passengers"]]
daily = daily.rename(columns={"retained_requests": "completed_source_requests", "retained_passengers": "source_passengers"})
daily["mapped_requests"] = mapped.groupby("trip_date").size().reindex(daily.index, fill_value=0)
daily["mapped_passengers"] = mapped.groupby("trip_date")["passengers"].sum().reindex(daily.index, fill_value=0)
daily["excluded_from_network"] = daily.completed_source_requests - daily.mapped_requests
display(daily)
display(pd.Series(inputs["counts"], name="Network mapping counts").to_frame())
print("Source:", source["source"]["filename"], "| sheet:", source["source"]["sheet"])
print("Source SHA-256:", source["source"]["sha256"])
assert daily.completed_source_requests.sum() == len(hist)
assert daily.mapped_requests.sum() == len(mapped)
print("Same mapped point:", (mapped.origin_id == mapped.destination_id).sum(), "requests; same native road:", (mapped.origin_road_id == mapped.destination_road_id).sum())
''')
    md("""
## What METS-R returns

The native query used is:
```python
client.query_route_between_roads(origin_road_ids, destination_road_ids,
                                 access_category="taxi")
```
Each response retains the ordered `segmentIds`, `roadDistance`,
`connectorDistance`, total `distance` in metres, and travel time. Raw batched
responses are preserved with hashes. Distances include **whole endpoint roads
and intersection connectors**. This differs from the production Python planner,
which uses partial endpoint roads and projected road-shape lengths.
For same-road OD pairs, native road queries return the full road length; even
coincident mapped endpoints do not imply a zero native road-query distance.
These rows remain visible and a sensitivity excluding coincident points appears
below. Queried distance is a consistent simulator accounting measure, not an
observation of actual passenger travel.

Native routing minimizes its routing weights (normally travel-time estimates),
not necessarily physical mileage. Therefore “minimum connection” below means
the minimum feeder-distance sum **among all supported stop pairs using the
native returned routes**, not a claim that each route is the globally shortest
physical path. All queries use one frozen tick, taxi permissions and deterministic
single-route routing. Bus $B$ remains a source trace along its fixed pattern,
not an unconstrained shortest road path between stops.
""")
    code('''
display(pd.Series(native_manifest["identity"]["conventions"], name="Native route conventions").to_frame())
display(pd.DataFrame(native_manifest["sessions"])[["start_tick", "end_tick", "status", "simulation_advanced"]])
assert all(s["start_tick"] == s["end_tick"] and not s["simulation_advanced"]
           for s in native_manifest["sessions"] if s["status"] == "closed")
print("Distinct queried native routes:", native["route_count"])
distances = {key: record["distance"] for key, record in native["records"].items()}
for record in native["records"].values():
    if record["distance"] is not None:
        assert math.isclose(record["distance"], record["roadDistance"] + record["connectorDistance"], rel_tol=1e-9, abs_tol=1e-6)
        o, d = record["native_origin_road_id"], record["native_destination_road_id"]
        lower = bounds["access"][o][d] if o in bounds["access"] and d in bounds["access"][o] else bounds["egress"][d][o]
        assert lower <= record["distance"] + max(1e-6, record["distance"] * 1e-9)
''')
    md("""
## 1. Enumerate ordered boarding/alighting pairs

The following code uses all retained patterns, including variants hidden on the
dashboard map. It requires one source run to support both stops in the correct
order. For a repeated stop, its occurrence index matters. For each pair, $B$ is
the smallest supported along-run trace distance, independently of request time.
There is no nearest-stop-count restriction and no initial departure check.
""")
    code(inspect.getsource(analysis.enumerate_bus_pairs))
    code('''
bus_pairs = enumerate_bus_pairs(inputs["fixed_stops"], inputs["lines"])
assert bus_pairs == inputs["bus_pairs"]
pair_frame = pd.DataFrame(bus_pairs)
print(len(inputs["lines"]), "patterns;", len(inputs["fixed_stops"]), "stop occurrences;", len(bus_pairs), "supported ordered pairs")
display(pair_frame.groupby(["route_id", "line_name"]).agg(
    patterns=("line_id", "nunique"), ordered_pairs=("line_id", "size")).head(12))
''')
    md("""
## 2. Safe query reduction, without replacing native distances

For efficiency, a shortest-path calculation on **queried native road lengths**
provides lower bounds for access and egress. It includes full endpoint roads,
but omits nonnegative connector lengths and lane restrictions. Its distance is
therefore no larger than a legal native returned route. A pair can be skipped
only when this lower bound already exceeds a budget. All other feeder routes
were queried natively, even if another connection was already better.

The lower bounds are used only to prove exclusions. They never enter a reported
mileage result. Boundary margins below deliberately retain extra candidates.
The implementation and independent graph tests are in
`matching_bounds.py` and `tests/test_matching_bounds.py`.
""")
    code(inspect.getsource(analysis.candidate_lower_bound_mask))
    md("""
## 3. Exhaustive matching with native route distances

Among eligible pairs, sort by `(first + last mile, total passenger distance,
pattern ID, boarding occurrence, alighting occurrence)`. The first row wins.
The numeric tolerance preserves the strict α inequality. An explicit native
route-error response cannot qualify; a missing cached query raises an error.
""")
    code(inspect.getsource(analysis.select_connection))
    code('''
bus_array = pair_frame.bus_distance_m.to_numpy()
def candidate_table(origin, destination, alpha=ALPHA, detour=DETOUR_LIMIT):
    direct = distances[road_pair_key(origin, destination)]
    if direct is None or direct <= 0:
        return None, None, None
    lower_a = np.array([bounds["access"][origin][r] for r in pair_frame.board_road_id])
    lower_e = np.array([bounds["egress"][destination][r] for r in pair_frame.alight_road_id])
    keep = candidate_lower_bound_mask(direct, lower_a, lower_e, bus_array, alpha, detour)
    candidates = [bus_pairs[i] for i in np.flatnonzero(keep)]
    result = select_connection(direct, candidates, distances, origin, destination,
                               alpha, detour, return_candidates=True)
    return result, pd.DataFrame(result.pop("candidate_rows")), keep

unique_results, audit_rows = {}, []
for origin, destination in mapped[["origin_road_id", "destination_road_id"]].drop_duplicates().itertuples(index=False, name=None):
    result, frame, keep = candidate_table(origin, destination)
    key = road_pair_key(origin, destination)
    unique_results[key] = result
    if result is None:
        audit_rows.append({"od": key, "native_direct_available": False})
        continue
    # Independent pandas minimum verifies the explicit loop/tie ordering.
    if len(frame):
        independent_feeder = frame.access_m + frame.egress_m
        tolerance = max(1e-6, result["direct_m"] * 1e-9)
        independent_eligibility = ((frame.access_m > 1e-6) & (frame.egress_m > 1e-6)
            & (result["direct_m"] - independent_feeder > tolerance)
            & (ALPHA * result["direct_m"] - independent_feeder > tolerance)
            & ((independent_feeder + frame.bus_distance_m) / result["direct_m"] <= DETOUR_LIMIT + 1e-9))
        assert (frame.eligible == independent_eligibility).all()
    valid = frame[frame.eligible] if len(frame) else frame
    best = valid.sort_values(["feeder_m", "total_path_m", "line_id", "board_index", "alight_index"]).iloc[0] if len(valid) else None
    assert (best is None) == (result["selected"] is None)
    if best is not None:
        assert tuple(best[k] for k in ("line_id", "board_index", "alight_index")) == tuple(result["selected"][k] for k in ("line_id", "board_index", "alight_index"))
        assert result["selected_microtransit_m"] < ALPHA * result["direct_m"]
    assert result["selected_microtransit_m"] <= result["direct_m"]
    audit_rows.append({"od": key, "native_direct_available": True, "supported_pairs": len(keep),
                       "bound_excluded_pairs": int((~keep).sum()), "native_evaluated_pairs": len(frame),
                       "unreachable_pairs": int(keep.sum()) - len(frame), "eligible_pairs": result["eligible_pairs"]})

rows, unroutable = [], []
for trip in inputs["trips"]:
    result = unique_results[road_pair_key(trip["origin_road_id"], trip["destination_road_id"])]
    if result is None:
        unroutable.append(trip["id"])
    else:
        rows.append({**trip, **result})
results = pd.DataFrame(rows)
audit = pd.DataFrame(audit_rows)
display(audit.drop(columns="od").sum(numeric_only=True).to_frame("Distinct-OD audit totals"))
print("Additional native-unroutable requests:", len(unroutable))
assert len(results) + len(unroutable) == len(mapped)
''')
    md("""
## 4. Weekly and daily vehicle-mileage comparison

Each request contributes one direct vehicle route or two feeder vehicle routes.
Party size does **not** multiply vehicle mileage. Direct fallbacks remain in the
connecting-policy total. Both columns use the same OD cohort; there is no service
failure or changing denominator in this static comparison.
""")
    code('''
results["direct_miles"] = results.direct_m / METERS_PER_MILE
results["connecting_policy_miles"] = results.selected_microtransit_m / METERS_PER_MILE
results["saved_miles"] = results.direct_miles - results.connecting_policy_miles
results["uses_connection"] = results["mode"].eq("connecting")
summary = pd.DataFrame({"Door to door": [len(results), results.passengers.sum(), results.direct_miles.sum(), 0],
                        "Connecting policy": [len(results), results.passengers.sum(), results.connecting_policy_miles.sum(), results.uses_connection.sum()]},
                       index=["Requests", "Passengers", "Occupied vehicle miles", "Requests using bus connections"])
display(summary.round(3))
saving_percent = 100 * results.saved_miles.sum() / results.direct_miles.sum()
display(Markdown(f"**Occupied vehicle distance decreases by {results.saved_miles.sum():,.2f} miles ({saving_percent:.2f}%).**"))
daily_miles = results.groupby("trip_date").agg(requests=("id", "size"), connecting_requests=("uses_connection", "sum"),
    direct_miles=("direct_miles", "sum"), connecting_policy_miles=("connecting_policy_miles", "sum"), saved_miles=("saved_miles", "sum"))
display(daily_miles.round(3))
assert results.saved_miles.min() >= -1e-9
assert math.isclose(daily_miles.saved_miles.sum(), results.saved_miles.sum(), abs_tol=1e-8)
# Independent frequency aggregation: repeated observed ODs must count once per request.
counts = mapped.groupby(["origin_road_id", "destination_road_id"]).size()
weighted_direct = sum(n * unique_results[road_pair_key(o,d)]["direct_m"] for (o,d), n in counts.items()
                      if unique_results[road_pair_key(o,d)] is not None)
assert math.isclose(weighted_direct, results.direct_m.sum(), rel_tol=1e-12)
noncoincident = results[results.origin_id.ne(results.destination_id)]
different_roads = results[results.origin_road_id.ne(results.destination_road_id)]
display(pd.DataFrame({"All mapped native-routable requests": [len(results), results.direct_miles.sum(), results.connecting_policy_miles.sum()],
                     "Exclude coincident mapped endpoints": [len(noncoincident), noncoincident.direct_miles.sum(), noncoincident.connecting_policy_miles.sum()],
                     "Exclude all same-road endpoints": [len(different_roads), different_roads.direct_miles.sum(), different_roads.connecting_policy_miles.sum()]},
                    index=["Requests", "Direct route miles", "Connecting-policy route miles"]).round(3))
''')
    code('''
fig, axes = plt.subplots(1, 2, figsize=(12, 4.5))
daily_miles[["direct_miles", "connecting_policy_miles"]].rename(columns={"direct_miles": "Door to door", "connecting_policy_miles": "Connecting policy"}).plot.bar(ax=axes[0], color=["#233B50", "#368B79"])
axes[0].set(ylabel="Occupied vehicle miles", xlabel="Historical service date", title="Same observed trips, native route distances")
axes[0].tick_params(axis="x", rotation=45)
axes[1].scatter(results.direct_miles, results.connecting_policy_miles, c=np.where(results.uses_connection, "#368B79", "#777777"), s=12, alpha=.4)
maximum = results.direct_miles.max()
axes[1].plot([0,maximum], [0,maximum], color="#777777", linestyle="--", label="Direct fallback")
axes[1].plot([0,maximum], [0,ALPHA*maximum], color="#B23B3B", linestyle=":", label=f"alpha = {ALPHA:g}")
axes[1].set(xlabel="Direct route (miles)", ylabel="Selected microtransit routes (miles)", title="Every accepted connection falls below alpha")
axes[1].legend()
fig.tight_layout()
fig.savefig(OUTPUT / "historical_mileage_comparison.png", dpi=160)
plt.show()
''')
    md("""
## 5. Inspect a trip, competing stop pairs and the actual native paths

Change `EXAMPLE_ID` to any ID in `results`. The candidate table is ranked by the
selection rule; the winner must be its first eligible row. `native_path()`
returns the complete ordered native segment list and the raw-response location.
The figure draws physical road segments from the identical network; junction
connectors remain in native distance/path evidence. The bus segment is not drawn
as a fictitious straight road: its boarding/alighting stops and source trace ID
are identified in the tables.
""")
    code('''
example_pool = results.loc[results.uses_connection] if results.uses_connection.any() else results
if results.uses_connection.any():
    substantial_feeders = example_pool[example_pool.selected.map(lambda p: p["access_m"] >= 500 and p["egress_m"] >= 500)]
    if len(substantial_feeders):
        example_pool = substantial_feeders
EXAMPLE_ID = example_pool.sort_values("saved_miles", ascending=False).iloc[0]["id"]
example = results.set_index("id").loc[EXAMPLE_ID]
choice, alternatives, keep = candidate_table(example.origin_road_id, example.destination_road_id)
display(pd.Series({"request": EXAMPLE_ID, "source worksheet row": example.source_row,
    "date": example.trip_date, "direct miles": example.direct_miles,
    "selected feeder miles": example.connecting_policy_miles,
    "saved miles": example.saved_miles}).to_frame("Example"))
if len(alternatives):
    display(alternatives[["eligible", "line_name", "line_id", "board_stop_id", "alight_stop_id", "access_m", "egress_m", "feeder_m", "bus_distance_m", "feeder_ratio", "detour_ratio"]].head(15))
else:
    print("No native-evaluable candidates remain within the selected budgets; direct service applies.")

def native_path(origin_road, destination_road):
    return native["records"][road_pair_key(origin_road, destination_road)]

chosen = choice["selected"]
example_paths = {"Direct": native_path(example.origin_road_id, example.destination_road_id)}
if chosen is not None:
    example_paths.update({"First mile": native_path(example.origin_road_id, chosen["board_road_id"]),
                          "Last mile": native_path(chosen["alight_road_id"], example.destination_road_id)})
display(pd.DataFrame([{ "leg": label, **{k: record[k] for k in ("roadDistance", "connectorDistance", "distance", "raw_batch_file", "raw_response_index")},
                       "segments": len(record["segmentIds"])} for label, record in example_paths.items()]))
(OUTPUT / "example_native_routes.json").write_text(json.dumps(example_paths, indent=2), encoding="utf-8")
if chosen is not None:
    print("Selected fixed bus trace:", chosen["minimum_trace_run_id"], chosen["bus_distance_source"])
print("Complete native paths are available in example_paths and output/historical-matching-notebook/example_native_routes.json")
''')
    code('''
geometry = read_json(DATA / "route_geometry.json.gz")
points = {r["id"]: r for r in inputs["points"] + inputs["fixed_stops"]}
fig, axes = plt.subplots(1, 3, figsize=(15, 6))
colors = {"Direct": "#233B50", "First mile": "#D47728", "Last mile": "#368B79"}
markers = [("Origin", example.origin_id), ("Destination", example.destination_id)]
if chosen is not None:
    markers += [("Board bus", chosen["board_stop_id"]), ("Alight bus", chosen["alight_stop_id"])]
for ax, panel, legs, visible_markers in [
    (axes[0], "Whole direct route and both feeders", list(example_paths), {"Origin", "Destination", "Board bus", "Alight bus"}),
    (axes[1], "First-mile route detail", ["First mile"], {"Origin", "Board bus"}),
    (axes[2], "Last-mile route detail", ["Last mile"], {"Alight bus", "Destination"})]:
    if not any(leg in example_paths for leg in legs):
        ax.text(.5,.5,"Direct fallback: no feeder leg",ha="center",va="center",transform=ax.transAxes)
        ax.set_axis_off()
        continue
    for label in legs:
        if label not in example_paths:
            continue
        first = True
        for segment in example_paths[label]["segmentIds"]:
            if segment in geometry["shapes"]:
                shape = np.array(geometry["shapes"][segment]) / 1000
                ax.plot(shape[:,0], shape[:,1], color=colors[label], linewidth=2.5, alpha=.85, label=label if first else None)
                first = False
    for label, key in markers:
        if label not in visible_markers:
            continue
        p = points[key]
        ax.scatter(p["x"]/1000, p["y"]/1000, color="#B23B3B", s=30, zorder=5)
        above = label in {"Board bus", "Alight bus"}
        align_right = label in {"Destination", "Alight bus"}
        offset = (-8 if align_right else 8, 12 if above else -18)
        ax.annotate(label, (p["x"]/1000,p["y"]/1000), xytext=offset, textcoords="offset points", fontsize=9,
                    ha="right" if align_right else "left", arrowprops={"arrowstyle":"-", "color":"#555555", "linewidth":.6},
                    bbox={"facecolor":"white", "edgecolor":"none", "alpha":.8})
    ax.margins(.23)
    ax.set(title=panel, xlabel="Projected x (km)", ylabel="Projected y (km)")
    ax.set_aspect("equal", adjustable="datalim")
    ax.legend(fontsize=9, loc="best")
fig.suptitle(f"{EXAMPLE_ID}: native direct and feeder road routes", fontsize=14)
fig.tight_layout()
fig.savefig(OUTPUT / "example_routes.png", dpi=160)
plt.show()
''')
    md("""
## 6. Compare with the existing Python matcher

This reference runs the production `IntermodalPlanner` on the same exact mapped
historical points and the same supported bus patterns. Its distance oracle uses
clipped endpoint geometry and omits explicit connector lengths. It is kept
separate from the native-query comparison. Differences in selected stop pairs
can follow from this change in distances even though the matching rule is the
same. The reference is saved at the collection budgets; changing ALPHA above
does not recalculate this separate stored reference.
""")
    code('''
python_reference = read_json(DATA / "python_planner_reference.json.gz")
assert python_reference["input_sha256"] == sha256(DATA / "matching_inputs.json.gz")
py_rows = pd.DataFrame([{ "id": r["id"], "direct_m": r["plan"]["direct_distance_m"],
                         "selected_m": r["plan"]["planned_microtransit_distance_m"],
                         "connecting": r["plan"]["mode"] == "intermodal",
                         "line_id": r["plan"].get("line_id"),
                         "board_stop_id": r["plan"].get("board_stop_id"),
                         "alight_stop_id": r["plan"].get("alight_stop_id")}
                        for r in python_reference["rows"]])
display(pd.DataFrame({f"Production Python geometry (alpha={python_reference['alpha']})":
    [len(py_rows), py_rows.connecting.sum(), py_rows.direct_m.sum()/METERS_PER_MILE, py_rows.selected_m.sum()/METERS_PER_MILE],
    f"Native query distances (alpha={ALPHA})":
    [len(results), results.uses_connection.sum(), results.direct_miles.sum(), results.connecting_policy_miles.sum()]},
    index=["Requests", "Connecting requests", "Direct route miles", "Selected microtransit route miles"]).round(3))
if ALPHA == python_reference["alpha"] and DETOUR_LIMIT == python_reference["detour"]:
    python_by_id = py_rows.set_index("id")
    changed = []
    for row in rows:
        old = python_by_id.loc[row["id"]]
        new = row["selected"] or {}
        old_pair = tuple(None if pd.isna(old[k]) else old[k] for k in ("line_id", "board_stop_id", "alight_stop_id"))
        new_pair = tuple(new.get(k) for k in ("line_id", "board_stop_id", "alight_stop_id"))
        if old_pair != new_pair:
            changed.append(row["id"])
    print("Requests with a different selected connection/fallback:", len(changed))
''')
    md("""
## 7. Why the previous fleet experiment increased mileage

The following is the **previous simulated week**, not the historical cohort
above: 900 generated requests from an annual profile, 20 taxis, seed 42. It is
shown only to reconcile the earlier fleet totals. Its original matcher used
Python projected distances; this notebook uses native query distances.

The eligibility rule limits **occupied first- and last-mile distance**. It does
not limit the empty distance of whichever available taxi is assigned to each
pickup. A connection generally creates two separate taxi assignments, and the
taxi serving the last mile may be far from the alighting stop. Parking while
unassigned eliminates cruising, but it does not eliminate those pickup routes.
""")
    code('''
fleet = read_json(DATA / "fleet_mileage_reference.json")
fleet_rows = []
for scenario, trial in fleet["scenarios"].items():
    for row in trial["categories"]:
        fleet_rows.append({"scenario": scenario, "category": row["label"], "miles": row["distance_miles"], "legs": row["completed_legs"]})
fleet_frame = pd.DataFrame(fleet_rows)
fleet_miles = fleet_frame.pivot(index="category", columns="scenario", values="miles")
fleet_miles["change"] = fleet_miles.intermodal - fleet_miles.baseline
display(fleet_miles.round(2))
display(fleet_frame[fleet_frame.category.eq("Driving to pickup")][["scenario", "legs", "miles"]])
assert math.isclose(fleet_miles["change"].sum(), 857.724613, abs_tol=.001)
display(Markdown("The extra pickup mileage outweighs the occupied-mileage and charging-mileage savings. This does not contradict the per-trip feeder-distance rule."))
''')
    md(r"""
## 8. Collect the results and refresh native evidence

The CSV below contains every retained historical request, its direct distance,
selected pattern/stops and separate first/bus/last distances. Bus distance is
recorded for inspection but excluded from selected microtransit mileage.

To re-query METS-R from PowerShell:
```powershell
.\output\metsr_live_venv\Scripts\python.exe -m demo.transit_dashboard.matching_analysis `
  --collect-native --alpha 0.75 --detour 1.5
.\output\metsr_live_venv\Scripts\python.exe -m demo.transit_dashboard.verify_matching_evidence
```
The cache validates input/network/native/query-code fingerprints. If those
change, choose a fresh data directory or preserve/rename the old cache before
refreshing; incompatible evidence is never silently reused.

The earlier fleet comparison is kept unchanged. This notebook verifies spatial
matching and occupied-route accounting; it does not calibrate dispatch or
forecast a fleet-mileage benefit.
""")
    code('''
export = results[["id", "source_row", "trip_date", "passengers", "origin_road_id", "destination_road_id", "mode", "direct_m", "selected_microtransit_m", "saved_m", "direct_miles", "connecting_policy_miles"]].copy()
for column in ["line_id", "route_id", "board_stop_id", "alight_stop_id", "access_m", "egress_m", "bus_distance_m", "feeder_ratio", "detour_ratio"]:
    export[column] = results.selected.map(lambda value: value.get(column) if isinstance(value, dict) else None)
export.to_csv(DATA / "trip_comparison.csv", index=False)
daily_miles.to_csv(DATA / "daily_comparison.csv")
audit.to_csv(DATA / "matching_audit.csv", index=False)
notebook_summary = {"alpha": ALPHA, "detour_limit": DETOUR_LIMIT, "historical_start": inputs["date_start"], "historical_end": inputs["date_end"],
    "source_completed_requests": len(hist), "mapped_requests": len(mapped), "native_routable_requests": len(results),
    "connecting_requests": int(results.uses_connection.sum()), "connecting_passengers": int(results.loc[results.uses_connection,"passengers"].sum()),
    "direct_vehicle_miles": float(results.direct_miles.sum()), "connecting_policy_vehicle_miles": float(results.connecting_policy_miles.sum()),
    "saved_vehicle_miles": float(results.saved_miles.sum()), "saved_percent": float(saving_percent),
    "native_route_count": native["route_count"], "source_workbook_sha256": source["source"]["sha256"]}
(DATA / "notebook_summary.json").write_text(json.dumps(notebook_summary, indent=2), encoding="utf-8")
display(pd.Series(notebook_summary).to_frame("Computed results"))
print("Saved trip_comparison.csv, daily_comparison.csv, matching_audit.csv and notebook_summary.json")
''')
    notebook = nbf.v4.new_notebook(cells=cells, metadata={"kernelspec": {"display_name": "Python 3", "language": "python", "name": "python3"},
        "language_info": {"name": "python", "version": "3.12"}})
    path = Path(__file__).with_name("historical_matching_alpha075.ipynb")
    nbf.validate(notebook)
    nbf.write(notebook, path)
    print(path)


if __name__ == "__main__":
    main()
