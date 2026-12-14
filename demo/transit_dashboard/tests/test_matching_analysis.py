"""Historical road-mileage selection, independent of native query transport."""

import unittest

from demo.transit_dashboard.matching_analysis import (
    METERS_PER_MILE, aggregate_matches, enumerate_bus_pairs, road_pair_key, select_connection,
)


def candidate(name, bus_m=400, *, line="line-a", board_index=0, alight_index=1):
    return {"line_id": line, "route_id": line, "line_name": line,
            "board_index": board_index, "alight_index": alight_index,
            "board_stop_id": f"board-{name}", "alight_stop_id": f"alight-{name}",
            "board_road_id": f"b-{name}", "alight_road_id": f"a-{name}",
            "bus_distance_m": bus_m, "minimum_trace_run_id": f"run-{name}"}


def distances(*rows):
    result = {}
    for pair, access, egress in rows:
        result[road_pair_key("origin", pair["board_road_id"])] = access
        result[road_pair_key(pair["alight_road_id"], "destination")] = egress
    return result


class MatchingSelectionTests(unittest.TestCase):
    def choose(self, pairs, native, **kwargs):
        return select_connection(1000, pairs, native, "origin", "destination", **kwargs)

    def test_alpha_point75_is_strict_and_retains_clear_below_boundary(self):
        pair = candidate("boundary", bus_m=200)
        for feeder, expected in ((750.001, "direct"), (750.0, "direct"), (749.999, "connecting")):
            with self.subTest(feeder=feeder):
                result = self.choose([pair], distances((pair, 250, feeder - 250)), alpha=.75)
                self.assertEqual(result["mode"], expected)
                if expected == "connecting":
                    self.assertAlmostEqual(result["saved_m"], 250.001)

    def test_alpha_zero_falls_back_and_one_adds_no_extra_savings_threshold(self):
        pair = candidate("near-direct", bus_m=50)
        native = distances((pair, 400, 550))
        self.assertEqual(self.choose([pair], native, alpha=0)["selected_microtransit_m"], 1000)
        self.assertEqual(self.choose([pair], native, alpha=.75)["mode"], "direct")
        result = self.choose([pair], native, alpha=1)
        self.assertEqual(result["selected_microtransit_m"], 950)
        self.assertEqual(result["saved_m"], 50)
        self.assertEqual(self.choose([pair], distances((pair, 400, 600)), alpha=1)["mode"], "direct")

    def test_global_feeder_minimum_survives_detour_invalid_nearest_pair(self):
        nearest = candidate("nearest", bus_m=1600)
        minimum = candidate("minimum", bus_m=900)
        nearest_access = candidate("nearest-access", bus_m=100)
        alternatives = [nearest_access, nearest, minimum]
        native = distances((nearest, 10, 10), (minimum, 150, 100), (nearest_access, 1, 600))
        result = self.choose(alternatives, native, return_candidates=True)
        self.assertEqual(result["selected"]["board_stop_id"], minimum["board_stop_id"])
        self.assertEqual(result["selected_microtransit_m"], 250)
        self.assertEqual(result["native_evaluated_pairs"], 3)
        self.assertEqual(result["eligible_pairs"], 2)
        invalid = next(row for row in result["candidate_rows"] if row["board_stop_id"] == nearest["board_stop_id"])
        self.assertFalse(invalid["eligible"])
        self.assertEqual(invalid["feeder_m"], 20)
        self.assertGreater(invalid["detour_ratio"], 1.5)

    def test_equal_feeder_distance_prefers_total_path_then_stable_line_and_occurrence(self):
        longer_bus = candidate("long", bus_m=500, line="A", board_index=0)
        later_line = candidate("later-line", bus_m=400, line="Z", board_index=0)
        later_board = candidate("later-board", bus_m=400, line="B", board_index=2, alight_index=3)
        later_alight = candidate("later-alight", bus_m=400, line="B", board_index=1, alight_index=4)
        expected = candidate("expected", bus_m=400, line="B", board_index=1, alight_index=3)
        pairs = [longer_bus, later_line, later_board, later_alight, expected]
        native = distances(*[(pair, 100, 100) for pair in pairs])
        first = self.choose(pairs, native, return_candidates=True)
        second = self.choose(list(reversed(pairs)), native, return_candidates=True)
        self.assertEqual(first, second)
        self.assertEqual(first["selected"]["board_stop_id"], expected["board_stop_id"])
        self.assertEqual([row["board_stop_id"] for row in first["candidate_rows"]],
                         [expected["board_stop_id"], later_alight["board_stop_id"], later_board["board_stop_id"],
                          later_line["board_stop_id"], longer_bus["board_stop_id"]])

    def test_missing_native_route_raises_but_confirmed_unreachable_is_explicit_none(self):
        pair = candidate("missing")
        complete = distances((pair, 100, 100))
        for missing in complete:
            with self.subTest(missing=missing):
                with self.assertRaises(KeyError):
                    self.choose([pair], {key: value for key, value in complete.items() if key != missing})
        for access, egress in ((None, 100), (100, None), (None, None)):
            with self.subTest(access=access, egress=egress):
                result = self.choose([pair], distances((pair, access, egress)), return_candidates=True)
                self.assertEqual(result["mode"], "direct")
                self.assertEqual(result["selected_microtransit_m"], 1000)
                self.assertEqual(result["candidate_rows"], [])

    def test_passenger_detour_boundary_and_two_positive_feeders_are_required(self):
        pair = candidate("detour", bus_m=1100)
        self.assertEqual(self.choose([pair], distances((pair, 200, 200)), detour=1.5)["mode"], "connecting")
        pair["bus_distance_m"] = 1100.01
        self.assertEqual(self.choose([pair], distances((pair, 200, 200)), detour=1.5)["mode"], "direct")
        pair["bus_distance_m"] = 400
        for access, egress in ((0, 100), (100, 0)):
            self.assertEqual(self.choose([pair], distances((pair, access, egress)))["mode"], "direct")

    def test_nonfinite_or_negative_native_and_bus_distances_fail_explicitly(self):
        for field in ("access", "egress", "bus"):
            for invalid in (float("nan"), float("inf"), -float("inf"), -0.1):
                with self.subTest(field=field, invalid=invalid):
                    pair = candidate("invalid", bus_m=invalid if field == "bus" else 400)
                    native = distances((pair, invalid if field == "access" else 100,
                                        invalid if field == "egress" else 100))
                    with self.assertRaisesRegex(ValueError, "finite and nonnegative"):
                        self.choose([pair], native, return_candidates=True)

    def test_nonnumeric_native_distance_never_becomes_a_direct_fallback(self):
        pair = candidate("malformed")
        for invalid in ("100", {}, []):
            with self.subTest(invalid=invalid):
                with self.assertRaises((ValueError, TypeError)):
                    self.choose([pair], distances((pair, invalid, 100)))

    def test_invalid_alpha_and_detour_are_rejected_before_any_native_lookup(self):
        pair = candidate("invalid-controls")
        for alpha in (-.01, 1.01, float("nan"), float("inf"), -float("inf")):
            with self.subTest(alpha=alpha):
                with self.assertRaisesRegex(ValueError, "Alpha must be"):
                    self.choose([pair], {}, alpha=alpha)
        for detour in (0, .999, float("nan"), float("inf"), -float("inf")):
            with self.subTest(detour=detour):
                with self.assertRaisesRegex(ValueError, "detour must be"):
                    self.choose([pair], {}, detour=detour)

    def test_invalid_direct_distance_never_reaches_candidate_matching(self):
        pair = candidate("invalid-direct")
        for direct in (0, -1, float("nan"), float("inf"), -float("inf")):
            with self.subTest(direct=direct):
                with self.assertRaisesRegex(ValueError, "Direct native distance must be positive and finite"):
                    select_connection(direct, [pair], {}, "origin", "destination")

    def test_vehicle_miles_count_original_requests_not_reported_passengers(self):
        matches = [
            {"direct_m": METERS_PER_MILE, "selected_microtransit_m": METERS_PER_MILE / 2,
             "mode": "connecting", "passengers": 6},
            {"direct_m": 2 * METERS_PER_MILE, "selected_microtransit_m": 2 * METERS_PER_MILE,
             "mode": "direct", "passengers": 1},
        ]
        totals = aggregate_matches(matches)
        self.assertEqual(totals["requests"], 2)
        self.assertEqual(totals["passengers"], 7)
        self.assertEqual(totals["connecting_requests"], 1)
        self.assertEqual(totals["connecting_passengers"], 6)
        self.assertAlmostEqual(totals["direct_vehicle_miles"], 3)
        self.assertAlmostEqual(totals["connecting_policy_vehicle_miles"], 2.5)
        self.assertAlmostEqual(totals["saved_vehicle_miles"], .5)
        self.assertAlmostEqual(totals["saved_fraction"], 1 / 6)
        self.assertIsNone(aggregate_matches([])["saved_fraction"])


