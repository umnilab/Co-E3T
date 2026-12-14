"""Conservative mileage bounds from a queried METS-R routing topology.

These bounds are an acceleration certificate, not replacement route answers.
The native route oracle chooses a route using its routing weights and reports
the full lengths of both endpoint roads plus intervening roads/connectors.
On the complete native physical-road topology, every such route projects to a
directed walk. The shortest sum of native physical-road lengths is therefore
no larger than its reported mileage: omitted connector lengths are nonnegative,
and ignoring lane permissions only enlarges the allowed set. A topology with
explicit connector nodes works too, provided it represents every native route.

Never construct this graph from projected SUMO shape lengths or partial-road
offsets. ``query_routing_graph(topology_only=True)`` or the collector's persisted
``routingTopology`` records supply the required native lengths and adjacency.
No departure time, vehicle capacity, pickup travel or fleet assignment enters
these static bounds. A route query still supplies every reported route/mileage.
"""
from __future__ import annotations

from collections import OrderedDict
import heapq
import math


class NativeRouteLowerBounds:
    """Cached forward/reverse shortest native-length bounds, in metres.

    ``graph`` is a complete queried NetworkX-style directed topology. Node
    ``length`` (or ``distance``) is authoritative; edge weights are ignored.
    Missing topology, dangling adjacency, unknown endpoints and disconnected
    endpoints yield zero, conservatively forcing the actual native query.
    """

    def __init__(self, graph, *, cache_size=8, use_scipy=True):
        records = [
            {"segmentId": str(node),
             "length": attributes.get("length", attributes.get("distance")),
             "downstreamIds": [str(target) for target in graph.successors(node)]}
            for node, attributes in graph.nodes(data=True)
        ]
        self._initialize(records, cache_size=cache_size, use_scipy=use_scipy)

    @classmethod
    def from_records(cls, records, *, cache_size=8, use_scipy=True):
        """Accept normalized collector records without building NetworkX first."""
        instance = cls.__new__(cls)
        instance._initialize(records, cache_size=cache_size, use_scipy=use_scipy)
        return instance

    def _initialize(self, records, *, cache_size, use_scipy):
        if isinstance(cache_size, bool) or int(cache_size) != cache_size or cache_size < 1:
            raise ValueError("cache_size must be a positive integer")
        self.cache_size = int(cache_size)
        self.lengths, self.next = {}, {}
        self.available = True
        for record in records:
            identifier = str(record["segmentId"])
            if identifier in self.lengths:
                raise ValueError(f"Duplicate native topology segment: {identifier}")
            value = record.get("length")
            if value is None:
                # An incomplete snapshot cannot certify exclusions.
                self.available = False
                value = 0.0
            length = float(value)
            if not math.isfinite(length) or length < 0:
                raise ValueError("Native topology lengths must be finite and nonnegative")
            self.lengths[identifier] = length
            self.next[identifier] = tuple(sorted({str(item) for item in record.get("downstreamIds", [])}))
        identifiers = set(self.lengths)
        if not identifiers or any(set(targets) - identifiers for targets in self.next.values()):
            self.available = False
        self.previous = {identifier: [] for identifier in identifiers}
        for source, targets in self.next.items():
            for target in targets:
                if target in self.previous:
                    self.previous[target].append(source)
        self._cache = OrderedDict()
        self.searches = self.cache_hits = 0
        self.backend = "python_heap"
        self._sparse = None
        if self.available and use_scipy:
            try:
                import numpy as np
                from scipy.sparse import csr_matrix
                from scipy.sparse.csgraph import dijkstra
            except ImportError:
                pass
            else:
                self._ids = sorted(identifiers)
                self._indices = {identifier: i for i, identifier in enumerate(self._ids)}
                source_indices, target_indices, values = [], [], []
                for source in self._ids:
                    for target in self.next[source]:
                        source_indices.append(self._indices[source])
                        target_indices.append(self._indices[target])
                        values.append(self.lengths[source])
                graph = csr_matrix((np.asarray(values, dtype=float),
                                    (source_indices, target_indices)),
                                   shape=(len(self._ids), len(self._ids)))
                self._sparse = graph, graph.T.tocsr(), dijkstra
                self.backend = "scipy_sparse_dijkstra"

    def _tree(self, endpoint, reverse=False):
        key = endpoint, reverse
        if key in self._cache:
            self.cache_hits += 1
            self._cache.move_to_end(key)
            return self._cache[key]
        self.searches += 1
        if self._sparse is not None:
            graph, reversed_graph, dijkstra = self._sparse
            distances = dijkstra(reversed_graph if reverse else graph, directed=True,
                                 indices=self._indices[endpoint])
        else:
            distances, pending = {endpoint: 0.0}, [(0.0, endpoint)]
            while pending:
                distance, current = heapq.heappop(pending)
                if distance != distances[current]:
                    continue
                targets = self.previous[current] if reverse else self.next[current]
                for following in targets:
                    cost = self.lengths[following if reverse else current]
                    candidate = distance + cost
                    if candidate < distances.get(following, math.inf):
                        distances[following] = candidate
                        heapq.heappush(pending, (candidate, following))
        self._cache[key] = distances
        while len(self._cache) > self.cache_size:
            self._cache.popitem(last=False)
        return distances

    def _value(self, distances, identifier):
        if identifier not in self.lengths:
            return math.inf
        if self._sparse is None:
            return distances.get(identifier, math.inf)
        return float(distances[self._indices[identifier]])

    def from_origin(self, origin, destinations):
        """Return ``{destination_road: lower_bound_m}`` using one forward tree."""
        origin, destinations = str(origin), [str(item) for item in destinations]
        if not self.available or origin not in self.lengths:
            return dict.fromkeys(destinations, 0.0)
        tree = self._tree(origin)
        result = {}
        for destination in destinations:
            cost = self._value(tree, destination)
            result[destination] = cost + self.lengths[destination] if math.isfinite(cost) else 0.0
        return result

    def to_destination(self, origins, destination):
        """Return ``{origin_road: lower_bound_m}`` using one reverse tree."""
        origins, destination = [str(item) for item in origins], str(destination)
        if not self.available or destination not in self.lengths:
            return dict.fromkeys(origins, 0.0)
        tree = self._tree(destination, reverse=True)
        result = {}
        for origin in origins:
            cost = self._value(tree, origin)
            result[origin] = cost + self.lengths[destination] if math.isfinite(cost) else 0.0
        return result

    def distance(self, origin, destination):
        return self.from_origin(origin, [destination])[str(destination)]


