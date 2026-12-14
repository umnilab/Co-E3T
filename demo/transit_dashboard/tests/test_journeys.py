"""Transfers require observed native lifecycle events and count people once."""
from types import SimpleNamespace
import unittest

from demo.transit_dashboard.helpers.transit_journeys import JourneyTracker, validate_strategy, parse_feeder_reuse_radius


class JourneyTests(unittest.TestCase):
    def setUp(self):
        self.created = []
        self.plan = {"mode": "intermodal", "line_id": "line-1", "board_stop_id": "board",
                     "alight_stop_id": "alight"}
        self.planner = SimpleNamespace(plan=lambda *args: dict(self.plan), next_departure=lambda *args: {"departure": 50})
        self.tracker = JourneyTracker({"mode": "intermodal", "transfer_buffer_seconds": 10},
                                      step_size=1, start_tick=0, planner=self.planner)
        self.event = {"origin": "home", "destination": "work", "passengers": 2, "mode": "taxi", "time_seconds": 0}

    def inject(self, leg, passengers):
        self.created.append({**leg, "passengers": passengers})
        return len(self.created)

    @staticmethod
    def taxi(request, pickup, complete):
        return {"request_id": request, "pickup_tick": pickup, "completion_tick": complete}

    @staticmethod
    def bus(request, pickup, complete, line="line-1"):
        return {"busId": 9, "transitMetrics": {"version": 1, "pickupSamples": [
            {"requestId": request, "pickupTick": pickup, "completionTick": complete, "routeName": line}]}}

    def test_native_dropoffs_gate_transfers_and_final_counts(self):
        tracker = self.tracker
        tracker.begin(self.event, 0, self.inject)
        tracker.observe([self.taxi(1, 5, None)], [], 10)
        tracker.release_due(15, self.inject)
        self.assertEqual(len(self.created), 1)
        tracker.observe([self.taxi(1, 5, 20)], [], 30)
        self.assertEqual(tracker.report(30)["served_passengers"], 0)
        # Observing completion or reading a report never creates native demand.
        self.assertEqual(len(self.created), 1)
        tracker.release_due(30, self.inject)
        self.assertEqual(self.created[-1]["line_id"], "line-1")
        self.assertEqual(self.created[-1]["ready_tick"], 20)
        tracker.observe([], [self.bus(2, 50, 100)], 120)
        self.assertEqual(tracker.report(120)["served_passengers"], 0)
        tracker.release_due(120, self.inject)
        self.assertEqual(self.created[-1]["origin"], "alight")
        tracker.observe([self.taxi(3, 130, 200)], [], 210)
        result = tracker.report(210, details=True)
        self.assertEqual(result["generated_requests"], 1)
        self.assertEqual(result["generated_passengers"], 2)
        self.assertEqual(result["served_passengers"], 2)
        self.assertEqual(result["completed_intermodal_requests"], 1)
        self.assertEqual(result["service_rate_percent"], 100)
        self.assertEqual(result["average_waiting_time_seconds"], 5 + 30 + 30)
        self.assertEqual(result["average_journey_time_seconds"], 200)
        self.assertEqual(len(result["journeys"][0]["legs"]), 3)
        # Repeated journal snapshots do not duplicate transitions or demand.
        tracker.observe([self.taxi(1, 5, 20), self.taxi(3, 130, 200)], [self.bus(2, 50, 100)], 220)
        tracker.release_due(220, self.inject)
        self.assertEqual(len(self.created), 3)

    def test_transfer_buffer_must_elapse(self):
        self.tracker.begin(self.event, 0, self.inject)
        self.tracker.observe([self.taxi(1, 5, 20)], [], 20)
        self.tracker.release_due(29, self.inject)
        self.assertEqual(len(self.created), 1)
        self.tracker.release_due(30, self.inject)
        self.assertEqual(len(self.created), 2)

    def test_missed_connection_recovers_from_actual_stop(self):
        self.tracker.begin(self.event, 0, self.inject)
        self.tracker.observe([self.taxi(1, 5, 20)], [], 30)
        self.planner.next_departure = lambda *args: None
        self.tracker.release_due(30, self.inject)
        self.assertEqual(self.created[-1]["kind"], "recovery")
        self.assertEqual(self.created[-1]["origin"], "board")
        self.assertEqual(self.created[-1]["destination"], "work")
        self.assertEqual(self.tracker.report(30)["recovery_requests"], 1)

    def test_departure_predictions_never_complete_travel(self):
        self.tracker.begin(self.event, 0, self.inject)
        self.tracker.release_due(100000, self.inject)
        self.assertEqual(self.tracker.report(100000)["served_passengers"], 0)
        self.assertEqual(self.tracker.report(100000)["incomplete_requests"], 1)

    def test_explicit_abandonment_does_not_advance_a_transfer(self):
        self.tracker.begin(self.event, 0, self.inject)
        self.assertEqual(self.tracker.unresolved_ids(set()), [1])
        self.tracker.observe_request_states([{"requestId": 1, "requestState": "abandoned", "abandonmentTick": 60}])
        self.tracker.release_due(90, self.inject)
        self.assertEqual(len(self.created), 1)
        self.assertEqual(self.tracker.report(90)["abandoned_requests"], 1)
        self.assertEqual(self.tracker.report(90)["served_passengers"], 0)

    def test_wrong_line_fails_visibly(self):
        self.tracker.begin(self.event, 0, self.inject)
        self.tracker.observe([self.taxi(1, 5, 20)], [], 30)
        self.tracker.release_due(30, self.inject)
        with self.assertRaisesRegex(RuntimeError, "different bus line"):
            self.tracker.observe([], [self.bus(2, 50, None, "wrong-line")], 60)

    def test_uncertain_mutation_is_not_retried(self):
        def fail(leg, passengers):
            raise RuntimeError("timeout after native mutation")
        with self.assertRaisesRegex(RuntimeError, "timeout"):
            self.tracker.begin(self.event, 0, fail)
        with self.assertRaisesRegex(RuntimeError, "fresh simulator"):
            self.tracker.release_due(100, self.inject)

    def test_direct_baseline_and_preview_never_fabricate_scores(self):
        tracker = JourneyTracker({"mode": "door_to_door"}, step_size=1, start_tick=0)
        tracker.begin(self.event, 0, self.inject)
        tracker.observe([self.taxi(1, 15, 40)], [], 50)
        self.assertEqual(tracker.report(50)["served_passengers"], 2)
        self.assertEqual(tracker.report(50)["average_waiting_time_seconds"], 15)
        preview = JourneyTracker({"mode": "intermodal"}, step_size=1, start_tick=0, planner=self.planner, live=False)
        preview.begin(self.event, 0, lambda *args: None)
        self.assertIsNone(preview.report(100000)["served_passengers"])
        self.assertFalse(preview.report(100000)["available"])

    def test_invalid_detour_and_unknown_controls_rejected(self):
        for settings in ({"detour_ratio_limit": .9}, {"detour_ratio_limit": float("nan")}, {"mode": "unknown"}, {"oops": 1}):
            with self.assertRaises(ValueError):
                validate_strategy(settings)

    def test_feeder_reuse_radius_defaults_bounds_and_explicit_legacy_unlimited(self):
        self.assertEqual(validate_strategy({})["feeder_reuse_radius_miles"], 5.0)
        for value, expected in ((0, 0.0), (100, 100.0), ("7.5", 7.5),
                                (None, None), ("none", None), ("unlimited", None)):
            with self.subTest(value=value):
                settings = validate_strategy({"feeder_reuse_radius_miles": value})
                self.assertEqual(settings["feeder_reuse_radius_miles"], expected)
                self.assertEqual(parse_feeder_reuse_radius(value), expected)
                tracker = JourneyTracker(settings, step_size=1, start_tick=0)
                self.assertEqual(tracker.report(0)["feeder_reuse_radius_miles"], expected)
        for value in (-.1, 100.01, True, False, "nan", "inf", "unknown", []):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, "feeder_reuse_radius_miles"):
                validate_strategy({"feeder_reuse_radius_miles": value})


if __name__ == "__main__":
    unittest.main()
