"""Independent examples and exhaustive checks for native mileage bounds."""
import math
import unittest

from demo.transit_dashboard.matching_bounds import (
    NativeRouteLowerBounds, candidate_prune_reason, verify_native_route_bound,
)


def records():
    # Two routes A->B->D (60m) and A->C->D (90m), plus a directed cycle.
    return [
        {"segmentId": "A", "length": 10, "downstreamIds": ["B", "C"]},
        {"segmentId": "B", "length": 20, "downstreamIds": ["D"]},
        {"segmentId": "C", "length": 50, "downstreamIds": ["D"]},
        {"segmentId": "D", "length": 30, "downstreamIds": ["A"]},
        {"segmentId": "isolated", "length": 7, "downstreamIds": []},
    ]


class NativeBoundTests(unittest.TestCase):
    def test_full_endpoint_roads_and_reverse_tree(self):
        bounds = NativeRouteLowerBounds.from_records(records())
        self.assertEqual(bounds.distance("A", "D"), 60)
        self.assertEqual(bounds.distance("A", "A"), 10)
        self.assertEqual(bounds.distance("D", "B"), 60)
        for source in ("A", "B", "C", "D"):
            forward = bounds.from_origin(source, ["A", "B", "C", "D"])
            for target, value in forward.items():
                self.assertEqual(value, bounds.to_destination([source], target)[source])

    def test_native_fast_route_can_be_longer_and_connectors_are_relaxed(self):
        bounds = NativeRouteLowerBounds.from_records(records())
        # The native travel-time optimum could choose A-C-D, plus connectors.
        self.assertTrue(verify_native_route_bound(bounds.distance("A", "D"), {
            "distance": 99, "roadDistance": 90, "connectorDistance": 9}))
        with self.assertRaisesRegex(ValueError, "exceeds"):
            verify_native_route_bound(100, {"distance": 99, "roadDistance": 90, "connectorDistance": 9})
        with self.assertRaisesRegex(ValueError, "does not equal"):
            verify_native_route_bound(60, {"distance": 99, "roadDistance": 80, "connectorDistance": 9})

    def test_explicit_zero_length_connector_and_duplicate_adjacency(self):
        rows = [
            {"segmentId": "A", "length": 10, "downstreamIds": [":c", ":c"]},
            {"segmentId": ":c", "length": 0, "downstreamIds": ["B"]},
            {"segmentId": "B", "length": 20, "downstreamIds": []},
        ]
        for use_scipy in (True, False):
            bounds = NativeRouteLowerBounds.from_records(rows, use_scipy=use_scipy)
            self.assertEqual(bounds.distance("A", "B"), 30)
            self.assertEqual(bounds.to_destination(["A"], "B"), {"A": 30})

    def test_missing_unreachable_or_incomplete_snapshot_forces_query(self):
        bounds = NativeRouteLowerBounds.from_records(records())
        for origin, target in (("A", "missing"), ("missing", "A"), ("A", "isolated")):
            self.assertEqual(bounds.distance(origin, target), 0)
            self.assertEqual(bounds.to_destination([origin], target)[origin], 0)
        for rows in ([], [{"segmentId": "A", "length": 10, "downstreamIds": ["unknown"]}],
                     [{"segmentId": "A", "downstreamIds": []}]):
            incomplete = NativeRouteLowerBounds.from_records(rows)
            self.assertFalse(incomplete.available)
            self.assertEqual(incomplete.distance("A", "A"), 0)

    def test_scipy_heap_and_exhaustive_simple_paths_agree(self):
        rows = records()
        lengths = {row["segmentId"]: row["length"] for row in rows}
        next_roads = {row["segmentId"]: row["downstreamIds"] for row in rows}

        def exhaustive(source, destination):
            answers, pending = [], [(source, (source,), lengths[source])]
            while pending:
                current, path, cost = pending.pop()
                if current == destination:
                    answers.append(cost)
                    continue
                for following in next_roads[current]:
                    if following not in path:
                        pending.append((following, path + (following,), cost + lengths[following]))
            return min(answers, default=0)

        for use_scipy in (True, False):
            bounds = NativeRouteLowerBounds.from_records(rows, cache_size=2, use_scipy=use_scipy)
            for source in lengths:
                for destination in lengths:
                    self.assertEqual(bounds.distance(source, destination), exhaustive(source, destination))
            self.assertLessEqual(len(bounds._cache), 2)
            bounds.from_origin("A", ["B", "D"])
            searches = bounds.searches
            bounds.from_origin("A", ["C"])
            self.assertEqual(bounds.searches, searches)
            self.assertGreater(bounds.cache_hits, 0)

    def test_graph_weights_are_ignored_in_favor_of_native_lengths(self):
        import networkx as nx
        graph = nx.DiGraph()
        graph.add_node("a", length=7)
        graph.add_node("b", length=11)
        graph.add_edge("a", "b", weight=999, distance=999)
        self.assertEqual(NativeRouteLowerBounds(graph).distance("a", "b"), 18)


class ConservativePruningTests(unittest.TestCase):
    def test_budget_boundary_and_primary_ties_are_conservative(self):
        self.assertEqual(candidate_prune_reason(400, 400, 10, 1000), "feeder_ratio_lower_bound")
        self.assertIsNone(candidate_prune_reason(375, 375 - 2e-6, 10, 1000))
        self.assertIsNone(candidate_prune_reason(100, 100, 10, 1000, best_feeder_distance_m=200))
        self.assertIsNone(candidate_prune_reason(100, 100 + 1e-7, 10, 1000, best_feeder_distance_m=200))
        self.assertEqual(candidate_prune_reason(100, 101, 10, 1000, best_feeder_distance_m=200),
                         "worse_feeder_lower_bound")
        self.assertEqual(candidate_prune_reason(100, 100, 1400, 1000), "total_detour_lower_bound")
        self.assertEqual(candidate_prune_reason(0, 0, 10, 1000, alpha=0), "zero_feeder_budget")

    def test_exhaustive_pruning_never_excludes_a_feasible_improving_pair(self):
        # Every lower bound is <= the independently specified actual oracle value.
        for direct in (10., 100., 1000.):
            tolerance = max(1e-6, direct * 1e-9)
            for actual_a in (0., .1 * direct, .3 * direct, .8 * direct):
                for actual_e in (0., .1 * direct, .3 * direct, .8 * direct):
                    for bus in (.1 * direct, direct, 2 * direct):
                        for scale in (0., .5, 1.):
                            best = .5 * direct
                            reason = candidate_prune_reason(actual_a * scale, actual_e * scale,
                                                            bus, direct, best_feeder_distance_m=best)
                            feasible = (.75 * direct - actual_a - actual_e > tolerance
                                        and (actual_a + actual_e + bus) / direct <= 1.5 + 1e-9)
                            if feasible and actual_a + actual_e <= best:
                                self.assertIsNone(reason)

    def test_invalid_values_do_not_silently_certify_exclusion(self):
        for value in (math.nan, math.inf, -1):
            with self.assertRaises(ValueError):
                candidate_prune_reason(value, 0, 0, 100)
        for value in (math.nan, math.inf, -1):
            bad = records()
            bad[0]["length"] = value
            with self.assertRaises(ValueError):
                NativeRouteLowerBounds.from_records(bad)


if __name__ == "__main__":
    unittest.main()
