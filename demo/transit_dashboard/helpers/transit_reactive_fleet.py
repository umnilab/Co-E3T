"""Exact current-tick native stop selection for reactive feeder creation.

This helper only queries METS-R. Vehicle creation, assignment and retirement
belong to the service/controller. A candidate's cost is the physical distance
of the native taxi-access route returned at the current paused tick, including
whole endpoint roads and connectors. Native routing weights select each path;
this is not a claim that the path minimizes physical mileage.
"""
from __future__ import annotations

from collections import OrderedDict
import copy
import math

from demo.transit_dashboard.matching_bounds import NativeRouteLowerBounds, verify_native_route_bound


class NativeFeederRouteQueryError(RuntimeError):
    """Fail closed while retaining the exact native query/response for export."""

    def __init__(self, message, diagnostic):
        super().__init__(message)
        self.diagnostic = copy.deepcopy(diagnostic)
        self.diagnostic["failure_reason"] = message


class ReactiveFeederStopSelector:
    """Select over every supplied fixed-transit stop, without a nearest-K cut.

    Pass all deployed service ``stops`` so demand pickup endpoint metadata can
    be fetched in the same batch as bus stops. Stops require ``id``, ``zone_id``
    and ``kind``; only ``kind == 'fixed_transit'`` are spawn candidates. Native
    zone metadata is authoritative: the Python stop ``road_id`` is never used.
    Native spawn eligibility excludes stops whose departure lane cannot admit
    the configured taxi. Their IDs and native reasons remain in the audit.
    The network and zone endpoint mapping must remain fixed for this selector's
    lifetime. Native route answers are bounded and retained only at one tick;
    static reverse-distance lower-bound trees may be reused across ticks.
    """

    ENDPOINT_FIELDS = ("departureRoadId", "arrivalRoadId", "taxiSpawnRoadId",
                       "taxiPickupRoadId", "taxiDropoffRoadId", "taxiEndpointDeterministic",
                       "taxiSpawnEligible", "taxiSpawnIneligibleReason", "taxiSpawnVehicleLengthMeters")

    def __init__(self, client, stops, *, topology_records=None, batch_size=16,
                 route_cache_size=2048, bound_cache_size=16):
        for name, value in (("batch_size", batch_size), ("route_cache_size", route_cache_size),
                            ("bound_cache_size", bound_cache_size)):
            if isinstance(value, bool) or not isinstance(value, int) or value < 1:
                raise ValueError(f"{name} must be a positive integer")
        if client is None:
            raise ValueError("Reactive feeder selection requires a native client")
        self.client, self.batch_size = client, batch_size
        self.route_cache_size = route_cache_size
        self.stops = {}
        for value in stops:
            stop = copy.deepcopy(value)
            if not isinstance(stop.get("id"), str) or not stop["id"] or stop["id"] in self.stops:
                raise ValueError("Reactive feeder stops require unique nonempty string IDs")
            self._zone_id(stop)
            self.stops[stop["id"]] = stop
        self.fixed_stops = {key: value for key, value in self.stops.items()
                            if value.get("kind") == "fixed_transit"}
        if not self.fixed_stops:
            raise ValueError("Reactive feeder selection requires fixed-transit stops")
        self.endpoints, self._routes = {}, OrderedDict()
        self._cache_tick = None
        self.selections = 0
        self.last_query_diagnostic = None
        tick = self._tick()
        self._load_endpoints([stop["zone_id"] for stop in self.stops.values()], tick)
        if topology_records is None:
            topology_records = self._load_topology(tick)
        else:
            self.topology_version = None
        self.bounds = NativeRouteLowerBounds.from_records(topology_records, cache_size=bound_cache_size)
        self._assert_tick(tick)
        self._stops_by_road, self.ineligible_stops = {}, []
        all_spawn_roads = set()
        for stop in self.fixed_stops.values():
            road = self._spawn_road(stop["zone_id"])
            all_spawn_roads.add(road)
            endpoint = self.endpoints[stop["zone_id"]]
            eligible, reason = endpoint.get("taxiSpawnEligible"), endpoint.get("taxiSpawnIneligibleReason")
            vehicle_length = endpoint.get("taxiSpawnVehicleLengthMeters")
            if (not isinstance(eligible, bool) or isinstance(vehicle_length, bool)
                    or not isinstance(vehicle_length, (int, float)) or not math.isfinite(vehicle_length)
                    or vehicle_length <= 0 or eligible and reason is not None
                    or not eligible and (not isinstance(reason, str) or not reason)):
                raise RuntimeError("Native bus-stop taxi spawn eligibility is missing or malformed")
            if not eligible:
                self.ineligible_stops.append({"stop_id": stop["id"], "zone_id": stop["zone_id"],
                    "road_id": road, "reason": reason, "vehicle_length_m": vehicle_length})
                continue
            self._stops_by_road.setdefault(road, []).append(stop)
        for values in self._stops_by_road.values():
            values.sort(key=lambda stop: stop["id"])
        self.ineligible_stops.sort(key=lambda row: row["stop_id"])
        self.all_fixed_stop_road_count = len(all_spawn_roads)
        self._validate_roads(all_spawn_roads)

    @staticmethod
    def _zone_id(stop):
        zone = stop.get("zone_id")
        if isinstance(zone, bool) or not isinstance(zone, int) or zone < 0:
            raise ValueError("Reactive feeder stops require deployed native zone_id values")
        return zone

    def _tick(self):
        tick = self.client.query_tick()
        if isinstance(tick, bool) or not isinstance(tick, int) or tick < 0:
            raise RuntimeError("Native feeder selection requires an integer paused tick")
        return tick

    def _assert_tick(self, tick):
        if self._tick() != tick:
            raise RuntimeError("Native time advanced during reactive feeder selection")

    def _load_endpoints(self, zones, tick):
        zones = sorted(set(zones) - self.endpoints.keys())
        for start in range(0, len(zones), 256):
            requested = zones[start:start + 256]
            response = self.client.query_zone(requested, field_mask=list(self.ENDPOINT_FIELDS))
            rows = response.get("data")
            if response.get("status", "ok") != "ok" or not isinstance(rows, list):
                raise RuntimeError("Native zone endpoint query failed")
            returned = set()
            for row in rows:
                zone = row.get("zoneId")
                if zone not in requested or zone in returned or row.get("status", "ok") != "ok":
                    raise RuntimeError("Native zone endpoint query is not correlated")
                returned.add(zone)
                if row.get("taxiEndpointDeterministic") is not True:
                    raise RuntimeError("Reactive feeder selection requires deterministic native zone endpoints")
                if any(not isinstance(row.get(key), str) or not row[key]
                       for key in ("taxiSpawnRoadId", "taxiPickupRoadId")):
                    raise RuntimeError("Native zone endpoint metadata omits exact taxi roads; use the reactive-fleet runtime")
                self.endpoints[zone] = copy.deepcopy(row)
            if returned != set(requested):
                raise RuntimeError("Native zone endpoint query omitted a requested zone")
            self._assert_tick(tick)

    def _spawn_road(self, zone):
        return self.endpoints[zone]["taxiSpawnRoadId"]

    def _load_topology(self, tick):
        rows, offset, total, version = [], 0, None, None
        while total is None or offset < total:
            response = self.client.query_routing_topology(offset=offset, limit=5000,
                include_center=False, compact=False)
            page = response.get("data")
            if (response.get("status", "ok") != "ok" or response.get("offset") != offset
                    or not isinstance(page, list) or response.get("count") != len(page)):
                raise RuntimeError("Native feeder topology page is not correlated")
            if total is None:
                total, version = response.get("total"), response.get("topologyVersion")
                if isinstance(total, bool) or not isinstance(total, int) or total <= 0:
                    raise RuntimeError("Native feeder topology is empty or malformed")
            elif response.get("total") != total or response.get("topologyVersion") != version:
                raise RuntimeError("Native feeder topology changed while loading")
            if not page or offset + len(page) > total:
                raise RuntimeError("Native feeder topology page count is invalid")
            for row in page:
                if not isinstance(row, dict) or not isinstance(row.get("roadId"), str):
                    raise RuntimeError("Native feeder topology requires ordinary road records")
                rows.append({"segmentId": row["roadId"], "length": row.get("length"),
                             "downstreamIds": row.get("downstreamRoadId", [])})
            offset += len(page)
            self._assert_tick(tick)
        self.topology_version = version
        return rows

    def _validate_roads(self, roads):
        missing = set(roads) - self.bounds.lengths.keys()
        if missing:
            raise RuntimeError("Native zone endpoint roads are absent from native topology: " + ", ".join(sorted(missing)))

    def _query_routes(self, roads, destination, tick, audit):
        pending = []
        for road in roads:
            key = road, destination
            if key in self._routes:
                self._routes.move_to_end(key)
                audit["cached_queries"] += 1
                evidence = self._routes[key].get("query_diagnostic")
                if evidence is not None and evidence not in audit["query_diagnostics"]:
                    audit["query_diagnostics"].append(copy.deepcopy(evidence))
            else:
                pending.append(road)
        if pending:
            self._assert_tick(tick)
            diagnostic = {"native_tick": tick, "query": {"messageType": "routesBwRoads", "data": [
                {"originRoadId": origin, "destinationRoadId": destination, "accessCategory": "taxi"}
                for origin in pending]}, "raw_response": None}
            try:
                response = self.client.query_route_between_roads(pending, [destination] * len(pending), access_category="taxi")
                diagnostic["raw_response"] = copy.deepcopy(response)
                self._assert_tick(tick)
            except Exception as error:
                self.last_query_diagnostic = copy.deepcopy(diagnostic)
                raise NativeFeederRouteQueryError("Native feeder route query failed: " + str(error), diagnostic) from error

            def fail(message):
                self.last_query_diagnostic = copy.deepcopy(diagnostic)
                raise NativeFeederRouteQueryError(message, diagnostic)

            rows = response.get("data") if isinstance(response, dict) else None
            if (not isinstance(response, dict) or response.get("status", "ok") not in ("ok", "partial")
                    or not isinstance(rows, list) or len(rows) != len(pending)):
                fail("Native feeder route query did not return one correlated row per endpoint pair")
            has_error = any(raw == "error" or isinstance(raw, dict) and raw.get("status") == "error"
                            for raw in rows)
            if response.get("status") == "partial" and not has_error:
                fail("Native feeder partial route response contains no explicit failed row")
            if has_error:
                audit["query_diagnostics"].append(copy.deepcopy(diagnostic))
            audit["native_queries"] += len(pending)
            batch_records = {}
            for origin, raw in zip(pending, rows):
                if isinstance(raw, dict) and (raw.get("originRoadId", origin) != origin
                        or raw.get("destinationRoadId", destination) != destination
                        or raw.get("accessCategory", 4) not in (4, "taxi")):
                    fail("Native feeder route endpoints or access category differ from requested roads")
                if raw == "error" or isinstance(raw, dict) and raw.get("status") == "error":
                    # Native generic errors do not distinguish disconnection
                    # from another per-row failure. Never invent a distance.
                    unreachable = (isinstance(raw, dict) and raw.get("errorCode") == "NO_ACCESSIBLE_ROUTE"
                        and raw.get("originRoadId") == origin and raw.get("destinationRoadId") == destination
                        and raw.get("accessCategory") == 4)
                    record = {"status": "no_accessible_route" if unreachable else "native_route_error",
                              "native_result": copy.deepcopy(raw), "query_diagnostic": copy.deepcopy(diagnostic)}
                else:
                    path = raw.get("segmentIds") if isinstance(raw, dict) else None
                    if not isinstance(path, list) or not path or path[0] != origin or path[-1] != destination:
                        fail("Native feeder route endpoints differ from requested roads")
                    if any(isinstance(raw.get(key), bool) or not isinstance(raw.get(key), (int, float))
                           for key in ("distance", "roadDistance", "connectorDistance")):
                        fail("Native feeder route distances must be numeric meters")
                    try:
                        verify_native_route_bound(audit["bounds"][origin], raw)
                    except (ValueError, TypeError, KeyError) as error:
                        self.last_query_diagnostic = copy.deepcopy(diagnostic)
                        raise NativeFeederRouteQueryError("Native feeder distance/bound validation failed", diagnostic) from error
                    record = {"status": "ok", "native_result": copy.deepcopy(raw)}
                batch_records[(origin, destination)] = record
            for key, record in batch_records.items():
                self._routes[key] = record
                self._routes.move_to_end(key)
        result = {road: self._routes[(road, destination)] for road in roads}
        # Capture this batch before eviction when a deliberately small cache
        # is configured. Each returned record remains owned by this selection.
        while len(self._routes) > self.route_cache_size:
            self._routes.popitem(last=False)
        return result

    def select(self, pickup, tick=None, *, pickup_road_id=None):
        """Return selected stop and native-distance evidence; never mutate SIM.

        ``pickup`` is a deployed service stop (or its string ID). If supplied,
        ``pickup_road_id`` is the actual native request's original road ID, not
        an internal numeric road ID or the Python geometry snap. For a pickup
        that already is a spawn-eligible fixed stop, use that same stop by policy and retain
        the native whole-road approach query; its distance need not be zero.
        Otherwise evaluate enough native routes to certify the smallest answer
        over all fixed-stop roads, preserving stable stop-ID ties. Explicit
        native ``NO_ACCESSIBLE_ROUTE`` records are excluded only with complete
        endpoint/access correlation. Other errors remain unresolved and block
        certification; partial batches retain their exact native evidence.
        """
        if isinstance(pickup, str):
            if pickup not in self.stops:
                raise ValueError("Unknown reactive feeder pickup stop")
            pickup = self.stops[pickup]
        if not isinstance(pickup, dict) or not isinstance(pickup.get("id"), str):
            raise ValueError("Reactive feeder pickup requires a deployed stop")
        zone = self._zone_id(pickup)
        current = self._tick()
        if tick is not None and (isinstance(tick, bool) or not isinstance(tick, int) or tick != current):
            raise ValueError("Requested feeder-selection tick differs from current native tick")
        tick = current
        if self._cache_tick != tick:
            self._routes.clear()
            self._cache_tick = tick
        self._load_endpoints([zone], tick)
        destination = self.endpoints[zone]["taxiPickupRoadId"] if pickup_road_id is None else pickup_road_id
        if not isinstance(destination, str) or not destination:
            raise ValueError("Native pickup road ID must be a nonempty original road string")
        self._validate_roads([destination])
        fixed_pickup = self.fixed_stops.get(pickup["id"])
        if fixed_pickup is not None and fixed_pickup["zone_id"] != zone:
            raise ValueError("Fixed pickup stop ID has a different native zone")
        fixed = fixed_pickup if fixed_pickup and self.endpoints[zone]["taxiSpawnEligible"] else None
        candidates = ([self._spawn_road(zone)] if fixed else list(self._stops_by_road))
        bounds = self.bounds.to_destination(candidates, destination)
        candidates.sort(key=lambda road: (bounds[road], self._stops_by_road[road][0]["id"]))
        audit = {"native_queries": 0, "cached_queries": 0, "bounds": bounds, "query_diagnostics": []}
        examined, failures, unreachable_roads, best, best_stop = [], [], [], None, None
        cursor = 0
        while cursor < len(candidates):
            if best is not None and bounds[candidates[cursor]] > best["distance"] + max(1e-6, best["distance"] * 1e-9):
                break
            batch = candidates[cursor:cursor + self.batch_size]
            if best is not None:
                batch = [road for road in batch if bounds[road] <= best["distance"] + max(1e-6, best["distance"] * 1e-9)]
            answers = self._query_routes(batch, destination, tick, audit)
            cursor += len(batch)
            for road in batch:
                answer = answers[road]
                stop = fixed or self._stops_by_road[road][0]
                row = {"road_id": road, "stop_id": stop["id"], "lower_bound_m": bounds[road],
                       "status": answer["status"], "distance_m": None}
                if answer["status"] == "no_accessible_route":
                    row["native_result"] = copy.deepcopy(answer["native_result"])
                    unreachable_roads.append({"road_id": road, "native_result": copy.deepcopy(answer["native_result"])})
                elif answer["status"] != "ok":
                    failures.append({"road_id": road, "native_result": answer["native_result"]})
                else:
                    native = answer["native_result"]
                    row["distance_m"] = native["distance"]
                    if best is None or (native["distance"], stop["id"]) < (best["distance"], best_stop["id"]):
                        best, best_stop = native, stop
                examined.append(row)
        self._assert_tick(tick)
        self.selections += 1
        reason = ("pickup_is_fixed_stop" if fixed else "fixed_pickup_spawn_ineligible_minimum_native_approach_distance"
                  if fixed_pickup else "minimum_native_approach_distance")
        return {"selection_id": self.selections, "selection_reason": reason,
                "status": "ok" if best is not None else "no_native_route_returned",
                "stop_id": best_stop["id"] if best_stop else None,
                "zone_id": best_stop["zone_id"] if best_stop else None,
                "stop_road_id": self._spawn_road(best_stop["zone_id"]) if best_stop else None,
                "pickup_id": pickup["id"], "pickup_zone_id": zone, "pickup_road_id": destination,
                "native_tick": tick, "distance_m": best["distance"] if best is not None else None,
                "pickup_road_source": "native_request" if pickup_road_id is not None else "native_zone_endpoint_metadata",
                "route": copy.deepcopy(best), "candidate_stops": len(self.fixed_stops),
                "unique_candidate_roads": len(self._stops_by_road), "eligible_candidate_roads": len(candidates),
                "unique_all_fixed_stop_roads": self.all_fixed_stop_road_count,
                "spawn_eligible_stops": len(self.fixed_stops) - len(self.ineligible_stops),
                "ineligible_stops": copy.deepcopy(self.ineligible_stops),
                "unreachable_roads": unreachable_roads,
                "native_queries": audit["native_queries"], "cached_queries": audit["cached_queries"],
                "lower_bound_pruned_roads": len(candidates) - cursor, "unavailable_roads": failures,
                "selection_certified": best is not None and not failures,
                "minimum_certified": not fixed and best is not None and not failures,
                "candidate_audit": examined, "topology_version": self.topology_version,
                "query_diagnostics": audit["query_diagnostics"],
                "distance_definition": "Current native taxi-access route distance S spawn road to pickup origin road; whole endpoint roads plus connectors",
                "spawn_coordinate_definition": "Native start coordinate of selected stop zone departure road"}
