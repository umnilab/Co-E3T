"""Deterministic, timetable-aware microtransit/bus/microtransit planning.

This module forecasts route eligibility only. Native vehicle and passenger
events must determine boarding, transfers, completion and measured outcomes.
All coordinates and road lengths are in the dashboard's projected metres.
"""
from __future__ import annotations

from bisect import bisect_left
from collections import OrderedDict
import copy
import heapq
import math

from demo.transit_dashboard.helpers.transit_routes import fixed_route_paths


def _positive(value, name, *, minimum=0, inclusive=False):
    if isinstance(value, bool):
        raise ValueError(f"{name} must be a finite number")
    number = float(value)
    if not math.isfinite(number) or (number < minimum if inclusive else number <= minimum):
        raise ValueError(f"{name} must be {'at least' if inclusive else 'greater than'} {minimum}")
    return number


def _run_sequence(value, count, name):
    if not isinstance(value, (list, tuple)) or len(value) != count:
        raise ValueError(f"{name} needs one value per supported stop")
    try:
        values = tuple(_positive(item, name, inclusive=True) for item in value)
    except (TypeError, ValueError) as error:
        raise ValueError(f"{name} must contain finite nonnegative numbers") from error
    if any(b < a for a, b in zip(values, values[1:])):
        raise ValueError(f"{name} must be chronological/nondecreasing")
    return values


def _scheduled_run(run, index, stop_ids, observed_line):
    """Map each supported run stop to its ordered occurrence on the line."""
    identifiers = run.get("stop_ids", stop_ids)
    if not isinstance(identifiers, (list, tuple)) or len(identifiers) < 2:
        raise ValueError("A scheduled run needs at least two supported stops")
    indices, cursor = [], 0
    for identifier in identifiers:
        try:
            position = stop_ids.index(str(identifier), cursor)
        except ValueError as error:
            raise ValueError("Run stop_ids must be an ordered subset of its line") from error
        indices.append(position)
        cursor = position + 1
    count = len(indices)
    departures = _run_sequence(run.get("departure_seconds"), count, "Departure times")
    observed = observed_line or run.get("source_kind") in {"gps", "timetable"}
    if observed and "arrival_seconds" not in run:
        raise ValueError("Observed runs require actual arrival_seconds")
    arrivals = _run_sequence(run.get("arrival_seconds", departures), count, "Arrival times")
    if any(a > d for a, d in zip(arrivals, departures)) or any(
            a < d for a, d in zip(arrivals[1:], departures[:-1])):
        raise ValueError("Run arrival/departure times overlap or have negative dwell")
    has_trace = "arrival_distance_m" in run or "departure_distance_m" in run
    if observed and not has_trace:
        raise ValueError("Observed runs require per-stop arrival/departure trace distances")
    arrival_distance = departure_distance = None
    if has_trace:
        arrival_distance = _run_sequence(run.get("arrival_distance_m"), count, "Arrival trace distances")
        departure_distance = _run_sequence(run.get("departure_distance_m"), count, "Departure trace distances")
        if any(a > d + 1e-6 for a, d in zip(arrival_distance, departure_distance)) or any(
                a + 1e-6 < d for a, d in zip(arrival_distance[1:], departure_distance[:-1])):
            raise ValueError("Run arrival/departure trace distances must follow traveled order")
    source_kind = run.get("source_kind")
    return {"trip_id": str(run.get("trip_id", index)), "run_index": index,
            "service_date": run.get("service_date"), "source_kind": source_kind,
            "observed_run_id": str(run.get("trip_id", index)) if observed else None,
            "stop_indices": tuple(indices), "positions": {position: k for k, position in enumerate(indices)},
            "arrival_seconds": arrivals, "departure_seconds": departures,
            "arrival_distance_m": arrival_distance, "departure_distance_m": departure_distance,
            "distance_basis": ("observed_gps_trace_between_stop_events" if source_kind == "gps" else
                               "published_timetable_trace_between_stop_events" if source_kind == "timetable" else
                               "per_run_trace_between_stop_events") if has_trace else None}


