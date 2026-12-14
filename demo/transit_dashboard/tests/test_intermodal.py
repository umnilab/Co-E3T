"""Directed distances, timetable transfers and deterministic line selection."""
import copy
import math
import unittest

from demo.transit_dashboard.helpers.transit_intermodal import DirectedRoadDistances, IntermodalPlanner


def fixture():
    # Each road is 100 m; a directed return road permits real backward travel.
    roads = {str(i): {"shape": [[i * 100., 0.], [(i + 1) * 100., 0.]], "next": [str(i + 1)]}
             for i in range(6)}
    roads["5"]["next"] = ["return"]
    roads["return"] = {"shape": [[600., 0.], [0., 0.]], "next": ["0"]}
    stops = [{"id": identifier, "road_id": str(int(x // 100)), "x": x, "y": 0.}
             for identifier, x in (("origin", 10.), ("a", 110.), ("b", 310.), ("destination", 510.),
                                   ("near_origin", 60.), ("far_destination", 260.),
                                   ("alt_a", 150.), ("alt_b", 450.))]
    lines = [{"id": "line-one", "route_id": "route-source", "name": "Reference line", "stops": ["a", "b"],
              "schedule": [{"trip_id": "early", "departure_seconds": [100., 200.]},
                           {"trip_id": "late", "departure_seconds": [400., 500.]}]}]
    return stops, lines, roads


class DirectedDistanceTests(unittest.TestCase):
    def test_partial_roads_and_reverse_search_agree(self):
        stops, _, roads = fixture()
        distances = DirectedRoadDistances(stops, roads)
        self.assertAlmostEqual(distances.distance("origin", "destination"), 500.)
        self.assertAlmostEqual(distances.distance("origin", "destination", reverse=True), 500.)
        self.assertAlmostEqual(distances.distance("a", "alt_a"), 40.)
        self.assertAlmostEqual(distances.distance("alt_a", "a"), 1160.)
        self.assertAlmostEqual(distances.distance("alt_a", "a", reverse=True), 1160.)

    def test_backward_same_road_requires_a_real_cycle(self):
        stops, _, roads = fixture()
        roads["5"]["next"] = []
        distances = DirectedRoadDistances(stops, roads)
        self.assertTrue(math.isinf(distances.distance("alt_a", "a")))
        self.assertTrue(math.isinf(distances.distance("alt_a", "a", reverse=True)))
        self.assertEqual(distances.distance("a", "alt_a"), 40.)

    def test_cache_is_bounded_and_reuses_an_origin_tree(self):
        stops, _, roads = fixture()
        distances = DirectedRoadDistances(stops, roads, cache_size=2)
        distances.distance("origin", "destination")
        searches = distances.searches
        distances.distance("origin", "b")
        self.assertEqual(distances.searches, searches)
        self.assertEqual(distances.cache_hits, 1)
        distances.distance("a", "b")
        distances.distance("b", "destination")
        self.assertEqual(len(distances.cache), 2)

    def test_accelerated_and_heap_paths_match(self):
        stops, _, roads = fixture()
        accelerated = DirectedRoadDistances(stops, roads)
        heap = DirectedRoadDistances(stops, roads)
        heap._sparse = None
        for origin in (stop["id"] for stop in stops):
            for destination in (stop["id"] for stop in stops):
                for reverse in (False, True):
                    self.assertEqual(accelerated.distance(origin, destination, reverse=reverse),
                                     heap.distance(origin, destination, reverse=reverse))


class IntermodalPlannerTests(unittest.TestCase):
    def planner(self, **options):
        stops, lines, roads = fixture()
        options.setdefault("feeder_distance_ratio_limit", 1)
        options.setdefault("connection_selection", "timetable_feasible")
        return IntermodalPlanner(stops, lines, roads, access_speed_mps=10., transfer_buffer_seconds=10., **options)

    def test_three_legs_use_one_real_run_and_distance_ratio(self):
        planner = self.planner()
        plan = planner.plan("origin", "destination", 0.)
        self.assertEqual(plan["mode"], "intermodal")
        self.assertEqual(plan["line_id"], "line-one")
        self.assertEqual(plan["route_id"], "route-source")
        self.assertEqual((plan["board_stop_id"], plan["alight_stop_id"]), ("a", "b"))
        self.assertEqual(plan["trip_id"], "early")
        self.assertEqual(plan["planned_access_arrival_seconds"], 10.)
        self.assertEqual(plan["planned_destination_arrival_seconds"], 220.)
        self.assertEqual(plan["detour_ratio"], 1.)
        self.assertEqual(plan["candidate_audit"]["schedule_eligible_pairs"], 1)

    def test_missed_departure_is_rechecked_from_actual_access_arrival(self):
        planner = self.planner(max_bus_wait_seconds=500.)
        missed = planner.next_departure("line-one", "a", "b", 105.)
        self.assertEqual(missed["trip_id"], "late")
        self.assertEqual(missed["bus_wait_seconds"], 295.)
        self.assertIsNone(planner.next_departure("line-one", "a", "b", 105., max_wait_seconds=100.))
        self.assertEqual(planner.next_departure("line-one", "a", "b", 95.)["trip_id"], "early")
        self.assertIsNone(planner.next_departure("line-one", "b", "a", 0.))

    def test_schedules_preserve_times_beyond_24_hours(self):
        stops, lines, roads = fixture()
        lines[0]["schedule"] = [{"trip_id": "next-day", "departure_seconds": [90000., 90100.]}]
        planner = IntermodalPlanner(stops, lines, roads, transfer_buffer_seconds=0., feeder_distance_ratio_limit=1,
                                    connection_selection="timetable_feasible")
        plan = planner.plan("origin", "destination", 89900.)
        self.assertEqual(plan["board_departure_seconds"], 90000.)
        self.assertEqual(plan["trip_id"], "next-day")

    def test_closest_line_considers_both_origin_and_destination(self):
        stops, lines, roads = fixture()
        lines += [{"id": "origin-close-only", "stops": ["near_origin", "far_destination"],
                   "schedule": [{"trip_id": "unbalanced", "departure_seconds": [100., 200.]}]},
                  {"id": "balanced", "stops": ["alt_a", "alt_b"],
                   "schedule": [{"trip_id": "balanced-run", "departure_seconds": [100., 200.]}]}]
        planner = IntermodalPlanner(stops, lines, roads)
        plan = planner.plan("origin", "destination", 0.)
        self.assertEqual(plan["line_id"], "balanced")
        self.assertEqual(plan["access_distance_m"] + plan["egress_distance_m"], 200.)
        self.assertEqual(plan["candidate_audit"]["evaluated_pairs"] + plan["candidate_audit"]["pruned_by_closeness"],
                         plan["candidate_audit"]["ordered_pairs"])

    def test_detour_limit_rejects_a_nearby_wrong_direction_line(self):
        stops, lines, roads = fixture()
        lines[0]["stops"] = ["b", "a"]
        planner = IntermodalPlanner(stops, lines, roads, detour_ratio_limit=1.5)
        plan = planner.plan("origin", "destination", 0.)
        self.assertEqual(plan["mode"], "direct")
        self.assertEqual(plan["fallback_reason"], "no_ordered_stop_pair_within_detour_limit")
        permissive = IntermodalPlanner(stops, lines, roads, detour_ratio_limit=4., transfer_buffer_seconds=0., feeder_distance_ratio_limit=1)
        plan = permissive.plan("origin", "destination", 0.)
        self.assertEqual(plan["mode"], "direct")
        self.assertEqual(plan["fallback_reason"], "no_ordered_stop_pair_reducing_microtransit_mileage")

    def test_timetable_and_horizon_fallbacks_are_explicit(self):
        plan = self.planner(max_bus_wait_seconds=10.).plan("origin", "destination", 0.)
        self.assertEqual(plan["fallback_reason"], "no_feasible_timetable_pair")
        plan = self.planner(horizon_seconds=150.).plan("origin", "destination", 0.)
        self.assertEqual(plan["mode"], "direct")
        stops, lines, roads = fixture()
        lines[0].pop("schedule")
        planner = IntermodalPlanner(stops, lines, roads)
        self.assertEqual(planner.plan("origin", "destination", 0.)["fallback_reason"], "no_scheduled_bus_lines")

    def test_same_zone_transfer_and_zero_feeders_are_not_created(self):
        stops, lines, roads = fixture()
        for stop in stops:
            if stop["id"] in {"a", "b"}:
                stop["zone_id"] = 8
        planner = IntermodalPlanner(stops, lines, roads)
        self.assertEqual(planner.plan("origin", "destination", 0.)["mode"], "direct")
        planner = self.planner()
        self.assertEqual(planner.plan("a", "destination", 0.)["mode"], "direct")

    def test_planning_does_not_mutate_stops_or_lines(self):
        stops, lines, roads = fixture()
        before = copy.deepcopy((stops, lines, roads))
        planner = IntermodalPlanner(stops, lines, roads)
        planner.plan("origin", "destination", 0.)
        self.assertEqual((stops, lines, roads), before)

    def test_invalid_thresholds_and_missing_stops_fail(self):
        for options in ({"detour_ratio_limit": .9}, {"detour_ratio_limit": float("nan")},
                        {"max_bus_wait_seconds": -1}, {"cache_size": 0}):
            with self.assertRaises(ValueError):
                self.planner(**options)
        with self.assertRaises(ValueError):
            self.planner().plan("unknown", "destination", 0.)


if __name__ == "__main__":
    unittest.main()