class OrderedBusPairTests(unittest.TestCase):
    def setUp(self):
        self.stops = [{"id": name, "road_id": f"road-{name}"} for name in "ABCD"]

    @staticmethod
    def bus_run(identifier, stop_ids, arrivals, departures):
        return {"trip_id": identifier, "stop_ids": stop_ids, "arrival_distance_m": arrivals,
                "departure_distance_m": departures, "source_kind": "observed_trace"}

    def test_all_ordered_pairs_choose_minimum_along_run_trace_including_partial_patterns(self):
        line = {"id": "L", "route_id": "R", "stops": list("ABCD"), "schedule": [
            self.bus_run("full", list("ABCD"), [0, 100, 300, 600], [10, 110, 310, 610]),
            self.bus_run("partial", list("ACD"), [0, 150, 220], [5, 160, 230]),
        ]}
        result = enumerate_bus_pairs(self.stops, [line])
        by_pair = {(row["board_index"], row["alight_index"]): row for row in result}
        self.assertEqual(set(by_pair), {(0, 1), (0, 2), (0, 3), (1, 2), (1, 3), (2, 3)})
        expected = {(0, 1): 90, (0, 2): 145, (0, 3): 215, (1, 2): 190, (1, 3): 490, (2, 3): 60}
        self.assertEqual({pair: row["bus_distance_m"] for pair, row in by_pair.items()}, expected)
        self.assertEqual(by_pair[0, 2]["minimum_trace_run_id"], "partial")
        self.assertEqual(by_pair[1, 3]["minimum_trace_run_id"], "full")
        self.assertTrue(all(row["bus_distance_source"] == "observed_trace" for row in result))

    def test_partial_runs_never_invent_pair_between_stops_not_served_together(self):
        line = {"id": "L", "route_id": "R", "stops": list("ABCD"), "schedule": [
            self.bus_run("AC", list("AC"), [0, 100], [5, 105]),
            self.bus_run("BD", list("BD"), [0, 80], [5, 85]),
        ]}
        result = enumerate_bus_pairs(self.stops, [line])
        self.assertEqual({(row["board_index"], row["alight_index"]) for row in result}, {(0, 2), (1, 3)})

    def test_repeated_stop_occurrences_and_equal_trace_ties_remain_deterministic(self):
        run = self.bus_run("z-run", list("ABAC"), [0, 50, 100, 200], [5, 55, 105, 205])
        line = {"id": "L", "route_id": "R", "stops": list("ABAC"),
                "schedule": [run, {**run, "trip_id": "a-run"}]}
        result = enumerate_bus_pairs(self.stops, [line])
        indices = {(row["board_index"], row["alight_index"]) for row in result}
        self.assertEqual(indices, {(0, 1), (0, 3), (1, 2), (1, 3), (2, 3)})
        self.assertTrue(all(row["minimum_trace_run_id"] == "a-run" for row in result))
        self.assertEqual(result, enumerate_bus_pairs(self.stops, [{**line, "schedule": list(reversed(line["schedule"]))}]))

    def test_nonpositive_trace_and_explicit_same_zone_pairs_are_excluded(self):
        self.stops[0]["zone_id"] = 10
        self.stops[1]["zone_id"] = 10
        line = {"id": "L", "route_id": "R", "stops": list("ABCD"), "schedule": [
            self.bus_run("zero", list("ABCD"), [0, 100, 100, 100], [0, 100, 100, 100]),
        ]}
        result = enumerate_bus_pairs(self.stops, [line])
        self.assertEqual({(row["board_index"], row["alight_index"]) for row in result}, {(0, 2), (0, 3)})


if __name__ == "__main__":
    unittest.main()