class DirectedRoadDistances:
    """Projected road distance, including the partial first and last road.

    A bounded cache retains distances only to roads containing supplied stops,
    not a complete road-node tree for every demand point. A forward origin tree
    serves direct and access distances; a reverse destination tree serves all
    egress distances. Same-road backward travel requires a real directed cycle.
    """

    def __init__(self, stops, roads, cache_size=64):
        self.roads = roads
        self.cache_size = int(cache_size)
        if self.cache_size < 1:
            raise ValueError("Distance cache size must be positive")
        self.lengths = {}
        self.next = {}
        self.previous = {identifier: [] for identifier in roads}
        for identifier, road in roads.items():
            shape = road.get("shape", [])
            if len(shape) < 2:
                raise ValueError(f"Road {identifier} needs at least two geometry points")
            length = sum(math.dist(a, b) for a, b in zip(shape, shape[1:]))
            if not math.isfinite(length) or length <= 0:
                raise ValueError(f"Road {identifier} has no positive finite length")
            self.lengths[identifier] = length
            self.next[identifier] = sorted(set(road.get("next", [])) & roads.keys())
            for following in self.next[identifier]:
                self.previous[following].append(identifier)
        self.points = {}
        for stop in stops:
            identifier, road_id = str(stop["id"]), stop["road_id"]
            if identifier in self.points:
                raise ValueError("Stop IDs must be unique")
            if road_id not in roads:
                raise ValueError(f"Stop {identifier} refers to an unknown road")
            x, y = float(stop["x"]), float(stop["y"])
            if not math.isfinite(x) or not math.isfinite(y):
                raise ValueError(f"Stop {identifier} coordinates must be finite")
            self.points[identifier] = (road_id, self._offset(road_id, (x, y)))
        self.targets = {road for road, _ in self.points.values()}
        self.maximum_stop_offset = max((offset for _, offset in self.points.values()), default=0)
        self.cache = OrderedDict()
        self.searches = 0
        self.cache_hits = 0
        self.backend = "python_heap"
        self._sparse = None
        # The source network contains >128,000 road edges. SciPy's compiled
        # sparse Dijkstra removes per-edge Python overhead; the exact heap
        # implementation remains available on minimal dashboard installations.
        try:
            import numpy as np
            from scipy.sparse import csr_matrix
            from scipy.sparse.csgraph import dijkstra
        except ImportError:
            pass
        else:
            self._road_ids = list(roads)
            self._road_indices = {road: index for index, road in enumerate(self._road_ids)}
            source, destination, cost = [], [], []
            for road, following_roads in self.next.items():
                for following in following_roads:
                    source.append(self._road_indices[road])
                    destination.append(self._road_indices[following])
                    cost.append(self.lengths[road])
            graph = csr_matrix((np.asarray(cost, dtype=float), (source, destination)), shape=(len(roads), len(roads)))
            self._sparse = (graph, graph.T.tocsr(), dijkstra)
            self.backend = "scipy_sparse_dijkstra"

    def _offset(self, road_id, point):
        shape = self.roads[road_id]["shape"]
        best, offset, traveled = (math.inf, 0.0), 0.0, 0.0
        for a, b in zip(shape, shape[1:]):
            dx, dy = b[0] - a[0], b[1] - a[1]
            length = math.hypot(dx, dy)
            fraction = min(1, max(0, ((point[0] - a[0]) * dx + (point[1] - a[1]) * dy) / (length * length))) if length else 0
            squared = (point[0] - a[0] - fraction * dx) ** 2 + (point[1] - a[1] - fraction * dy) ** 2
            candidate = (squared, traveled + fraction * length)
            if candidate < best:
                best, offset = candidate, candidate[1]
            traveled += length
        return offset

    def _search(self, road_id, reverse=False, targets=None, max_cost=math.inf, *, use_heap=False):
        self.searches += 1
        remaining = set(self.targets if targets is None else targets)
        if self._sparse is not None and not use_heap:
            graph, reversed_graph, dijkstra = self._sparse
            distances = dijkstra(reversed_graph if reverse else graph, directed=True,
                                 indices=self._road_indices[road_id], limit=max_cost)
            result = {road: float(distances[self._road_indices[road]]) for road in remaining
                      if road != road_id and math.isfinite(distances[self._road_indices[road]])}
            if road_id in remaining:
                # dijkstra sets source distance to zero, whereas a backward
                # same-road trip needs a nonempty return cycle. Close the
                # shortest source-to-predecessor path with its incoming edge.
                neighbors = self.next[road_id] if reverse else self.previous[road_id]
                cycle = min((float(distances[self._road_indices[node]]) + self.lengths[road_id if reverse else node]
                             for node in neighbors), default=math.inf)
                if cycle <= max_cost:
                    result[road_id] = cycle
            return result
        neighbors = self.previous if reverse else self.next
        # Seed adjacent roads rather than road_id itself. This makes a return
        # to the same road represent a genuine nonempty directed cycle.
        distances, pending, result = {}, [], {}
        for node in neighbors[road_id]:
            cost = self.lengths[node if reverse else road_id]
            if cost < distances.get(node, math.inf):
                distances[node] = cost
                heapq.heappush(pending, (cost, node))
        while pending and remaining:
            distance, current = heapq.heappop(pending)
            if distance > max_cost:
                break
            if distance != distances[current]:
                continue
            if current in remaining:
                result[current] = distance
                remaining.remove(current)
            for following in neighbors[current]:
                candidate = distance + self.lengths[following if reverse else current]
                if candidate < distances.get(following, math.inf):
                    distances[following] = candidate
                    heapq.heappush(pending, (candidate, following))
        return result

    def _tree(self, road_id, reverse=False, max_cost=math.inf):
        # Round the safe search radius UP so nearby OD requests can reuse a
        # tree without excluding any path eligible under their exact threshold.
        radius = math.ceil(max_cost / 1000) * 1000 if math.isfinite(max_cost) else math.inf
        key = (road_id, reverse, radius)
        if key in self.cache:
            self.cache_hits += 1
            self.cache.move_to_end(key)
            return self.cache[key]
        result = self._search(road_id, reverse, max_cost=radius)
        self.cache[key] = result
        while len(self.cache) > self.cache_size:
            self.cache.popitem(last=False)
        return result

    def distance(self, origin, destination, *, reverse=False, targeted=False, max_distance=math.inf, use_heap=False):
        source_road, source_offset = self.points[str(origin)]
        target_road, target_offset = self.points[str(destination)]
        if source_road == target_road and target_offset >= source_offset:
            return target_offset - source_offset
        if reverse:
            radius = max_distance + self.maximum_stop_offset
            tree = (self._search(target_road, True, {source_road}, radius, use_heap=use_heap) if targeted else self._tree(target_road, True, radius))
            base = tree.get(source_road, math.inf)
        else:
            radius = max_distance + self.lengths[source_road]
            tree = (self._search(source_road, False, {target_road}, radius, use_heap=use_heap) if targeted else self._tree(source_road, False, radius))
            base = tree.get(target_road, math.inf)
        return max(0, base - source_offset + target_offset)

    def path_distance(self, origin, destination, path):
        source_road, source_offset = self.points[str(origin)]
        target_road, target_offset = self.points[str(destination)]
        if not path or path[0] != source_road or path[-1] != target_road:
            raise ValueError("Bus path endpoints do not match its stops")
        if len(path) == 1:
            # A repeated same-road stop behind the first is not reachable by an
            # empty path, even if its coordinate is physically nearby.
            return target_offset - source_offset if target_offset >= source_offset else math.inf
        return sum(self.lengths[road] for road in path[:-1]) - source_offset + target_offset


