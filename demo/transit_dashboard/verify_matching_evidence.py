"""Verify a historical matching result against its saved native evidence.

This is an offline, read-only audit except for its new audit JSON. It makes no
native requests and does not replace routes with lower-bound distances.
"""
from __future__ import annotations

from collections import Counter
from datetime import datetime, timezone
import gzip
import hashlib
import json
import math
import os
from pathlib import Path
from demo import HPC_ROOT

from .matching_bounds import NativeRouteLowerBounds, verify_native_route_bound
from .helpers.source_provenance import verify_recorded_source

DEFAULT_DATA = Path(__file__).resolve().parent / "baseline_data/matching_week"
METERS_PER_MILE = 1609.344


def _read(path):
    path = Path(path)
    with (gzip.open if path.suffix == ".gz" else open)(path, "rt", encoding="utf-8") as stream:
        return json.load(stream)


def _sha(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def _require(condition, detail):
    if not condition:
        raise ValueError(detail)


def _close(actual, expected, detail, *, atol=1e-6, rtol=1e-9):
    _require(math.isfinite(actual) and math.isfinite(expected)
             and math.isclose(actual, expected, abs_tol=atol, rel_tol=rtol), detail)


def _pair(origin, destination):
    return json.dumps([str(origin), str(destination)], separators=(",", ":"))


def _verify_topology(snapshot, identity, tick):
    """Normalize raw pages independently of the collector's client helper."""
    _require(snapshot["identity_sha256"] == _digest(identity), "Topology identity differs")
    metadata = snapshot["metadata"]
    _require(metadata["tick"] == tick, "Topology tick differs")
    _require(metadata["network_sha256"] == identity["source_hashes"]["network"], "Topology network differs")
    normalized, expected_offset, expected_total = [], 0, None
    for page in snapshot["raw_pages"]:
        _require(page.get("status") == "ok" and page["offset"] == expected_offset, "Invalid native topology page")
        _require(page["tick"] == tick and page["topologyVersion"] == metadata["topologyVersion"],
                 "Native topology page state differs")
        if expected_total is None:
            expected_total = page["total"]
        _require(expected_total == page["total"] and page["count"] == len(page["data"]), "Topology page counts differ")
        for raw in page["data"]:
            row = dict(zip(page["schema"], raw)) if isinstance(raw, list) else raw
            record = {"segmentId": str(row["roadId"]),
                      "downstreamIds": list(map(str, row.get("downstreamRoadId") or [])),
                      "length": float(row["length"])}
            if row.get("centerX") is not None and row.get("centerY") is not None:
                record.update(centerX=row["centerX"], centerY=row["centerY"])
            normalized.append(record)
        expected_offset += page["count"]
    _require(expected_offset == expected_total == metadata["count"], "Topology snapshot is incomplete")
    _require(normalized == snapshot["records"], "Normalized topology differs from its raw native pages")
    _require(len({row["segmentId"] for row in normalized}) == len(normalized), "Duplicate topology road ID")
    return normalized


def _verify_batch(batch, filename, identity_sha, tick):
    """Return canonical rows only after checking original JSON response rows."""
    _require(batch["identity_sha256"] == identity_sha and batch["native_tick"] == tick, "Native batch identity/tick differs")
    query, response = batch["query"], batch["raw_response"]
    _require(response.get("status", "ok") == "ok", "Failed native response batch")
    _require(response.get("messageType") == query["messageType"], "Native response method differs")
    _require(len(query["data"]) == len(response["data"]) == len(batch["records"]), "Native batch correlation differs")
    records = {}
    for index, (parameters, raw, row) in enumerate(zip(query["data"], response["data"], batch["records"])):
        key = _digest({"method": query["messageType"], "parameters": parameters})
        _require(row["cache_key"] == key and row["query_parameters"] == parameters, "Native cache request identity differs")
        _require(row["query_method"] == query["messageType"] and row["native_tick"] == tick, "Native row method/tick differs")
        _require(row["raw_batch_file"] == filename and row["raw_response_index"] == index, "Native row raw-response pointer differs")
        path = raw.get("segmentIds") if isinstance(raw, dict) else None
        if not path:
            _require(raw == "error" or isinstance(raw, dict) and raw.get("status") == "error", "Native missing path has no explicit error")
            _require(row["distance"] is None and not row["segmentIds"] and row["native_result"] == raw,
                     "Native error row was changed")
        else:
            _require(row["status"] == "ok", "Native valid path was relabeled")
            for field, value in raw.items():
                if field != "status":
                    _require(row.get(field) == value, f"Canonical route differs from raw response: {field}")
            verify_native_route_bound(0, row)
            if query["messageType"] == "routesBwRoads":
                _require(path[0] == parameters["originRoadId"] and path[-1] == parameters["destinationRoadId"],
                         "Native raw path endpoints differ from requested roads")
                _require(row["native_origin_road_id"] == path[0] and row["native_destination_road_id"] == path[-1],
                         "Canonical native endpoint metadata differs")
        records[key] = row
    return records


def _verify_bus_pairs(inputs):
    """Exhaustively rebuild source-supported occurrence pairs, independently."""
    stops = {str(row["id"]): row for row in inputs["fixed_stops"]}
    expected = {}
    for line in inputs["lines"]:
        ordered = list(map(str, line["stops"]))
        for run in line.get("schedule", []):
            cursor, occurrences = 0, []
            for stop in run.get("stop_ids", ordered):
                while cursor < len(ordered) and ordered[cursor] != str(stop):
                    cursor += 1
                _require(cursor < len(ordered), "Source run is not an ordered pattern subsequence")
                occurrences.append(cursor)
                cursor += 1
            for left in range(len(occurrences)):
                for right in range(left + 1, len(occurrences)):
                    i, j = occurrences[left], occurrences[right]
                    board, alight = stops[ordered[i]], stops[ordered[j]]
                    if ordered[i] == ordered[j] or (board.get("zone_id") is not None and board["zone_id"] == alight.get("zone_id")):
                        continue
                    distance = float(run["arrival_distance_m"][right]) - float(run["departure_distance_m"][left])
                    if not math.isfinite(distance) or distance <= 1e-6:
                        continue
                    key = str(line["id"]), i, j
                    value = distance, str(run["trip_id"]), run.get("source_kind", "unknown")
                    if key not in expected or value < expected[key][0]:
                        expected[key] = value, ordered[i], ordered[j], str(board["road_id"]), str(alight["road_id"])
    actual = {}
    for pair in inputs["bus_pairs"]:
        key = pair["line_id"], pair["board_index"], pair["alight_index"]
        _require(key not in actual, "Duplicate matching stop-occurrence pair")
        actual[key] = ((pair["bus_distance_m"], pair["minimum_trace_run_id"], pair["bus_distance_source"]),
                       pair["board_stop_id"], pair["alight_stop_id"], pair["board_road_id"], pair["alight_road_id"])
    _require(actual == expected, "Bus pair universe/minimum trace differs from source runs")
    return len(actual)


def _independent_matching(inputs, table, lower, result):
    """Recompute all budget screens and minima without importing the matcher."""
    import numpy as np
    alpha, detour = result["alpha"], result["detour"]
    _require(0 <= alpha <= table["alpha_max"] <= 1 and 1 <= detour <= table["detour_max"], "Matching budgets exceed cache coverage")
    pairs, native = inputs["bus_pairs"], table["records"]
    board = sorted({row["board_road_id"] for row in pairs})
    alight = sorted({row["alight_road_id"] for row in pairs})
    board_index, alight_index = {r: i for i, r in enumerate(board)}, {r: i for i, r in enumerate(alight)}
    bi = np.array([board_index[row["board_road_id"]] for row in pairs])
    ai = np.array([alight_index[row["alight_road_id"]] for row in pairs])
    bus = np.array([row["bus_distance_m"] for row in pairs])
    unique, audit_rows = {}, []
    for origin, destination in sorted({(r["origin_road_id"], r["destination_road_id"]) for r in inputs["trips"]}):
        key = _pair(origin, destination)
        direct = native[key]["distance"]
        if direct is None or direct <= 0:
            unique[key] = None
            audit_rows.append({"od": key, "direct_available": False})
            continue
        lower_a = np.array([lower["access"][origin][road] for road in board])[bi]
        lower_e = np.array([lower["egress"][destination][road] for road in alight])[ai]
        margin = max(1e-5, direct * 1e-8)
        keep = (lower_a + lower_e <= alpha * direct + margin) & (lower_a + lower_e + bus <= detour * direct + margin)
        surviving = np.flatnonzero(keep)
        required_board, required_alight = set(bi[keep]), set(ai[keep])
        access, egress = np.full(len(board), math.inf), np.full(len(alight), math.inf)
        for index in required_board:
            value = native[_pair(origin, board[index])]["distance"]
            access[index] = math.inf if value is None else value
        for index in required_alight:
            value = native[_pair(alight[index], destination)]["distance"]
            egress[index] = math.inf if value is None else value
        evaluated, eligible, best = 0, [], None
        tolerance = max(1e-6, direct * 1e-9)
        for index in surviving:
            a, e = float(access[bi[index]]), float(egress[ai[index]])
            if not math.isfinite(a) or not math.isfinite(e):
                continue
            evaluated += 1
            feeder, total = a + e, a + e + bus[index]
            if a > 1e-6 and e > 1e-6 and direct - feeder > tolerance and alpha * direct - feeder > tolerance and total / direct <= detour + 1e-9:
                pair = pairs[index]
                ranking = feeder, total, pair["line_id"], pair["board_index"], pair["alight_index"]
                eligible.append(index)
                if best is None or ranking < best[0]:
                    best = ranking, pair, a, e
        selected = best[0][0] if best else direct
        unique[key] = {"direct_m": direct, "selected_microtransit_m": selected,
                       "mode": "connecting" if best else "direct", "saved_m": direct - selected,
                       "best": best, "evaluated": evaluated, "eligible": len(eligible)}
        audit_rows.append({"od": key, "direct_available": True, "direct_m": direct,
                           "selected_microtransit_m": selected, "supported_pairs": len(pairs),
                           "bound_excluded_pairs": int((~keep).sum()), "native_evaluated_pairs": evaluated,
                           "native_error_pairs": int(keep.sum()) - evaluated, "eligible_pairs": len(eligible),
                           "selected_occurrence": list(best[0][2:]) if best else None})
    actual = {row["id"]: row for row in result["matches"]}
    _require(len(actual) == len(result["matches"]), "Duplicate matched historical request")
    expected_ids, excluded_ids = set(), set()
    direct_total = selected_total = 0.0
    passengers = connecting_passengers = connecting_requests = 0
    for trip in inputs["trips"]:
        expected = unique[_pair(trip["origin_road_id"], trip["destination_road_id"])]
        if expected is None:
            excluded_ids.add(trip["id"])
            continue
        expected_ids.add(trip["id"])
        row = actual[trip["id"]]
        for name in ("source_row", "trip_date", "passengers", "origin_id", "destination_id", "origin_road_id", "destination_road_id"):
            _require(row[name] == trip[name], f"Historical request field differs: {name}")
        _require(row["mode"] == expected["mode"], "Matching mode differs from independent minimum")
        for name in ("direct_m", "selected_microtransit_m", "saved_m"):
            _close(row[name], expected[name], f"Matching result differs: {name}")
        best = expected["best"]
        if best:
            chosen = row["selected"]
            _require(tuple(chosen[name] for name in ("line_id", "board_index", "alight_index")) == best[0][2:],
                     "Chosen stop pair differs from independent minimum")
            for name, value in (("access_m", best[2]), ("egress_m", best[3]),
                                ("bus_distance_m", best[1]["bus_distance_m"]), ("feeder_m", best[0][0]),
                                ("total_path_m", best[0][1])):
                _close(chosen[name], value, f"Chosen pair component differs: {name}")
        else:
            _require(row["selected"] is None, "Direct fallback contains a selected connection")
        direct_total += expected["direct_m"]
        selected_total += expected["selected_microtransit_m"]
        passengers += trip["passengers"]
        if best:
            connecting_requests += 1
            connecting_passengers += trip["passengers"]
    _require(set(actual) == expected_ids, "Matched historical request universe differs")
    _require({row["id"] for row in result["excluded_native_routes"]} == excluded_ids, "Native-error excluded request universe differs")
    summary = {"requests": len(expected_ids), "passengers": passengers,
               "connecting_requests": connecting_requests, "connecting_passengers": connecting_passengers,
               "direct_vehicle_miles": direct_total / METERS_PER_MILE,
               "connecting_policy_vehicle_miles": selected_total / METERS_PER_MILE,
               "saved_vehicle_miles": (direct_total - selected_total) / METERS_PER_MILE,
               "saved_fraction": (direct_total - selected_total) / direct_total if direct_total else None}
    for field, value in summary.items():
        if value is None:
            _require(result["summary"][field] is None, f"Aggregate differs: {field}")
        else:
            _close(result["summary"][field], value, f"Aggregate differs: {field}")
    return summary, audit_rows


def _audit_output(data, output_path, source_archive):
    """Historical source verification must never replace the original evidence."""
    if source_archive is not None:
        _require(output_path is not None, "--source-archive requires a separate --output")
        output = Path(output_path).resolve()
        _require(not output.is_relative_to(data), "Archived-source audit output must be outside the original dataset")
        _require(not output.is_relative_to(Path(source_archive).resolve()), "Audit output must be outside the source archive")
        _require(not output.exists(), "Archived-source audit output already exists; choose a new --output")
        return output
    return Path(output_path) if output_path else data / "matching_evidence_audit.json"


def verify_matching_evidence(data_dir=DEFAULT_DATA, output_path=None, *, source_archive=None):
    """Verify evidence, write a portable audit, and return its JSON object."""
    data = Path(data_dir).resolve()
    output = _audit_output(data, output_path, source_archive)
    manifest = _read(data / "native_routes/manifest.json")
    inputs, table = _read(data / "matching_inputs.json.gz"), _read(data / "native_route_table.json.gz")
    lower, result = _read(data / "native_lower_bounds.json.gz"), _read(data / "matching_results.json.gz")
    historical, source = _read(data / "historical_trips.json"), _read(data / "source_manifest.json")
    identity, tick = manifest["identity"], table["native_tick"]
    identity_sha = _digest(identity)
    _require(manifest["identity_sha256"] == identity_sha, "Native manifest identity hash differs")
    _require(identity["source_hashes"] == inputs["source_hashes"], "Native and matching input sources differ")
    _require(manifest["status"] == "closed" and manifest["sessions"][-1]["status"] == "closed", "Native collection has not closed successfully")
    for session in manifest["sessions"]:
        if "start_tick" in session:
            _require(session["start_tick"] == tick and not session["simulation_advanced"], "Native session state differs")
        if session["status"] == "closed":
            _require(session["end_tick"] == tick, "Closed native session advanced")
    _require(table["input_sha256"] == _sha(data / "matching_inputs.json.gz"), "Matching input hash differs")
    _require(inputs["historical_sha256"] == source["artifact"]["sha256"] == _sha(data / "historical_trips.json"),
             "Historical cohort hash differs")
    for filename, expected in result["sources"].items():
        _require(_sha(data / filename) == expected, f"Computed result source changed: {filename}")
    paths = {data / filename for filename in ("native_routes/manifest.json", "source_manifest.json", "historical_trips.json",
             "matching_inputs.json.gz", "native_route_table.json.gz", "native_lower_bounds.json.gz", "matching_results.json.gz")}
    canonical = {}
    for filename, expected in manifest["files"].items():
        path = (data / "native_routes" / filename).resolve()
        _require(path.is_relative_to(data / "native_routes"), "Native manifest path escapes its cache")
        _require(_sha(path) == expected, f"Native evidence hash differs: {filename}")
        paths.add(path)
        if filename.startswith("batch-"):
            rows = _verify_batch(_read(path), filename, identity_sha, tick)
            for key, row in rows.items():
                _require(key not in canonical or canonical[key] == row, "Conflicting canonical native route")
                canonical[key] = row
    _require(len(canonical) == manifest["cached_routes"], "Native cached-route count differs")
    snapshot = _read(data / "native_routes/routing_topology.json.gz")
    topology = _verify_topology(snapshot, identity, tick)
    bounds = NativeRouteLowerBounds.from_records(topology, cache_size=8)
    _require(lower["available"] == bounds.available and lower["topology_metadata"] == snapshot["metadata"], "Lower-bound snapshot metadata differs")
    checked_bounds = 0
    for origin, expected in lower["access"].items():
        actual = bounds.from_origin(origin, expected)
        for target, value in expected.items():
            _close(value, actual[target], "Persisted forward lower bound differs from native topology")
            checked_bounds += 1
    for destination, expected in lower["egress"].items():
        actual = bounds.to_destination(expected, destination)
        for origin, value in expected.items():
            _close(value, actual[origin], "Persisted reverse lower bound differs from native topology")
            checked_bounds += 1
    print(f"Verified {checked_bounds:,} saved native-length lower bounds", flush=True)
    _require(table["route_count"] == len(table["records"]), "Compact native route count differs")
    native_roads = {row["segmentId"] for row in topology}
    native_lengths = {row["segmentId"]: row["length"] for row in topology}
    native_next = {row["segmentId"]: set(row["downstreamIds"]) for row in topology}
    query_errors = 0
    for key, row in table["records"].items():
        base = canonical[row["cache_key"]]
        _require({k: v for k, v in row.items() if k not in {"id", "input"}} == base,
                 "Compact route record differs from hashed canonical raw batch")
        origin, destination = json.loads(key)
        _require(row["id"] == key and row["input"]["id"] == key, "Compact route caller identity differs")
        params = row["query_parameters"]
        _require(row["query_method"] == "routesBwRoads" and params["accessCategory"] == "taxi", "Unexpected native route method/access category")
        _require(params["originRoadId"] == origin and params["destinationRoadId"] == destination, "Compact route OD key differs")
        _require(origin in native_roads and destination in native_roads, "Queried endpoint is absent from native road topology")
        if row["distance"] is None:
            query_errors += 1
            continue
        physical_path = [segment for segment in row["segmentIds"] if segment in native_roads]
        _require(physical_path[0] == origin and physical_path[-1] == destination, "Native physical path endpoints differ")
        _require(all(target in native_next[source] for source, target in zip(physical_path, physical_path[1:])),
                 "Returned native route is not a walk on the queried physical topology")
        _close(sum(native_lengths[segment] for segment in physical_path), row["roadDistance"],
               "Native route physical-road mileage differs from queried native segment lengths")
        value = (lower["access"][origin][destination] if origin in lower["access"] and destination in lower["access"][origin]
                 else lower["egress"][destination][origin])
        verify_native_route_bound(value, row)
    pair_count = _verify_bus_pairs(inputs)
    historical_rows = {row["id"]: row for row in historical["trips"]}
    _require(len(historical_rows) == len(historical["trips"]), "Duplicate historical trip ID")
    _require(len({row["id"] for row in inputs["trips"]}) == len(inputs["trips"]), "Duplicate mapped trip ID")
    retained_ids, excluded_ids = {r["id"] for r in inputs["trips"]}, {r["id"] for r in inputs["excluded"]}
    _require(not retained_ids & excluded_ids and retained_ids | excluded_ids == set(historical_rows), "Mapped/excluded historical universe differs")
    for row in inputs["trips"]:
        for field, value in historical_rows[row["id"]].items():
            _require(row[field] == value, f"Mapped historical source field differs: {field}")
    summary, od_rows = _independent_matching(inputs, table, lower, result)
    root = Path(__file__).resolve().parents[2]
    code_paths = [Path(__file__), Path(__file__).with_name("matching_bounds.py"), Path(__file__).with_name("matching_analysis.py"),
                  Path(__file__).with_name("matching_routes.py"), Path(__file__).with_name("prepare_historical_matching_week.py"),
                  Path(__file__).with_name("baseline.py"), HPC_ROOT / "models/query_APIs/query_routing.py",
                  root / "demo/transit_dashboard/helpers/transit_intermodal.py", root / "demo/transit_dashboard/helpers/transit_observed.py"]
    paths.update(code_paths)
    source_provenance = [verify_recorded_source(root, original_path, identity[key], source_archive=source_archive)
        for original_path, key in (("demo/transit_dashboard/matching_routes.py", "collector_sha256"),
                                   ("models/query_APIs/query_routing.py", "route_client_sha256"))]
    paths.add(Path(__file__).with_name("helpers") / "source_provenance.py")
    for filename in ("route_geometry.json.gz", "fleet_mileage_reference.json", "python_planner_reference.json.gz", "native_routes/requests.json.gz"):
        if (data / filename).is_file():
            paths.add(data / filename)
    audit = {"schema_version": 1, "kind": "historical_matching_evidence_audit", "status": "passed",
             "created_at_utc": datetime.now(timezone.utc).isoformat(), "native_identity_sha256": identity_sha,
             "native_tick": tick, "alpha": result["alpha"], "detour_limit": result["detour"],
             "counts": {"historical_requests": len(historical_rows), "mapped_requests": len(inputs["trips"]),
                        "native_routes": len(table["records"]), "canonical_cached_routes": len(canonical),
                        "native_query_error_routes": query_errors, "native_topology_roads": len(topology),
                        "recomputed_lower_bounds": checked_bounds, "supported_ordered_bus_pairs": pair_count,
                        "unique_historical_road_pairs": len(od_rows)},
             "independent_summary": summary, "per_od": od_rows,
             "definitions": {"minimum": "Minimum native-returned feeder route mileage among every supported ordered pattern pair passing the two distance budgets.",
                             "vehicle_mileage": "One unpooled occupied route per historical request per taxi leg; excludes bus, pickup/deadhead, charging, and dispatch effects.",
                             "native_error": "Explicit native per-row error with known native road endpoints; no claim that all error reasons prove graph disconnection.",
                             "lower_bound": "All saved values recomputed from hashed raw native physical-road topology; full endpoint lengths, connectors/permissions relaxed."},
             "source_provenance": source_provenance,
             "source_verification_scope": "Exact original collector/client bytes; archived copies do not identify the current runtime or reconstruct unrecorded historical dependencies.",
             "file_sha256": {Path(os.path.relpath(path, data)).as_posix(): _sha(path) for path in sorted(paths)}}
    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open("x" if source_archive is not None else "w", encoding="utf-8") as stream:
        stream.write(json.dumps(audit, indent=2, allow_nan=False) + "\n")
    return audit


def main():
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, default=DEFAULT_DATA)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--source-archive", type=Path,
        help="Explicit original_sources archive for completed evidence only; requires a new --output outside the dataset")
    args = parser.parse_args()
    if args.source_archive is not None and args.output is None:
        parser.error("--source-archive requires a separate --output")
    result = verify_matching_evidence(args.data_dir, args.output, source_archive=args.source_archive)
    print(json.dumps({"status": result["status"], "counts": result["counts"], "summary": result["independent_summary"]}, indent=2))


if __name__ == "__main__":
    main()
