"""Paused, isolated METS-R route queries for historical matching notebooks.

The oracle returns the distance of native routing-weight-optimal paths, not a
guaranteed minimum-physical-distance path. It counts whole endpoint roads and
intersection connectors. No simulation steps, demand, or vehicles are injected.
"""
from __future__ import annotations

import copy
from datetime import datetime, timezone
import gzip
import hashlib
import json
import math
from pathlib import Path
from demo import HPC_ROOT
import time
import uuid

from .experiment import _available_port, _write_json, file_sha256


def _digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def _write_gzip(path, value):
    path = Path(path)
    temporary = path.with_suffix(path.suffix + ".tmp")
    with temporary.open("wb") as stream:
        with gzip.GzipFile(fileobj=stream, mode="wb", mtime=0) as compressed:
            compressed.write(json.dumps(value, separators=(",", ":"), allow_nan=False).encode())
    temporary.replace(path)


def _read_gzip(path):
    with gzip.open(path, "rt", encoding="utf-8") as stream:
        return json.load(stream)


class NativeRouteCollector:
    """Own one native session and an append-only compressed route cache.

    ``context`` is ``experiment.prepare_context(..., preview=False)``. Use::

        with NativeRouteCollector(context, cache_directory, resume=True) as oracle:
            snapshot = oracle.snapshot_topology()
            routes = oracle.query_pairs([
                {"id": "direct-1", "origin": {"road_id": "a", "x": 1, "y": 2},
                 "destination": {"road_id": "b", "x": 3, "y": 4}}])

    ``query_pairs`` returns a dictionary keyed by caller IDs. Road IDs are
    authoritative; coordinates are retained as input provenance. ``records``
    contains canonical cached records keyed by ``cache_key``. Coordinate queries
    are a separate diagnostic through ``query_coordinate_pairs``; they must not
    silently replace road-authoritative results. ``client`` is exposed for
    additional read-only metadata/geometry queries while this context is open.
    """

    SCHEMA_VERSION = 1
    OVERRIDES = {"num_etaxi": 0, "num_ebus": 0, "k_shortest_path": False,
                 "rh_demand_file": None, "private_ev_demand_file": None,
                 "private_gv_demand_file": None, "bus_schedule": None,
                 "bt_event_file": None, "bt_event_std_file": None,
                 "enable_trajectory_binary_write": False, "json_output": False}
    CONVENTIONS = {
        "objective": "native_routing_graph_weight_minimum_at_paused_tick",
        "objective_note": "Unmodified native weights use travel-time estimates; this is not minimum physical mileage.",
        "endpoint_convention": "full_origin_and_destination_road_lengths_plus_connectors; same_road_returns_full_road",
        "coordinate_diagnostic": "Projected SUMO coordinates with transformCoordinates=true; native origin/destination snapping can differ by endpoint role.",
        "distance_unit": "meters", "time_unit": "seconds", "k_shortest_path": False,
        "simulation_advanced": False, "injected_demand": False, "deployed_fleet": False,
    }

    def __init__(self, context, output_dir, *, simulation_seed=42, batch_size=128,
                 access_category="taxi", resume=False):
        if context.get("preview") or not context.get("native_runtime"):
            raise ValueError("A native prepare_context(..., preview=False) is required")
        if isinstance(batch_size, bool) or not isinstance(batch_size, int) or batch_size < 1:
            raise ValueError("batch_size must be a positive integer")
        if isinstance(simulation_seed, bool) or not isinstance(simulation_seed, int) or not 0 <= simulation_seed <= 2147483647:
            raise ValueError("simulation_seed must be a valid native integer seed")
        if access_category not in {"taxi", "microtransit", "private_gv", "private_ev", "bus"}:
            raise ValueError("Unknown native access category")
        self.context, self.output = context, Path(output_dir).resolve()
        self.simulation_seed, self.batch_size, self.access_category = simulation_seed, batch_size, access_category
        self.client = self.handles = None
        self.start_tick = None
        self.records, self.requests = {}, {}
        self._topology = None
        self._batch_number = 0
        self._last_progress = 0.0
        self.output.mkdir(parents=True, exist_ok=True)
        self.identity = {"schema_version": self.SCHEMA_VERSION, "source_hashes": copy.deepcopy(context["source_hashes"]),
                         "native_runtime": copy.deepcopy(context["native_runtime"]), "simulation_seed": simulation_seed,
                         "runtime_overrides": self.OVERRIDES, "access_category": access_category,
                         "conventions": self.CONVENTIONS, "collector_sha256": file_sha256(__file__),
                         "route_client_sha256": file_sha256(HPC_ROOT / "models/query_APIs/query_routing.py")}
        self.identity_sha256 = _digest(self.identity)
        manifest_path = self.output / "manifest.json"
        if manifest_path.exists():
            if not resume:
                raise ValueError("Route cache already exists; explicitly pass resume=True")
            self.manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            if self.manifest.get("identity_sha256") != self.identity_sha256 or self.manifest.get("identity") != self.identity:
                raise ValueError("Route cache source/runtime/query identity differs")
            for path in sorted(self.output.glob("batch-*.json.gz")):
                batch = _read_gzip(path)
                if batch.get("identity_sha256") != self.identity_sha256:
                    raise ValueError(f"Mismatched route batch: {path}")
                recorded_hash = self.manifest.get("files", {}).get(path.name)
                if recorded_hash and file_sha256(path) != recorded_hash:
                    raise ValueError(f"Route batch hash mismatch: {path}")
                for row in batch["records"]:
                    key = row["cache_key"]
                    if key in self.records and self.records[key] != row:
                        raise ValueError("Conflicting cached native route")
                    self.records[key] = row
                self.manifest.setdefault("files", {})[path.name] = file_sha256(path)
                self._batch_number = max(self._batch_number, int(path.name.split("-")[1].split(".")[0]) + 1)
            if (self.output / "requests.json.gz").exists():
                self.requests = _read_gzip(self.output / "requests.json.gz")
        else:
            if any(self.output.glob("batch-*.json.gz")):
                raise ValueError("Route batches exist without a matching manifest")
            self.manifest = {"identity": self.identity, "identity_sha256": self.identity_sha256,
                             "files": {}, "sessions": [], "status": "prepared"}
            self._flush()

    def _flush(self):
        self.manifest["cached_routes"] = len(self.records)
        _write_json(self.output / "manifest.json", self.manifest)

    def __enter__(self):
        from demo.transit_dashboard.helpers.client import TransitDemoClient
        from demo.transit_dashboard.helpers.launch import run_simulation_in_docker
        from utils.simulation_setup import prepare_sim_dirs
        from utils.configuration import _read_property_values
        config = copy.deepcopy(self.context["config"])
        for key, value in self.OVERRIDES.items():
            setattr(config, key, value)
        config.name = "transit_route_audit_" + uuid.uuid4().hex[:10]
        config.random_seeds, config.num_simulations = [self.simulation_seed], 1
        config.metsr_port = [_available_port()]
        self.session = {"started_at_utc": datetime.now(timezone.utc).isoformat(), "port": config.metsr_port[0],
                        "status": "starting", "simulation_advanced": False}
        self.manifest["sessions"].append(self.session)
        self.manifest["status"] = "starting"
        self._flush()
        try:
            prepare_sim_dirs(config)
            self.session["simulation_directory"] = str(Path(config.sim_dirs[0]).resolve())
            property_path = Path(config.sim_dirs[0]) / "data/Data.properties"
            self.session["properties_sha256"] = file_sha256(property_path)
            properties = _read_property_values(str(property_path))
            for key, expected in {"K_SHORTEST_PATH": "false", "NUM_OF_EV": "0", "NUM_OF_BUS": "0",
                                  "SYNCHRONIZED": "true"}.items():
                if str(properties.get(key, "")).lower() != expected:
                    raise RuntimeError(f"Native route-only configuration requires {key}={expected}")
            if str(properties.get("STANDALONE", "false")).lower() != "false":
                raise RuntimeError("Native route collection cannot use standalone execution")
            effective_properties = {key: value for key, value in properties.items() if key != "NETWORK_LISTEN_PORT"}
            properties_hash = _digest(effective_properties)
            if self.manifest.get("effective_properties_sha256", properties_hash) != properties_hash:
                raise ValueError("Resumed native effective runtime properties differ")
            self.manifest["effective_properties_sha256"] = properties_hash
            self.manifest["effective_properties"] = effective_properties
            self.handles = run_simulation_in_docker(config)
            print(f"Native route collector: waiting for owned simulator on port {config.metsr_port[0]}", flush=True)
            self.client = TransitDemoClient("127.0.0.1", config.metsr_port[0], config=config,
                                     sim_folder=config.sim_dirs[0], max_connection_attempts=180,
                                     max_connection_wait=180, timeout=120)
            self.start_tick = self.client.query_tick()
            self.session.update(start_tick=self.start_tick, capabilities=self.client.query_capabilities(), status="paused")
            previous_ticks = {item["start_tick"] for item in self.manifest["sessions"] if "start_tick" in item}
            if len(previous_ticks) != 1:
                raise RuntimeError("Resumed native session started at a different tick")
            self._assert_paused()
            self.manifest["status"] = "collecting_paused"
            self._flush()
            print(f"Native route collector: paused at tick {self.start_tick}; {len(self.records)} cached routes", flush=True)
            return self
        except BaseException as error:
            self.close(error)
            raise

    def _assert_paused(self):
        if self.client is None:
            raise RuntimeError("Open the collector context before making native queries")
        if self.client.query_tick() != self.start_tick:
            raise RuntimeError("Native time advanced during route collection; refusing mixed-state evidence")

    def close(self, error=None):
        cleanup_errors = []
        try:
            if self.client is not None:
                try:
                    self._assert_paused()
                    self.session["end_tick"] = self.start_tick
                except Exception as caught:
                    cleanup_errors.append(str(caught))
                finally:
                    self.client.close()
                    self.client = None
        finally:
            if self.handles is not None:
                try:
                    self.handles.cleanup()
                except Exception as caught:
                    cleanup_errors.append(str(caught))
                self.handles = None
            if hasattr(self, "session"):
                self.session.update(status="failed" if error or cleanup_errors else "closed",
                                    finished_at_utc=datetime.now(timezone.utc).isoformat(),
                                    cleanup_errors=cleanup_errors)
                if error:
                    self.session["error"] = str(error)
            self.manifest["status"] = "failed" if error or cleanup_errors else "closed"
            _write_gzip(self.output / "requests.json.gz", self.requests)
            self._flush()
        if cleanup_errors and error is None:
            raise RuntimeError("; ".join(cleanup_errors))

    def __exit__(self, kind, error, traceback):
        self.close(error)
        return False

    def _parameters(self, request, coordinate):
        origin, destination = request["origin"], request["destination"]
        if coordinate:
            values = [origin["x"], origin["y"], destination["x"], destination["y"]]
            if any(isinstance(value, bool) or not math.isfinite(float(value)) for value in values):
                raise ValueError("Projected route coordinates must be finite")
            return dict(zip(("originX", "originY", "destinationX", "destinationY"), map(float, values)),
                        transformCoordinates=True, accessCategory=self.access_category)
        roads = [origin.get("road_id"), destination.get("road_id")]
        if any(not isinstance(road, str) or not road for road in roads):
            raise ValueError("Canonical road queries require nonempty origin/destination road_id")
        return {"originRoadId": roads[0], "destinationRoadId": roads[1], "accessCategory": self.access_category}

    def query_pairs(self, requests):
        """Return caller-ID -> native record, using authoritative mapped roads."""
        return self._query_pairs(requests, coordinate=False)

    query_road_pairs = query_pairs

    def query_coordinate_pairs(self, requests):
        """Diagnostic only: let native origin/destination roles snap coordinates."""
        return self._query_pairs(requests, coordinate=True)

    def _query_pairs(self, requests, *, coordinate):
        requests = list(requests)
        method = "routesBwCoords" if coordinate else "routesBwRoads"
        wanted, pending = [], {}
        for original in requests:
            request = copy.deepcopy(original)
            identifier = str(request["id"])
            parameters = self._parameters(request, coordinate)
            key = _digest({"method": method, "parameters": parameters})
            request.update(id=identifier, cache_key=key, query_method=method)
            if identifier in self.requests and self.requests[identifier] != request:
                raise ValueError(f"Caller request ID reused with different inputs: {identifier}")
            self.requests[identifier] = request
            wanted.append((identifier, key, request))
            if key not in self.records:
                pending[key] = parameters
        pairs = list(pending.items())
        for start in range(0, len(pairs), self.batch_size):
            self._collect_batch(method, pairs[start:start + self.batch_size])
        return {identifier: {**self.records[key], "id": identifier, "input": request}
                for identifier, key, request in wanted}

    def _collect_batch(self, method, pairs):
        self._assert_paused()
        started = time.monotonic()
        if started - self._last_progress >= 60:
            print(f"Native route collector: querying {len(pairs)} pairs; {len(self.records)} routes cached", flush=True)
            self._last_progress = started
        parameters = [value for _, value in pairs]
        try:
            if method == "routesBwRoads":
                response = self.client.query_route_between_roads([p["originRoadId"] for p in parameters],
                    [p["destinationRoadId"] for p in parameters], access_category=self.access_category)
            else:
                response = self.client.query_route(*[[p[key] for p in parameters] for key in
                    ("originX", "originY", "destinationX", "destinationY")],
                    transform_coords=True, access_category=self.access_category)
        except (TimeoutError, RuntimeError):
            if len(pairs) == 1:
                raise
            self._collect_batch(method, pairs[:len(pairs) // 2])
            self._collect_batch(method, pairs[len(pairs) // 2:])
            return
        self._assert_paused()
        rows = response.get("data")
        if response.get("status", "ok") != "ok" or not isinstance(rows, list) or len(rows) != len(pairs):
            raise RuntimeError("Native route batch did not return one correlated row per query")
        filename = f"batch-{self._batch_number:06d}.json.gz"
        records = [self._record(key, method, params, raw, filename, index)
                   for index, ((key, params), raw) in enumerate(zip(pairs, rows))]
        batch = {"schema_version": self.SCHEMA_VERSION, "identity_sha256": self.identity_sha256,
                 "native_tick": self.start_tick, "query": {"messageType": method, "data": parameters},
                 "raw_response": response, "records": records}
        _write_gzip(self.output / filename, batch)
        self._batch_number += 1
        for row in records:
            self.records[row["cache_key"]] = row
        self.manifest["files"][filename] = file_sha256(self.output / filename)
        self._flush()
        if time.monotonic() - started >= 60:
            print(f"Native route collector: saved {filename}; {len(self.records)} routes cached", flush=True)
            self._last_progress = time.monotonic()

    def _record(self, key, method, parameters, raw, filename, index):
        record = {"cache_key": key, "query_method": method, "query_parameters": parameters,
                  "native_tick": self.start_tick, "raw_batch_file": filename, "raw_response_index": index,
                  "distance_unit": "meters", "time_unit": "seconds"}
        path = raw.get("segmentIds") if isinstance(raw, dict) else None
        if not isinstance(path, list) or not path:
            if raw == "error" or isinstance(raw, dict) and raw.get("status") == "error":
                return {**record, "status": "unreachable", "native_result": raw, "distance": None, "segmentIds": []}
            raise RuntimeError("Native route row lacks both a path and explicit error status")
        for name in ("roadDistance", "connectorDistance", "distance"):
            if isinstance(raw.get(name), bool) or not isinstance(raw.get(name), (int, float)) or not math.isfinite(raw[name]) or raw[name] < 0:
                raise RuntimeError(f"Invalid native {name}")
        if not math.isclose(raw["roadDistance"] + raw["connectorDistance"], raw["distance"], abs_tol=1e-6, rel_tol=1e-9):
            raise RuntimeError("Native road/connector distance does not reconcile")
        if method == "routesBwRoads" and (path[0] != parameters["originRoadId"] or path[-1] != parameters["destinationRoadId"]):
            raise RuntimeError("Native road route endpoints differ from requested mapped roads")
        return {**record, **raw, "status": "ok", "native_origin_road_id": path[0], "native_destination_road_id": path[-1]}

    def snapshot_topology(self, batch_size=5000):
        """Persist native physical-road lengths and authoritative downstream IDs."""
        if self._topology is not None:
            return self._topology
        filename = "routing_topology.json.gz"
        target = self.output / filename
        if target.exists():
            snapshot = _read_gzip(target)
            if snapshot.get("identity_sha256") != self.identity_sha256 or file_sha256(target) != self.manifest["files"].get(filename):
                raise ValueError("Native topology cache fingerprint/hash differs")
            self._topology = snapshot
            return snapshot
        self._assert_paused()
        pages, rows, offset, version = [], [], 0, None
        while True:
            # The pinned native image emits a Java String[] schema for compact
            # pages which its JSON serializer does not encode as valid JSON.
            # Ordinary object records avoid that optional schema entirely.
            response = self.client.query_routing_topology(offset=offset, limit=batch_size, include_center=False, compact=False)
            if response.get("offset") != offset:
                raise RuntimeError("Native topology page is not correlated")
            if version is None:
                version = response.get("topologyVersion")
            elif response.get("topologyVersion") != version:
                raise RuntimeError("Native topology changed during snapshot")
            page = self.client._static_topology_records(response.get("data", []), response.get("schema"))
            if len(page) != response.get("count"):
                raise RuntimeError("Native topology count differs from records")
            pages.append(response)
            rows.extend(page)
            offset += len(page)
            if offset >= response["total"]:
                break
            if not page:
                raise RuntimeError("Native topology page is empty before total")
        self._assert_paused()
        snapshot = {"identity_sha256": self.identity_sha256, "metadata": {
            "topologyVersion": version, "tick": self.start_tick, "network_sha256": self.context["source_hashes"]["network"],
            "count": len(rows), "edge_cost_road": "source", "scope": "physical_roads_only_connectors_omitted"},
            "records": rows, "raw_pages": pages}
        _write_gzip(target, snapshot)
        self.manifest["files"][filename] = file_sha256(target)
        self._topology = snapshot
        self._flush()
        return snapshot

    def routing_graph(self):
        """Return a physical native topology graph for relaxed length bounds."""
        import networkx as nx
        snapshot = self.snapshot_topology()
        graph = nx.DiGraph()
        for row in snapshot["records"]:
            graph.add_node(row["segmentId"], length=row["length"], distance=row["length"])
        for row in snapshot["records"]:
            for target in row["downstreamIds"]:
                graph.add_edge(row["segmentId"], target, length=row["length"], distance=row["length"])
        graph.graph.update(snapshot["metadata"])
        return graph