def candidate_prune_reason(access_lower_bound_m, egress_lower_bound_m,
                           bus_lower_bound_m, direct_distance_m, *,
                           alpha=0.75, detour_ratio_limit=1.5,
                           best_feeder_distance_m=math.inf):
    """Return a certified exclusion reason, or ``None`` requiring evaluation.

    Eligibility is ``alpha * direct - feeders > max(1e-6, direct * 1e-9)``
    and ``(feeders + bus) / direct <= detour_limit + 1e-9``. A second
    conservative numerical guard weakens each pruning decision. Equality with
    the best feeder value is retained because the total-distance/ID tie-break
    may improve. This helper never chooses the best stop pair itself.
    """
    values = tuple(float(value) for value in
                   (access_lower_bound_m, egress_lower_bound_m,
                    bus_lower_bound_m, direct_distance_m, alpha, detour_ratio_limit))
    access, egress, bus, direct, alpha, detour = values
    if not all(math.isfinite(value) for value in values):
        raise ValueError("Bounds and policy values must be finite")
    if min(access, egress, bus) < 0 or direct <= 0 or not 0 <= alpha <= 1 or detour < 1:
        raise ValueError("Invalid mileage bound or matching policy")
    best = float(best_feeder_distance_m)
    if math.isnan(best) or best < 0:
        raise ValueError("Best feeder distance must be nonnegative or positive infinity")
    if alpha == 0:
        return "zero_feeder_budget"
    feeders = access + egress
    tolerance = max(1e-6, direct * 1e-9)
    guard = max(tolerance, (feeders + bus) * 1e-9)
    if feeders - guard >= alpha * direct - tolerance:
        return "feeder_ratio_lower_bound"
    if feeders + bus - guard > direct * (detour + 1e-9):
        return "total_detour_lower_bound"
    if math.isfinite(best) and feeders > best + guard:
        return "worse_feeder_lower_bound"
    return None


def verify_native_route_bound(lower_bound_m, record, *, tolerance_m=1e-6):
    """Independently check a returned route's mileage decomposition and bound."""
    distance = float(record["distance"])
    road = float(record["roadDistance"])
    connector = float(record["connectorDistance"])
    bound = float(lower_bound_m)
    if not all(math.isfinite(value) and value >= 0 for value in (distance, road, connector, bound)):
        raise ValueError("Native route mileage and lower bound must be finite and nonnegative")
    tolerance = max(float(tolerance_m), distance * 1e-9)
    if abs(distance - road - connector) > tolerance:
        raise ValueError("Native road plus connector mileage does not equal total mileage")
    if bound > distance + tolerance:
        raise ValueError("Lower bound exceeds the returned native route mileage")
    return True