class IntermodalPlanner:
    """Choose the feasible line/pair minimizing total first/last-mile distance.

    An ordered pair must use one scheduled trip on one line. The distance
    detour ratio is (access + along-line bus + egress) / direct road distance.
    Access plus egress must also be strictly shorter than alpha times direct
    road travel (alpha defaults to 0.5, with 0 disabling connections);
    fixed bus distance is excluded from that separate microtransit constraint.
    Distances are static planning estimates, not measured native mileage.
    By default, departure times do not enter the initial stop-pair choice.
    The orchestrator selects a real departure after actual access completion.
    The former timetable-feasible choice is available for historical replay.
    """

    def __init__(self, stops, lines, road_index, *, detour_ratio_limit=1.5, feeder_distance_ratio_limit=0.5,
                 access_speed_mps=8.33, transfer_buffer_seconds=60,
                 max_bus_wait_seconds=None, connection_selection="distance_only",
                 horizon_seconds=None, cache_size=64):
        self.detour_ratio_limit = _positive(detour_ratio_limit, "Detour ratio", minimum=1, inclusive=True)
        try:
            self.feeder_distance_ratio_limit = _positive(feeder_distance_ratio_limit, "Feeder distance ratio", inclusive=True)
        except (TypeError, ValueError) as error:
            raise ValueError("Feeder distance ratio must be a finite number between 0 and 1") from error
        if self.feeder_distance_ratio_limit > 1:
            raise ValueError("Feeder distance ratio must be between 0 and 1")
        self.access_speed_mps = _positive(access_speed_mps, "Access speed")
        self.transfer_buffer_seconds = _positive(transfer_buffer_seconds, "Transfer buffer", inclusive=True)
        self.max_bus_wait_seconds = (math.inf if max_bus_wait_seconds is None
                                     else _positive(max_bus_wait_seconds, "Maximum bus wait", inclusive=True))
        if connection_selection not in {"distance_only", "timetable_feasible"}:
            raise ValueError("Connection selection must be distance_only or timetable_feasible")
        self.connection_selection = connection_selection
        self.horizon_seconds = None if horizon_seconds is None else _positive(horizon_seconds, "Horizon")
        self.stops = {str(stop["id"]): dict(stop) for stop in stops}
        self.distances = DirectedRoadDistances(stops, road_index, cache_size)
        self.lines = {}
        self.excluded_lines = []
        for line in lines:
            identifier = str(line["id"])
            if identifier in self.lines:
                raise ValueError("Line IDs must be unique")
            stop_ids = [str(stop) for stop in line["stops"]]
            if len(stop_ids) < 2 or not line.get("schedule"):
                self.excluded_lines.append({"line_id": identifier, "reason": "no_timetable"})
                continue
            if any(stop not in self.stops for stop in stop_ids):
                raise ValueError(f"Line {identifier} refers to an unknown stop")
            runs = [_scheduled_run(run, index, stop_ids, line.get("supply_mode") == "observed_replay")
                    for index, run in enumerate(line["schedule"])]
            # Legacy schedules need their static route geometry. Observed runs
            # already carry the actual per-run trace distances, including runs
            # that skip unsupported stops or traverse a different path.
            static_pairs, basis = {}, "per_run_trace_between_stop_events"
            if any(run["arrival_distance_m"] is None for run in runs):
                if line.get("route_links"):
                    paths = fixed_route_paths(copy.deepcopy(line), stops, road_index)
                    leg_lengths = [self.distances.path_distance(a, b, path)
                                   for a, b, path in zip(stop_ids, stop_ids[1:], paths)]
                    basis = "supplied_directed_route_links"
                else:
                    leg_lengths = [self.distances.distance(a, b, targeted=True, use_heap=True)
                                   for a, b in zip(stop_ids, stop_ids[1:])]
                    basis = "directed_shortest_paths_between_ordered_stops"
                prefix, unreachable = [0.0], [0]
                for length in leg_lengths:
                    prefix.append(prefix[-1] + (length if math.isfinite(length) else 0))
                    unreachable.append(unreachable[-1] + int(not math.isfinite(length)))
                static_pairs = {(i, j): prefix[j] - prefix[i] if unreachable[j] == unreachable[i] else math.inf
                                for i in range(len(stop_ids) - 1) for j in range(i + 1, len(stop_ids))}
            pairs = {(i, j): math.inf for i in range(len(stop_ids) - 1) for j in range(i + 1, len(stop_ids))}
            full_legacy_added = False
            departures = [[] for _ in stop_ids]
            for k, run in enumerate(runs):
                for position, local_index in run["positions"].items():
                    departures[position].append((run["departure_seconds"][local_index], k))
                if run["arrival_distance_m"] is None and len(run["stop_indices"]) == len(stop_ids):
                    if not full_legacy_added:
                        pairs = {pair: min(value, static_pairs[pair]) for pair, value in pairs.items()}
                        full_legacy_added = True
                    continue
                for a, i in enumerate(run["stop_indices"][:-1]):
                    for b in range(a + 1, len(run["stop_indices"])):
                        j = run["stop_indices"][b]
                        distance = (run["arrival_distance_m"][b] - run["departure_distance_m"][a]
                                    if run["arrival_distance_m"] is not None else static_pairs[i, j])
                        if distance > 1e-6:
                            pairs[i, j] = min(pairs[i, j], distance)
            for ordered in departures:
                ordered.sort()
            self.lines[identifier] = {"id": identifier, "name": line.get("name", identifier),
                                      "route_id": line.get("route_id", identifier), "stops": stop_ids,
                                      "runs": runs, "departures": departures, "distances": pairs,
                                      "static_distances": static_pairs, "distance_basis": basis}
        self.fixed_ids = sorted({stop for line in self.lines.values() for stop in line["stops"]})

    def _departure(self, line, board_index, alight_index, ready_seconds, max_wait_seconds, *,
                   apply_transfer_buffer=True, max_bus_distance_m=math.inf):
        earliest = ready_seconds + (self.transfer_buffer_seconds if apply_transfer_buffer else 0)
        ordered = line["departures"][board_index]
        index = bisect_left(ordered, (earliest - 1e-8, -1))
        while index < len(ordered):
            departure, run_index = ordered[index]
            if departure - ready_seconds > max_wait_seconds + 1e-8:
                return None
            run = line["runs"][run_index]
            if (not apply_transfer_buffer and run["observed_run_id"] is not None
                    and departure <= ready_seconds):
                # Rechecks run while native time is paused after this tick's
                # stop events. A newly injected request cannot board a replay
                # departure that already executed. A fractional later clock
                # remains eligible and is rounded upward by native deployment.
                index += 1
                continue
            board = run["positions"][board_index]
            alight = run["positions"].get(alight_index)
            if alight is None or alight <= board:
                index += 1
                continue
            arrival = run["arrival_seconds"][alight]
            distance = (run["arrival_distance_m"][alight] - run["departure_distance_m"][board]
                        if run["arrival_distance_m"] is not None else line["static_distances"][board_index, alight_index])
            if (math.isfinite(distance) and 1e-6 < distance <= max_bus_distance_m + 1e-6
                    and (self.horizon_seconds is None or arrival <= self.horizon_seconds)):
                return {"trip_id": run["trip_id"], "run_index": run["run_index"], "service_date": run["service_date"],
                        "source_kind": run["source_kind"], "observed_run_id": run["observed_run_id"],
                        "board_arrival_seconds": run["arrival_seconds"][board],
                        "board_departure_seconds": departure, "alight_arrival_seconds": arrival,
                        "alight_departure_seconds": run["departure_seconds"][alight],
                        "bus_distance_m": distance,
                        "bus_distance_basis": run["distance_basis"] or line["distance_basis"],
                        "bus_wait_seconds": departure - ready_seconds}
            index += 1
        return None

    def next_departure(self, line_id, board_stop_id, alight_stop_id, ready_seconds, *,
                       max_wait_seconds=None, max_bus_distance_m=None):
        """Find a departure at/after actual boarding-ready time.

        The controller supplies max(current time, access completion + transfer
        buffer). This method does not add the buffer a second time. Observed
        departures at that native tick have already executed and are excluded.
        """
        ready_seconds = _positive(ready_seconds, "Ready time", inclusive=True)
        maximum = self.max_bus_wait_seconds if max_wait_seconds is None else _positive(max_wait_seconds, "Maximum bus wait", inclusive=True)
        distance_limit = math.inf if max_bus_distance_m is None else _positive(max_bus_distance_m, "Maximum bus distance", inclusive=True)
        line = self.lines.get(str(line_id))
        if line is None:
            return None
        candidates = []
        for i, board in enumerate(line["stops"]):
            if board != str(board_stop_id):
                continue
            for j in range(i + 1, len(line["stops"])):
                if line["stops"][j] == str(alight_stop_id):
                    result = self._departure(line, i, j, ready_seconds, maximum,
                                             apply_transfer_buffer=False, max_bus_distance_m=distance_limit)
                    if result:
                        candidates.append(result)
        return min(candidates, key=lambda row: (row["board_departure_seconds"], row["alight_arrival_seconds"], row["trip_id"])) if candidates else None

    def plan(self, origin_id, destination_id, request_seconds):
        origin_id, destination_id = str(origin_id), str(destination_id)
        request_seconds = _positive(request_seconds, "Request time", inclusive=True)
        if origin_id not in self.stops or destination_id not in self.stops:
            raise ValueError("Journey origin and destination must be existing stops")
        direct = self.distances.distance(origin_id, destination_id, targeted=True)
        result = {"mode": "direct", "origin_id": origin_id, "destination_id": destination_id,
                  "request_seconds": request_seconds, "direct_distance_m": direct if math.isfinite(direct) else None,
                  "planned_microtransit_distance_m": direct if math.isfinite(direct) else None,
                  "planned_microtransit_saved_m": 0.0 if math.isfinite(direct) else None,
                  "planned_microtransit_saved_fraction": 0.0 if math.isfinite(direct) and direct > 0 else None,
                  "microtransit_mileage_reduction_required": True,
                  "feeder_distance_ratio_limit": self.feeder_distance_ratio_limit,
                  "max_feeder_distance_m": direct * self.feeder_distance_ratio_limit if math.isfinite(direct) else None,
                  "planned_feeder_distance_ratio": 1.0 if math.isfinite(direct) and direct > 0 else None,
                  "detour_ratio_limit": self.detour_ratio_limit,
                  "connection_selection": self.connection_selection,
                  "fallback_reason": ("no_feasible_timetable_pair" if self.connection_selection == "timetable_feasible"
                                      else "no_distance_eligible_stop_pair"),
                  "candidate_audit": {"ordered_pairs": sum(len(line["distances"]) for line in self.lines.values()),
                                      "schedule_filter_applied": self.connection_selection == "timetable_feasible",
                                      "evaluated_pairs": 0, "distance_eligible_pairs": 0, "schedule_eligible_pairs": 0,
                                      "microtransit_saving_pairs": 0, "rejected_no_microtransit_saving_pairs": 0,
                                      "feeder_distance_eligible_pairs": 0, "rejected_feeder_distance_ratio_pairs": 0,
                                      "pruned_by_closeness": 0, "lines_with_timetables": len(self.lines)}}
        if not math.isfinite(direct) or direct <= 0:
            result["fallback_reason"] = "no_positive_directed_direct_distance"
            return result
        # Do not turn floating-point equality into an artificial mileage saving.
        # The relative component also protects very long directed paths.
        savings_tolerance = max(1e-6, direct * 1e-9)
        result["microtransit_savings_tolerance_m"] = savings_tolerance
        if not self.lines:
            result["fallback_reason"] = "no_scheduled_bus_lines"
            return result
        if self.feeder_distance_ratio_limit == 0:
            result["fallback_reason"] = "feeder_distance_ratio_limit_zero"
            return result
        feeder_budget = result["max_feeder_distance_m"]
        # No eligible feeder can exceed the entire detour budget. Bounding
        # searches by that budget is exact, unlike keeping only nearest K stops.
        budget = direct * self.detour_ratio_limit
        access = {stop: self.distances.distance(origin_id, stop, max_distance=budget) for stop in self.fixed_ids}
        egress = {stop: self.distances.distance(stop, destination_id, reverse=True, max_distance=budget) for stop in self.fixed_ids}
        best, best_key = None, None
        audit = result["candidate_audit"]
        for line in sorted(self.lines.values(), key=lambda row: row["id"]):
            stop_ids = line["stops"]
            for i in sorted(range(len(stop_ids) - 1), key=lambda k: (access[stop_ids[k]], k)):
                board = stop_ids[i]
                a = access[board]
                ordered_alights = sorted(range(i + 1, len(stop_ids)), key=lambda k: (egress[stop_ids[k]], k))
                for position, j in enumerate(ordered_alights):
                    alight = stop_ids[j]
                    e = egress[alight]
                    if best_key is not None and a + e > best_key[0]:
                        audit["pruned_by_closeness"] += len(ordered_alights) - position
                        break
                    audit["evaluated_pairs"] += 1
                    bus = line["distances"][i, j]
                    total = a + bus + e
                    # All three legs have positive travel. Zero-distance feeder
                    # cases use the ordinary direct fallback, avoiding phantom
                    # transfer requests at identical endpoints.
                    if not all(math.isfinite(v) and v > 1e-6 for v in (a, bus, e)) or total / direct > self.detour_ratio_limit + 1e-9:
                        continue
                    board_zone, alight_zone = self.stops[board].get("zone_id"), self.stops[alight].get("zone_id")
                    if board == alight or board_zone is not None and board_zone == alight_zone:
                        continue
                    audit["distance_eligible_pairs"] += 1
                    microtransit_distance = a + e
                    microtransit_saved = direct - microtransit_distance
                    if microtransit_saved <= savings_tolerance:
                        audit["rejected_no_microtransit_saving_pairs"] += 1
                        continue
                    audit["microtransit_saving_pairs"] += 1
                    if feeder_budget - microtransit_distance <= savings_tolerance:
                        audit["rejected_feeder_distance_ratio_pairs"] += 1
                        continue
                    audit["feeder_distance_eligible_pairs"] += 1
                    max_bus_distance = budget - a - e
                    timing = {}
                    if self.connection_selection == "timetable_feasible":
                        ready = request_seconds + a / self.access_speed_mps
                        departure = self._departure(line, i, j, ready, self.max_bus_wait_seconds,
                                                    max_bus_distance_m=max_bus_distance)
                        if departure is None:
                            continue
                        bus = departure["bus_distance_m"]
                        total = a + bus + e
                        audit["schedule_eligible_pairs"] += 1
                        key = (a + e, total, departure["board_departure_seconds"], line["id"], i, j)
                        timing = {"planned_access_arrival_seconds": ready,
                                  "planned_destination_arrival_seconds": departure["alight_arrival_seconds"] + e / self.access_speed_mps,
                                  **departure}
                    else:
                        # Spatial reference only: the shortest supported trace
                        # for this ordered pair, independent of request time.
                        # A real qualifying run is chosen after actual access.
                        key = (a + e, total, line["id"], i, j)
                        timing = {"bus_distance_basis": "minimum_supported_run_distance_for_stop_pair"}
                    if best_key is None or key < best_key:
                        best_key = key
                        best = {"mode": "intermodal", "line_id": line["id"], "route_id": line["route_id"],
                                "line_name": line["name"], "board_stop_id": board, "alight_stop_id": alight,
                                "board_stop_index": i, "alight_stop_index": j,
                                "access_distance_m": a, "bus_distance_m": bus, "egress_distance_m": e,
                                "planned_microtransit_distance_m": microtransit_distance,
                                "planned_microtransit_saved_m": microtransit_saved,
                                "planned_microtransit_saved_fraction": microtransit_saved / direct,
                                "planned_feeder_distance_ratio": microtransit_distance / direct,
                                "max_bus_distance_m": max_bus_distance,
                                "total_distance_m": total, "detour_ratio": total / direct,
                                "planning_bus_distance_m": bus,
                                "planning_bus_distance_basis": timing.get("bus_distance_basis"),
                                "selection": "minimum_access_plus_egress_distance_among_feasible_pairs",
                                **timing}
        if best is not None:
            result.update(best)
            result["fallback_reason"] = None
        elif not audit["distance_eligible_pairs"]:
            result["fallback_reason"] = "no_ordered_stop_pair_within_detour_limit"
        elif not audit["microtransit_saving_pairs"]:
            result["fallback_reason"] = "no_ordered_stop_pair_reducing_microtransit_mileage"
        elif not audit["feeder_distance_eligible_pairs"]:
            result["fallback_reason"] = "no_ordered_stop_pair_within_feeder_distance_ratio_limit"
        return result
