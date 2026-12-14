"""Observed runs use supported stops, arrival clocks and their own trace paths."""
import copy
import unittest

from demo.transit_dashboard.tests.test_intermodal import fixture
from demo.transit_dashboard.helpers.transit_intermodal import IntermodalPlanner
from demo.transit_dashboard.helpers.transit_journeys import JourneyTracker


def observed(trip, departure=100, arrival=180, distance=200, stops=None, dwell=0):
    return {"trip_id": trip, "source_kind": "gps", "stop_ids": stops or ["a", "b"],
            "arrival_seconds": [departure - 10, arrival], "departure_seconds": [departure, arrival + dwell],
            "arrival_distance_m": [0, distance + 10], "departure_distance_m": [10, distance + 10]}


def planner(runs, **options):
    stops, lines, roads = fixture()
    lines[0].update(stops=["a", "alt_a", "b", "alt_b"], schedule=runs, supply_mode="observed_replay")
    options.setdefault("feeder_distance_ratio_limit", 1)
    options.setdefault("connection_selection", "timetable_feasible")
    return IntermodalPlanner(stops, lines, roads, access_speed_mps=10,
                             transfer_buffer_seconds=10, **options)


class SparseSchedulePlannerTests(unittest.TestCase):
    def mileage_plan(self, access, egress, bus_distance, scale=1):
        stops, lines, roads = fixture()
        for stop in stops:
            if stop["id"] in {"a", "b"}:
                stop["x"] = 10 + access if stop["id"] == "a" else 510 - egress
                stop["road_id"] = str(int(stop["x"] // 100))
            stop["x"] *= scale
        for road in roads.values():
            road["shape"] = [[x * scale, y * scale] for x, y in road["shape"]]
        lines[0].update(schedule=[observed("distance-check", 100 * scale, 200 * scale,
                                           bus_distance * scale)], supply_mode="observed_replay")
        return IntermodalPlanner(stops, lines, roads, max_bus_wait_seconds=200 * scale,
                                 feeder_distance_ratio_limit=1).plan("origin", "destination", 0)

    def test_detour_eligible_connection_must_also_reduce_microtransit_distance(self):
        plan = self.mileage_plan(300, 250, 100)
        # (300 + 100 + 250) / 500 = 1.3, but feeders exceed direct taxi travel.
        self.assertEqual(plan["mode"], "direct")
        self.assertEqual(plan["fallback_reason"], "no_ordered_stop_pair_reducing_microtransit_mileage")
        self.assertEqual(plan["candidate_audit"]["distance_eligible_pairs"], 1)
        self.assertEqual(plan["candidate_audit"]["rejected_no_microtransit_saving_pairs"], 1)
        self.assertEqual(plan["candidate_audit"]["schedule_eligible_pairs"], 0)
        self.assertEqual(plan["planned_microtransit_distance_m"], 500)
        self.assertEqual(plan["planned_microtransit_saved_m"], 0)

    def test_microtransit_saving_is_strict_with_absolute_and_relative_tolerance(self):
        for scale, deficit in ((1, 0), (1, 0.0000005), (1000, 0.0000004)):
            with self.subTest(scale=scale, deficit=deficit):
                plan = self.mileage_plan(300, 200 - deficit, 100, scale)
                self.assertEqual(plan["mode"], "direct")
                self.assertEqual(plan["fallback_reason"], "no_ordered_stop_pair_reducing_microtransit_mileage")
        plan = self.mileage_plan(300, 199.99999, 100)
        self.assertEqual(plan["mode"], "intermodal")
        self.assertGreater(plan["planned_microtransit_saved_m"], plan["microtransit_savings_tolerance_m"])

    def test_bus_distance_is_excluded_from_saving_but_still_in_full_detour(self):
        plan = self.mileage_plan(100, 200, 449)
        self.assertEqual(plan["mode"], "intermodal")
        self.assertAlmostEqual(plan["detour_ratio"], 1.498)
        self.assertEqual(plan["planned_microtransit_distance_m"], 300)
        self.assertEqual(plan["planned_microtransit_saved_m"], 200)
        self.assertEqual(plan["planned_microtransit_saved_fraction"], 0.4)
        too_long = self.mileage_plan(100, 200, 451)
        self.assertEqual(too_long["mode"], "direct")
        self.assertEqual(too_long["fallback_reason"], "no_ordered_stop_pair_within_detour_limit")

    def test_missing_stops_are_not_invented_and_alighting_uses_arrival(self):
        p = planner([observed("sparse", dwell=120)], horizon_seconds=200)
        plan = p.plan("origin", "destination", 0)
        self.assertEqual(plan["mode"], "intermodal")
        self.assertEqual((plan["board_stop_id"], plan["alight_stop_id"]), ("a", "b"))
        self.assertEqual(plan["alight_arrival_seconds"], 180)
        self.assertEqual(plan["alight_departure_seconds"], 300)
        self.assertEqual(plan["planned_destination_arrival_seconds"], 200)
        self.assertEqual(plan["bus_distance_m"], 200)
        self.assertEqual(plan["max_bus_distance_m"], 450)
        self.assertEqual(plan["observed_run_id"], "sparse")
        self.assertIsNone(p.next_departure("line-one", "alt_a", "alt_b", 0))
        self.assertIsNone(p.next_departure("line-one", "a", "alt_b", 0))

    def test_earlier_run_without_alighting_stop_is_skipped(self):
        p = planner([observed("partial", 60, 90, 40, ["a", "alt_a"]), observed("supported")])
        self.assertEqual(p.next_departure("line-one", "a", "b", 0)["trip_id"], "supported")

    def test_each_run_uses_its_trace_distance_inside_same_route(self):
        p = planner([observed("too-long", distance=600), observed("eligible", 300, 380, 250)])
        plan = p.plan("origin", "destination", 0)
        self.assertEqual(plan["trip_id"], "eligible")
        self.assertEqual(plan["bus_distance_m"], 250)
        self.assertEqual(plan["total_distance_m"], 550)
        self.assertEqual(plan["detour_ratio"], 1.1)
        self.assertEqual(plan["bus_distance_basis"], "observed_gps_trace_between_stop_events")
        self.assertEqual(p.next_departure("line-one", "a", "b", 0)["trip_id"], "too-long")
        self.assertEqual(p.next_departure("line-one", "a", "b", 0, max_bus_distance_m=450)["trip_id"], "eligible")
        self.assertIsNone(p.next_departure("line-one", "a", "b", 0, max_bus_distance_m=240))

    def test_arrival_at_horizon_is_allowed_even_when_dwell_ends_later(self):
        p = planner([observed("boundary", arrival=200, dwell=20)], horizon_seconds=200)
        self.assertIsNotNone(p.next_departure("line-one", "a", "b", 0))
        too_late = planner([observed("late", arrival=201)], horizon_seconds=200)
        self.assertIsNone(too_late.next_departure("line-one", "a", "b", 0))

    def test_observed_recheck_excludes_departure_already_processed_at_current_tick(self):
        p = planner([observed("current", 100, 180), observed("future-fraction", 100.1, 180.1)])
        selected = p.next_departure("line-one", "a", "b", 100)
        self.assertEqual(selected["trip_id"], "future-fraction")
        self.assertIsNone(p.next_departure("line-one", "a", "b", 100.2))
        # The legacy timetable contract remains inclusive at its planned time.
        stops, lines, roads = fixture()
        legacy = IntermodalPlanner(stops, lines, roads)
        self.assertEqual(legacy.next_departure("line-one", "a", "b", 100)["trip_id"], "early")

    def test_observed_bus_path_does_not_require_shortest_network_stop_paths(self):
        stops, lines, roads = fixture()
        roads["2"]["next"] = []
        lines[0].update(schedule=[observed("gps")], supply_mode="observed_replay")
        # The bus trace remains usable without a connecting native traffic path.
        p = IntermodalPlanner(stops, lines, roads)
        self.assertEqual(p.lines["line-one"]["static_distances"], {})
        self.assertEqual(p.next_departure("line-one", "a", "b", 0)["bus_distance_m"], 200)

    def test_sparse_legacy_timetable_retains_static_route_estimate(self):
        stops, lines, roads = fixture()
        lines[0].update(stops=["a", "alt_a", "b"], schedule=[
            {"trip_id": "legacy-sparse", "stop_ids": ["a", "b"], "departure_seconds": [100, 200]}])
        p = IntermodalPlanner(stops, lines, roads)
        departure = p.next_departure("line-one", "a", "b", 0)
        self.assertEqual(departure["bus_distance_m"], 200)
        self.assertEqual(departure["alight_arrival_seconds"], 200)
        self.assertIsNone(departure["observed_run_id"])

    def test_invalid_sparse_times_and_trace_distances_fail_loudly(self):
        changes = [
            {"stop_ids": ["b", "a"]}, {"stop_ids": ["a", "unknown"]},
            {"departure_seconds": [100]}, {"arrival_seconds": [90, 99]},
            {"arrival_seconds": [101, 180]}, {"arrival_seconds": [False, 180]},
            {"arrival_distance_m": [0, float("nan")]},
            {"departure_distance_m": [10, 199]},
        ]
        for change in changes:
            with self.subTest(change=change), self.assertRaises(ValueError):
                planner([{**observed("invalid"), **change}])
        for missing in ("arrival_seconds", "arrival_distance_m", "departure_distance_m"):
            run = observed("missing")
            del run[missing]
            with self.subTest(missing=missing), self.assertRaises(ValueError):
                planner([run])

    def test_observed_schedule_inputs_remain_unchanged(self):
        runs = [observed("observed")]
        before = copy.deepcopy(runs)
        planner(runs).plan("origin", "destination", 0)
        self.assertEqual(runs, before)


class SparseJourneyRecheckTests(unittest.TestCase):
    def tracker(self, runs):
        self.created = []
        self.tracker_instance = JourneyTracker({"mode": "intermodal", "transfer_buffer_seconds": 10,
                                               "access_speed_mps": 10, "feeder_distance_ratio_limit": 1},
                                              step_size=1, start_tick=0, planner=planner(runs))
        return self.tracker_instance

    def inject(self, leg, passengers):
        self.created.append(copy.deepcopy(leg))
        return len(self.created)

    def after_access(self, tracker):
        tracker.begin({"origin": "origin", "destination": "destination", "passengers": 1}, 0, self.inject)
        tracker.observe([{"request_id": 1, "pickup_tick": 5, "completion_tick": 140}], [], 140)
        tracker.release_due(150, self.inject)

    def test_recheck_preserves_original_distance_budget_and_recovers(self):
        tracker = self.tracker([observed("early"), observed("later-too-long", 300, 380, 600)])
        self.after_access(tracker)
        self.assertEqual(self.created[-1]["kind"], "recovery")
        self.assertEqual(self.created[-1]["origin"], "a")
        self.assertEqual(tracker.report(150)["recovery_requests"], 1)

    def test_rechecked_run_is_bound_and_wrong_native_run_is_rejected(self):
        tracker = self.tracker([observed("early"), observed("wrong-distance", 200, 250, 600),
                                observed("later-eligible", 300, 380, 250)])
        self.after_access(tracker)
        self.assertEqual(self.created[-1]["kind"], "bus")
        self.assertEqual(self.created[-1]["observed_run_id"], "later-eligible")
        journey = tracker.journeys[0]
        self.assertEqual(journey["plan"]["max_bus_distance_m"], 450)
        self.assertEqual(journey["plan"]["bus_distance_m"], 250)
        self.assertEqual(journey["plan"]["detour_ratio"], 1.1)
        self.assertEqual(journey["plan"]["planned_microtransit_distance_m"], 300)
        self.assertEqual(journey["plan"]["planned_microtransit_saved_m"], 200)
        self.assertEqual(journey["plan"]["planned_microtransit_saved_fraction"], 0.4)
        self.assertEqual(tracker.report(150)["recent_journeys"][0]["planned_microtransit_saved_m"], 200)
        self.assertEqual(journey["boarding_connection"]["trip_id"], "later-eligible")
        bus = {"busId": 7, "transitMetrics": {"version": 1, "pickupSamples": [
            {"requestId": 2, "pickupTick": 300, "completionTick": 380,
             "routeName": "line-one", "observedRunId": "wrong-distance"}]}}
        with self.assertRaisesRegex(RuntimeError, "different observed bus run"):
            tracker.observe([], [bus], 380)
        bus["transitMetrics"]["pickupSamples"][0]["observedRunId"] = "later-eligible"
        tracker.observe([], [bus], 380)
        self.assertEqual(journey["release_tick"], 390)
        tracker.release_due(390, self.inject)
        self.assertEqual(self.created[-1]["kind"], "egress")


if __name__ == "__main__":
    unittest.main()
