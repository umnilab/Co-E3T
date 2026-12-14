"""Alpha bounds only first/last-mile distance; bus detour remains independent."""
import copy
import unittest

from demo.transit_dashboard.tests.test_intermodal import fixture
from demo.transit_dashboard.tests.test_sparse_intermodal import observed
from demo.transit_dashboard.helpers.transit_intermodal import IntermodalPlanner
from demo.transit_dashboard.helpers.transit_journeys import JourneyTracker, validate_strategy


def make_planner(access=100, egress=200, bus_distance=200, *, scale=1, runs=None, **settings):
    stops, lines, roads = fixture()
    for stop in stops:
        if stop["id"] in {"a", "b"}:
            stop["x"] = 10 + access if stop["id"] == "a" else 510 - egress
            stop["road_id"] = str(int(stop["x"] // 100))
        stop["x"] *= scale
    for road in roads.values():
        road["shape"] = [[x * scale, y * scale] for x, y in road["shape"]]
    lines[0].update(schedule=runs or [observed("alpha-test", 100 * scale, 200 * scale, bus_distance * scale)],
                    supply_mode="observed_replay")
    return IntermodalPlanner(stops, lines, roads, max_bus_wait_seconds=200 * scale,
                             access_speed_mps=10, transfer_buffer_seconds=10, **settings)


class FeederRatioTests(unittest.TestCase):
    def test_default_half_direct_budget_filters_a_previously_eligible_connection(self):
        self.assertEqual(validate_strategy({})["feeder_distance_ratio_limit"], 0.5)
        planner = make_planner()
        self.assertEqual(planner.feeder_distance_ratio_limit, 0.5)
        plan = planner.plan("origin", "destination", 0)
        self.assertEqual(plan["mode"], "direct")
        self.assertEqual(plan["feeder_distance_ratio_limit"], 0.5)
        self.assertEqual(plan["max_feeder_distance_m"], 250)
        self.assertEqual(plan["fallback_reason"], "no_ordered_stop_pair_within_feeder_distance_ratio_limit")
        self.assertEqual(plan["candidate_audit"]["microtransit_saving_pairs"], 1)
        self.assertEqual(plan["candidate_audit"]["rejected_feeder_distance_ratio_pairs"], 1)
        accepted = make_planner(feeder_distance_ratio_limit=0.7).plan("origin", "destination", 0)
        self.assertEqual(accepted["mode"], "intermodal")
        self.assertEqual(accepted["planned_feeder_distance_ratio"], 0.6)
        self.assertEqual(accepted["planned_microtransit_saved_m"], 200)
        self.assertEqual(accepted["planned_microtransit_saved_fraction"], 0.4)

    def test_strict_boundary_and_floating_point_tolerance(self):
        for scale, below in ((1, 0), (1, 0.0000005), (1000, 0.0000004)):
            with self.subTest(scale=scale, below=below):
                plan = make_planner(100, 150 - below, 200, scale=scale).plan("origin", "destination", 0)
                self.assertEqual(plan["mode"], "direct")
                self.assertEqual(plan["fallback_reason"], "no_ordered_stop_pair_within_feeder_distance_ratio_limit")
        plan = make_planner(100, 149.99999, 200).plan("origin", "destination", 0)
        self.assertEqual(plan["mode"], "intermodal")
        self.assertGreater(plan["max_feeder_distance_m"] - plan["planned_microtransit_distance_m"],
                           plan["microtransit_savings_tolerance_m"])

    def test_zero_disables_connections(self):
        plan = make_planner(1, 1, 400, feeder_distance_ratio_limit=0).plan("origin", "destination", 0)
        self.assertEqual(plan["mode"], "direct")
        self.assertEqual(plan["max_feeder_distance_m"], 0)
        self.assertEqual(plan["fallback_reason"], "feeder_distance_ratio_limit_zero")
        self.assertEqual(plan["candidate_audit"]["schedule_eligible_pairs"], 0)

    def test_alpha_one_is_equivalent_to_the_previous_saving_and_detour_rules(self):
        for access, egress, bus_distance in ((100, 200, 200), (300, 200, 100), (300, 250, 100),
                                            (100, 200, 451), (100, 200, 450), (300, 199.99999, 100)):
            with self.subTest(access=access, egress=egress, bus=bus_distance):
                plan = make_planner(access, egress, bus_distance, feeder_distance_ratio_limit=1).plan("origin", "destination", 0)
                previous_accepts = (500 - (access + egress) > 1e-6
                                    and (access + bus_distance + egress) / 500 <= 1.5)
                self.assertEqual(plan["mode"] == "intermodal", previous_accepts)
                self.assertEqual(plan["feeder_distance_ratio_limit"], 1)

    def test_bus_mileage_is_excluded_from_alpha_but_not_the_full_detour_cap(self):
        accepted = make_planner(100, 100, 550).plan("origin", "destination", 0)
        self.assertEqual(accepted["mode"], "intermodal")
        self.assertEqual(accepted["planned_microtransit_distance_m"], 200)
        self.assertEqual(accepted["planned_microtransit_saved_m"], 300)
        self.assertEqual(accepted["planned_feeder_distance_ratio"], 0.4)
        self.assertEqual(accepted["detour_ratio"], 1.5)
        rejected = make_planner(100, 100, 551).plan("origin", "destination", 0)
        self.assertEqual(rejected["mode"], "direct")
        self.assertEqual(rejected["fallback_reason"], "no_ordered_stop_pair_within_detour_limit")

    def test_alpha_validation_matches_strategy_and_planner(self):
        for alpha in (0, 0.25, 0.5, 1):
            self.assertEqual(validate_strategy({"feeder_distance_ratio_limit": alpha})["feeder_distance_ratio_limit"], alpha)
            self.assertEqual(make_planner(feeder_distance_ratio_limit=alpha).feeder_distance_ratio_limit, alpha)
        for alpha in (-0.01, 1.01, float("nan"), float("inf"), True, False, None, "invalid"):
            with self.subTest(alpha=alpha):
                with self.assertRaises(ValueError):
                    validate_strategy({"feeder_distance_ratio_limit": alpha})
                with self.assertRaises(ValueError):
                    make_planner(feeder_distance_ratio_limit=alpha)

    def test_actual_access_recheck_preserves_alpha_budget_and_saving(self):
        planner = make_planner(100, 100, runs=[observed("early"), observed("later", 300, 380, 550)])
        tracker = JourneyTracker({"mode": "intermodal", "transfer_buffer_seconds": 10,
                                  "access_speed_mps": 10}, step_size=1, start_tick=0, planner=planner)
        injected = []
        def inject(leg, passengers):
            injected.append(copy.deepcopy(leg))
            return len(injected)
        journey = tracker.begin({"origin": "origin", "destination": "destination", "passengers": 1}, 0, inject)
        before = {key: journey["plan"][key] for key in ("feeder_distance_ratio_limit", "max_feeder_distance_m",
                  "planned_feeder_distance_ratio", "planned_microtransit_distance_m", "planned_microtransit_saved_m")}
        tracker.observe([{"request_id": 1, "pickup_tick": 5, "completion_tick": 140}], [], 140)
        tracker.release_due(150, inject)
        self.assertEqual(injected[-1]["observed_run_id"], "later")
        self.assertEqual(journey["plan"]["detour_ratio"], 1.5)
        self.assertEqual({key: journey["plan"][key] for key in before}, before)
        report = tracker.report(150)
        self.assertEqual(report["feeder_distance_ratio_limit"], 0.5)
        self.assertEqual(report["recent_journeys"][0]["max_feeder_distance_m"], 250)
        self.assertIn("pickup deadhead", report["definitions"]["microtransit_mileage_saving"])


if __name__ == "__main__":
    unittest.main()
