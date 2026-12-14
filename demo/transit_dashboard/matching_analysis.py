"""Historical OD distance audit, separate from vehicle dispatch simulation.

All taxi distances used in the matching result come from saved native METS-R
route queries. The Python planner is an explicitly separate diagnostic.
"""
from __future__ import annotations

from collections import Counter
import gzip
import hashlib
import json
import math
from pathlib import Path

HERE = Path(__file__).resolve().parent
DEFAULT_DATA = HERE / "baseline_data" / "matching_week"
METERS_PER_MILE = 1609.344


def read_json(path):
    path = Path(path)
    opener = gzip.open if path.suffix == ".gz" else open
    with opener(path, "rt", encoding="utf-8") as stream:
        return json.load(stream)


def write_json(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    opener = gzip.open if path.suffix == ".gz" else open
    with opener(path, "wt", encoding="utf-8") as stream:
        json.dump(data, stream, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
        stream.write("\n")


def sha256(path):
    result = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            result.update(chunk)
    return result.hexdigest()


def road_pair_key(origin, destination):
    return json.dumps([str(origin), str(destination)], separators=(",", ":"))


def enumerate_bus_pairs(stops, lines):
    """All distinct ordered occurrences supported by at least one source run.

    Minimize along-run trace distance separately for each line/stop occurrence.
    No departure time, nearest-stop cutoff or waiting-time screen is applied.
    These bus distances constrain passenger detour, not taxi vehicle mileage.
    """
    stops = {str(stop["id"]): stop for stop in stops}
    candidates = []
    for line in sorted(lines, key=lambda row: row["id"]):
        ordered = list(map(str, line["stops"]))
        best = {}
        for run in line.get("schedule", []):
            positions, cursor = [], 0
            for stop_id in run.get("stop_ids", ordered):
                index = ordered.index(str(stop_id), cursor)
                positions.append(index)
                cursor = index + 1
            for local_i, i in enumerate(positions[:-1]):
                for local_j in range(local_i + 1, len(positions)):
                    j = positions[local_j]
                    distance = run["arrival_distance_m"][local_j] - run["departure_distance_m"][local_i]
                    if math.isfinite(distance) and distance > 1e-6:
                        record = (float(distance), str(run["trip_id"]), run.get("source_kind", "unknown"))
                        if (i, j) not in best or record < best[i, j]:
                            best[i, j] = record
        for (i, j), (distance, run_id, kind) in sorted(best.items()):
            board, alight = stops[ordered[i]], stops[ordered[j]]
            if ordered[i] == ordered[j] or board.get("zone_id") is not None and board.get("zone_id") == alight.get("zone_id"):
                continue
            candidates.append({"line_id": str(line["id"]), "route_id": str(line["route_id"]),
                "line_name": line.get("name", str(line["id"])), "direction_id": line.get("direction_id"),
                "board_index": i, "alight_index": j, "board_stop_id": ordered[i],
                "alight_stop_id": ordered[j], "board_road_id": str(board["road_id"]),
                "alight_road_id": str(alight["road_id"]), "bus_distance_m": distance,
                "minimum_trace_run_id": run_id, "bus_distance_source": kind})
    return candidates


def prepare_inputs(context, data_dir=DEFAULT_DATA, max_snap_m=500):
    """Keep exact observed OD coordinates; project and snap without zone bins."""
    from .baseline import _projector, _RoadSnapper, _main_component
    data_dir = Path(data_dir)
    historical = read_json(data_dir / "historical_trips.json")
    roads = context["template_service"].road_index
    network = context["source_paths"]["network"]
    projector = _projector(network)
    snapper = _RoadSnapper(_main_component(roads), max_snap_m)
    points, coordinate_ids, failed = {}, {}, {}
    trips, excluded = [], []
    for row in historical["trips"]:
        point_ids, reason = [], None
        for role, prefix in (("origin", "pickup"), ("destination", "dropoff")):
            coordinate = (float(row[f"{prefix}_lon"]), float(row[f"{prefix}_lat"]))
            if coordinate not in coordinate_ids and coordinate not in failed:
                try:
                    x, y = projector.transform(*coordinate, errcheck=True)
                    snapped = snapper.snap(x, y)
                    if snapped["distance_m"] > max_snap_m:
                        raise ValueError("beyond_max_snap_distance")
                    identifier = "historical-" + hashlib.sha256(repr(coordinate).encode()).hexdigest()[:16]
                    coordinate_ids[coordinate] = identifier
                    points[identifier] = {"id": identifier, "name": identifier,
                        "kind": "historical_endpoint", "road_id": str(snapped["road_id"]),
                        "x": snapped["x"], "y": snapped["y"], "source_lon": coordinate[0],
                        "source_lat": coordinate[1], "snap_distance_m": snapped["distance_m"]}
                except (ValueError, OverflowError) as error:
                    failed[coordinate] = str(error)
            if coordinate in failed:
                reason = f"unmapped_{role}"
                break
            point_ids.append(coordinate_ids[coordinate])
        if reason:
            excluded.append({"id": row["id"], "trip_date": row["trip_date"], "reason": reason,
                             "passengers": row["passengers"]})
            continue
        origin, destination = point_ids
        trips.append({**row, "origin_id": origin, "destination_id": destination,
                      "origin_road_id": points[origin]["road_id"],
                      "destination_road_id": points[destination]["road_id"]})
    scenario = context["bundle"]["scenario"]
    fixed = [dict(stop) for stop in scenario["stops"] if stop["kind"] == "fixed_transit"]
    pairs = enumerate_bus_pairs(fixed, scenario["lines"])
    retained_ids = {trip[key] for trip in trips for key in ("origin_id", "destination_id")}
    result = {"schema_version": 1, "kind": "historical_matching_inputs",
        "historical_sha256": sha256(data_dir / "historical_trips.json"),
        "date_start": historical["date_start"], "date_end": historical["date_end"],
        "source_hashes": context["source_hashes"],
        "bus_geometry_period": {"start": context["bundle"]["metadata"]["service_date"], "days": 7},
        "max_snap_m": max_snap_m, "zone_aggregation": False,
        "trips": trips, "points": [points[key] for key in sorted(retained_ids)],
        "fixed_stops": fixed, "lines": scenario["lines"], "bus_pairs": pairs,
        "excluded": excluded, "counts": {"source_trips": len(historical["trips"]),
            "mapped_trips": len(trips), "mapped_passengers": sum(row["passengers"] for row in trips),
            "excluded": dict(Counter(row["reason"] for row in excluded)),
            "unique_native_direct_road_pairs": len({(r["origin_road_id"], r["destination_road_id"]) for r in trips}),
            "unique_origin_roads": len({r["origin_road_id"] for r in trips}),
            "unique_destination_roads": len({r["destination_road_id"] for r in trips}),
            "fixed_stops": len(fixed), "ordered_bus_pairs": len(pairs)}}
    write_json(data_dir / "matching_inputs.json.gz", result)
    return result


def candidate_lower_bound_mask(direct_m, access_bounds, egress_bounds, bus_distances,
                               alpha=.75, detour=1.5):
    """Conservative: keep boundary cases for exact native checks later."""
    import numpy as np
    feeder = np.asarray(access_bounds) + np.asarray(egress_bounds)
    margin = max(1e-5, direct_m * 1e-8)
    return (feeder <= alpha * direct_m + margin) & (feeder + bus_distances <= detour * direct_m + margin)


def select_connection(direct_m, candidates, native_distances, origin_road, destination_road,
                      alpha=.75, detour=1.5, *, return_candidates=False):
    """Exhaustive minimum across supplied candidates, matching dashboard ties.

    Callers may remove pairs ONLY with proved lower bounds. Missing native
    answers are an error, never fabricated zero miles or automatic fallback.
    """
    if not math.isfinite(direct_m) or direct_m <= 0:
        raise ValueError("Direct native distance must be positive and finite")
    if not math.isfinite(alpha) or not 0 <= alpha <= 1 or not math.isfinite(detour) or detour < 1:
        raise ValueError("Alpha must be in [0,1] and detour must be finite and at least 1")
    tolerance = max(1e-6, direct_m * 1e-9)
    rows = []
    for pair in candidates:
        access = native_distances[road_pair_key(origin_road, pair["board_road_id"])]
        egress = native_distances[road_pair_key(pair["alight_road_id"], destination_road)]
        if access is None or egress is None:
            continue
        if not all(math.isfinite(v) and v >= 0 for v in (access, egress, pair["bus_distance_m"])):
            raise ValueError("Native and bus route distances must be finite and nonnegative")
        feeder = access + egress
        total = feeder + pair["bus_distance_m"]
        eligible = (access > 1e-6 and egress > 1e-6
                    and direct_m - feeder > tolerance
                    and alpha * direct_m - feeder > tolerance
                    and total / direct_m <= detour + 1e-9)
        rows.append({**pair, "access_m": access, "egress_m": egress,
                     "feeder_m": feeder, "total_path_m": total,
                     "feeder_ratio": feeder / direct_m, "detour_ratio": total / direct_m,
                     "eligible": bool(eligible)})
    eligible_rows = [row for row in rows if row["eligible"]]
    eligible_rows.sort(key=lambda r: (r["feeder_m"], r["total_path_m"], r["line_id"], r["board_index"], r["alight_index"]))
    best = eligible_rows[0] if eligible_rows else None
    result = {"mode": "connecting" if best else "direct", "direct_m": direct_m,
        "selected_microtransit_m": best["feeder_m"] if best else direct_m,
        "saved_m": direct_m - best["feeder_m"] if best else 0.0,
        "native_evaluated_pairs": len(rows), "eligible_pairs": len(eligible_rows),
        "selected": best}
    if return_candidates:
        result["candidate_rows"] = sorted(rows, key=lambda r: (not r["eligible"], r["feeder_m"],
            r["total_path_m"], r["line_id"], r["board_index"], r["alight_index"]))
    return result


def aggregate_matches(matches):
    """One vehicle trip per original request; never passenger-weight vehicle miles."""
    direct = sum(row["direct_m"] for row in matches)
    selected = sum(row["selected_microtransit_m"] for row in matches)
    return {"requests": len(matches), "passengers": sum(row["passengers"] for row in matches),
        "connecting_requests": sum(row["mode"] == "connecting" for row in matches),
        "connecting_passengers": sum(row["passengers"] for row in matches if row["mode"] == "connecting"),
        "direct_vehicle_miles": direct / METERS_PER_MILE,
        "connecting_policy_vehicle_miles": selected / METERS_PER_MILE,
        "saved_vehicle_miles": (direct - selected) / METERS_PER_MILE,
        "saved_fraction": (direct - selected) / direct if direct else None}


def collect_native_routes(context, inputs, data_dir=DEFAULT_DATA, alpha=.75, detour=1.5):
    """Query every native feeder needed by any conservatively eligible pair.

    There is no nearest-K or best-so-far pruning. Every excluded candidate has
    a shortest-native-physical-distance lower bound that violates a budget.
    Thus replay can independently enumerate all remaining pairs and verify the
    chosen minimum; lowering alpha within this snapshot is supported offline.
    """
    import numpy as np
    from .matching_bounds import NativeRouteLowerBounds, verify_native_route_bound
    from .matching_routes import NativeRouteCollector
    data_dir = Path(data_dir)
    candidate_rows = inputs["bus_pairs"]
    board_roads = np.asarray([row["board_road_id"] for row in candidate_rows], dtype=object)
    alight_roads = np.asarray([row["alight_road_id"] for row in candidate_rows], dtype=object)
    bus = np.asarray([row["bus_distance_m"] for row in candidate_rows], dtype=float)
    od_pairs = sorted({(row["origin_road_id"], row["destination_road_id"]) for row in inputs["trips"]})
    fixed_roads = sorted(set(board_roads) | set(alight_roads))
    def specification(pair):
        return {"id": road_pair_key(*pair), "origin": {"road_id": pair[0]}, "destination": {"road_id": pair[1]}}
    print(f"Collecting native direct routes for {len(od_pairs)} distinct historical OD pairs", flush=True)
    with NativeRouteCollector(context, data_dir / "native_routes", batch_size=128, resume=True) as oracle:
        records = oracle.query_road_pairs([specification(pair) for pair in od_pairs])
        print("Querying native topology and constructing conservative physical-length bounds", flush=True)
        snapshot = oracle.snapshot_topology()
        bounds = NativeRouteLowerBounds.from_records(snapshot["records"], cache_size=8)
        access_bounds, egress_bounds = {}, {}
        destination_roads = sorted({pair[1] for pair in od_pairs})
        for origin in sorted({pair[0] for pair in od_pairs}):
            access_bounds[origin] = bounds.from_origin(origin, sorted(set(fixed_roads) | set(destination_roads)))
        for destination in destination_roads:
            egress_bounds[destination] = bounds.to_destination(fixed_roads, destination)
        write_json(data_dir / "native_lower_bounds.json.gz", {
            "schema_version": 1, "available": bounds.available, "backend": bounds.backend,
            "definition": "Shortest sum of queried native physical road lengths, full endpoint roads; connectors and restrictions omitted conservatively",
            "access": access_bounds, "egress": egress_bounds,
            "topology_metadata": snapshot["metadata"]})
        needed, screening = set(), {}
        for origin, destination in od_pairs:
            key = road_pair_key(origin, destination)
            direct = records[key]["distance"]
            if direct is None or direct <= 0:
                screening[key] = {"status": "unroutable_direct", "candidate_count": len(candidate_rows), "kept": 0}
                continue
            a = np.fromiter((access_bounds[origin][road] for road in board_roads), dtype=float)
            e = np.fromiter((egress_bounds[destination][road] for road in alight_roads), dtype=float)
            mask = candidate_lower_bound_mask(direct, a, e, bus, alpha, detour)
            for road in set(board_roads[mask]):
                needed.add((origin, road))
            for road in set(alight_roads[mask]):
                needed.add((road, destination))
            screening[key] = {"status": "ready", "candidate_count": len(candidate_rows), "kept": int(mask.sum()),
                              "pruned_by_proved_budget_lower_bound": int((~mask).sum())}
        print(f"Native bound screening retains {len(needed)} distinct directed feeder routes; no nearest-stop cutoff", flush=True)
        records.update(oracle.query_road_pairs([specification(pair) for pair in sorted(needed)]))
        for key, record in records.items():
            if record["distance"] is None:
                continue
            origin, destination = json.loads(key)
            lower = (access_bounds[origin][destination] if origin in access_bounds and destination in access_bounds[origin]
                     else egress_bounds[destination][origin])
            verify_native_route_bound(lower, record)
            assert record["native_origin_road_id"] == origin and record["native_destination_road_id"] == destination
        write_json(data_dir / "native_route_table.json.gz", {"schema_version": 1,
            "alpha_max": alpha, "detour_max": detour, "input_sha256": sha256(data_dir / "matching_inputs.json.gz"),
            "records": records, "screening": screening,
            "distance_definition": "METS-R taxi-access routing-weight-minimizing returned route distance; full endpoint roads and connectors",
            "route_count": len(records), "native_tick": oracle.client.query_tick()})
        segment_ids = {segment for record in records.values() for segment in record["segmentIds"]}
        road_index = context["template_service"].road_index
        write_json(data_dir / "route_geometry.json.gz", {
            "network_sha256": context["source_hashes"]["network"],
            "definition": "Projected physical road shapes from the identical bundled SUMO network; native connector IDs without physical shapes remain in full route evidence",
            "shapes": {key: road_index[key]["shape"] for key in sorted(segment_ids) if key in road_index},
            "segments_without_physical_shape": sorted(segment_ids - road_index.keys())})
    return records


def recompute_matches(data_dir=DEFAULT_DATA, alpha=.75, detour=1.5):
    """Re-evaluate the matching policy from the saved native route evidence."""
    import numpy as np
    data_dir = Path(data_dir)
    inputs = read_json(data_dir / "matching_inputs.json.gz")
    table = read_json(data_dir / "native_route_table.json.gz")
    bounds = read_json(data_dir / "native_lower_bounds.json.gz")
    if not 0 <= alpha <= table["alpha_max"] or not 1 <= detour <= table["detour_max"]:
        raise ValueError("Requested budgets exceed the collected cache; rerun collection with the larger budgets")
    if table["input_sha256"] != sha256(data_dir / "matching_inputs.json.gz"):
        raise ValueError("Historical inputs changed after native collection")
    distances = {key: row["distance"] for key, row in table["records"].items()}
    pairs = inputs["bus_pairs"]
    bus = np.array([row["bus_distance_m"] for row in pairs])
    unique, matches, excluded = {}, [], []
    for trip in inputs["trips"]:
        origin, destination = trip["origin_road_id"], trip["destination_road_id"]
        key = road_pair_key(origin, destination)
        if key not in unique:
            direct = distances[key]
            if direct is None or direct <= 0:
                unique[key] = None
            else:
                a = np.array([bounds["access"][origin][r["board_road_id"]] for r in pairs])
                e = np.array([bounds["egress"][destination][r["alight_road_id"]] for r in pairs])
                mask = candidate_lower_bound_mask(direct, a, e, bus, alpha, detour)
                kept = [pairs[i] for i in np.flatnonzero(mask)]
                result = select_connection(direct, kept, distances, origin, destination, alpha, detour)
                result["total_supported_pairs"] = len(pairs)
                result["lower_bound_pruned_pairs"] = int((~mask).sum())
                result["native_unreachable_pairs"] = len(kept) - result["native_evaluated_pairs"]
                unique[key] = result
        if unique[key] is None:
            excluded.append({"id": trip["id"], "reason": "native_direct_unreachable_or_nonpositive"})
        else:
            matches.append({"id": trip["id"], "source_row": trip["source_row"], "trip_date": trip["trip_date"],
                "passengers": trip["passengers"], "origin_id": trip["origin_id"], "destination_id": trip["destination_id"],
                "origin_road_id": origin, "destination_road_id": destination, **unique[key]})
    return {"schema_version": 1, "alpha": alpha, "detour": detour,
        "summary": aggregate_matches(matches), "matches": matches, "excluded_native_routes": excluded,
        "sources": {name: sha256(data_dir / name) for name in ("historical_trips.json", "matching_inputs.json.gz",
            "native_route_table.json.gz", "native_lower_bounds.json.gz")}}


def collect_python_reference(context, inputs, data_dir=DEFAULT_DATA, alpha=.75, detour=1.5):
    """Same historical points and rule, but the production Python distance oracle."""
    from demo.transit_dashboard.helpers.transit_intermodal import IntermodalPlanner
    print("Computing separate production-Python-planner reference on the same observed OD cohort", flush=True)
    planner = IntermodalPlanner(inputs["fixed_stops"] + inputs["points"], inputs["lines"],
        context["template_service"].road_index, feeder_distance_ratio_limit=alpha,
        detour_ratio_limit=detour, connection_selection="distance_only", max_bus_wait_seconds=None)
    unique, rows = {}, []
    for trip in inputs["trips"]:
        key = trip["origin_id"], trip["destination_id"]
        if key not in unique:
            unique[key] = planner.plan(*key, request_seconds=0)
        rows.append({"id": trip["id"], "passengers": trip["passengers"], "plan": unique[key]})
    result = {"schema_version": 1, "alpha": alpha, "detour": detour,
        "description": "Production IntermodalPlanner on exact mapped historical points; clipped endpoint geometry, not native route-query distances",
        "module_sha256": sha256(HERE.parents[1] / "demo/transit_dashboard/helpers/transit_intermodal.py"),
        "input_sha256": sha256(Path(data_dir) / "matching_inputs.json.gz"), "rows": rows}
    write_json(Path(data_dir) / "python_planner_reference.json.gz", result)
    return result


def main():
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, default=DEFAULT_DATA)
    parser.add_argument("--collect-native", action="store_true")
    parser.add_argument("--alpha", type=float, default=.75)
    parser.add_argument("--detour", type=float, default=1.5)
    args = parser.parse_args()
    if args.collect_native:
        from .experiment import prepare_context
        context = prepare_context(service_date="2025-02-18", duration_seconds=604800,
                                  preview=False, bus_supply="observed", gps_gap_policy="timetable")
        inputs = prepare_inputs(context, args.data_dir)
        collect_native_routes(context, inputs, args.data_dir, args.alpha, args.detour)
        collect_python_reference(context, inputs, args.data_dir, args.alpha, args.detour)
    result = recompute_matches(args.data_dir, args.alpha, args.detour)
    write_json(args.data_dir / "matching_results.json.gz", result)
    print(json.dumps(result["summary"], indent=2), flush=True)


if __name__ == "__main__":
    main()
