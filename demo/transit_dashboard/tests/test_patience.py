"""A passenger has one wait budget across all native journey stages."""
import math
from types import SimpleNamespace
import unittest

from demo.transit_dashboard.tests.test_intermodal import fixture
from demo.transit_dashboard.tests.test_journey_service import LifecycleClient
from demo.transit_dashboard.helpers.transit import TransitService
from demo.transit_dashboard.helpers.transit_journeys import JourneyTracker
from demo.transit_dashboard.helpers.transit_patience import (
    cumulative_wait_ticks, patience_cdf, patience_quantile, sample_patience,
    validate_patience, waiting_deadline_tick,
)


class PatienceDistributionTests(unittest.TestCase):
    def test_distributions_and_inverse_cdf(self):
        self.assertEqual(patience_quantile({"family": "fixed", "seconds": 120}, .9), 120)
        self.assertEqual(patience_cdf({"family": "fixed", "seconds": 120}, 119), 0)
        self.assertEqual(patience_cdf({"family": "fixed", "seconds": 120}, 120), 1)
        policies = [{"family": "weibull", "scale_seconds": 600, "shape": 1.7},
                    {"family": "lognormal", "median_seconds": 600, "sigma": .8}]
        for policy in policies:
            for probability in (.001, .1, .5, .9, .999):
                with self.subTest(policy=policy, probability=probability):
                    self.assertAlmostEqual(patience_cdf(policy, patience_quantile(policy, probability)), probability)

    def test_paired_hash_draws_do_not_depend_on_call_order_or_created_legs(self):
        policy = {"family": "weibull", "scale_seconds": 600, "shape": 1.7, "seed": 73}
        expected = sample_patience(policy, "original-12")
        for index in range(25):
            sample_patience(policy, "intermodal-leg-" + str(index))
        self.assertEqual(expected, sample_patience(policy, "original-12"))
        self.assertNotEqual(expected["budget_seconds"], sample_patience(policy, "original-13")["budget_seconds"])
        self.assertNotEqual(expected["uniform_draw"], sample_patience({**policy, "seed": 74}, "original-12")["uniform_draw"])
        # Distribution fitting reuses common uniforms when its scale changes.
        changed = sample_patience({**policy, "scale_seconds": 1200}, "original-12")
        self.assertEqual(expected["uniform_draw"], changed["uniform_draw"])
        self.assertEqual(expected["budget_seconds"] * 2, changed["budget_seconds"])

    def test_invalid_settings_are_rejected_without_silent_fallback(self):
        policies = [[], {"family": "unknown"}, {"family": "fixed"},
                    {"family": "fixed", "seconds": 0}, {"family": "fixed", "seconds": True},
                    {"family": "fixed", "seconds": float("nan")},
                    {"family": "fixed", "seconds": 10, "sigma": 1},
                    {"family": "weibull", "scale_seconds": 600, "shape": .01},
                    {"family": "lognormal", "median_seconds": 600, "sigma": 5},
                    {"family": "disabled", "seed": -1}, {"family": "disabled", "seed": True}]
        for policy in policies:
            with self.subTest(policy=policy), self.assertRaises(ValueError):
                validate_patience(policy)
        for probability in (0, 1, float("nan"), True):
            with self.subTest(probability=probability), self.assertRaises(ValueError):
                patience_quantile({"family": "fixed", "seconds": 10}, probability)

    def test_disabled_policy_has_no_budget_or_exhaustion(self):
        self.assertIsNone(sample_patience(None, 10)["budget_seconds"])
        self.assertEqual(patience_cdf(None, 1000000), 0)


class JourneyPatienceTests(unittest.TestCase):
    def setUp(self):
        self.created = []
        self.cancellations = []
        self.event = {"origin": "home", "destination": "work", "passengers": 2}
        self.plan = {"mode": "intermodal", "line_id": "line-1", "board_stop_id": "board",
                     "alight_stop_id": "alight"}
        self.planner = SimpleNamespace(plan=lambda *args: dict(self.plan),
                                       next_departure=lambda *args: {"departure": 50})

    def tracker(self, seconds=60, *, mode="intermodal", buffer=10, step=1, start=0, policy=None):
        return JourneyTracker({"mode": mode, "transfer_buffer_seconds": buffer},
                              step_size=step, start_tick=start, planner=self.planner,
                              patience=policy or {"family": "fixed", "seconds": seconds})

    def inject(self, leg, passengers):
        self.created.append({**leg, "passengers": passengers})
        return len(self.created)

    def cancel(self, leg, journey):
        self.cancellations.append((leg["request_id"], journey["journey_id"]))
        return {"confirmed": True, "native_response": {"status": "OK", "requestId": leg["request_id"]}}

    @staticmethod
    def taxi(request, pickup, complete=None):
        return {"request_id": request, "pickup_tick": pickup, "completion_tick": complete}

    @staticmethod
    def bus(request, pickup, complete=None):
        return {"busId": 9, "transitMetrics": {"version": 1, "pickupSamples": [
            {"requestId": request, "pickupTick": pickup, "completionTick": complete, "routeName": "line-1"}]}}

    def test_direct_assigned_but_unpicked_can_expire_and_counts_original_people(self):
        tracker = self.tracker(mode="door_to_door")
        journey = tracker.begin(self.event, 0, self.inject)
        # Being absent from the pending queue does not imply pickup. An
        # assigned taxi approaching pickup must still be explicitly cancelled.
        self.assertEqual(tracker.unresolved_ids(set()), [1])
        self.assertEqual(tracker.expire_due(59, self.cancel), [])
        self.assertEqual(tracker.next_patience_seconds(), 60)
        expired = tracker.expire_due(60, self.cancel)
        self.assertEqual(self.cancellations, [(1, 1)])
        self.assertEqual(expired[0]["request_id"], 1)
        self.assertEqual(journey["stage"], "abandoned")
        self.assertEqual(journey["patience"]["total_wait_seconds_at_abandonment"], 60)
        self.assertEqual(journey["patience"]["native_cancellation"]["native_response"]["requestId"], 1)
        result = tracker.report(120, details=True)
        self.assertEqual(result["generated_passengers"], 2)
        self.assertEqual(result["patience_abandoned_passengers"], 2)
        self.assertEqual(result["served_passengers"], 0)
        self.assertEqual(result["service_rate_percent"], 0)
        self.assertEqual(tracker.expire_due(120, self.cancel), [])
        self.assertEqual(len(self.cancellations), 1)
        self.assertEqual(cumulative_wait_ticks(journey, 120), 60)

    def test_onboard_time_pauses_patience_and_pickup_at_deadline_wins(self):
        tracker = self.tracker(mode="door_to_door", seconds=20)
        journey = tracker.begin(self.event, 0, self.inject)
        tracker.observe([self.taxi(1, 20)], [], 20)
        self.assertTrue(math.isinf(tracker.next_patience_seconds()))
        self.assertEqual(tracker.expire_due(10000, self.cancel), [])
        self.assertEqual(cumulative_wait_ticks(journey, 10000), 20)
        tracker.observe([self.taxi(1, 20, 10001)], [], 10001)
        self.assertEqual(tracker.report(10001)["served_passengers"], 2)
        self.assertEqual(self.cancellations, [])

    def test_bus_wait_uses_remaining_original_budget_including_transfer_buffer(self):
        tracker = self.tracker(seconds=60)
        journey = tracker.begin(self.event, 0, self.inject)
        tracker.observe([self.taxi(1, 20, 100)], [], 100)
        self.assertEqual(tracker.next_patience_seconds(), 140)
        tracker.release_due(110, self.inject)
        self.assertEqual(self.created[-1]["patience_remaining_seconds_at_injection"], 30)
        self.assertEqual(self.created[-1]["ready_tick"], 100)
        self.assertEqual(tracker.next_patience_seconds(), 140)
        self.assertEqual(cumulative_wait_ticks(journey, 139), 59)
        tracker.expire_due(140, self.cancel)
        self.assertEqual(self.cancellations, [(2, 1)])
        self.assertEqual(len(self.created), 2)
        self.assertEqual(journey["patience"]["total_wait_seconds_at_abandonment"], 60)

    def test_three_leg_completion_counts_each_wait_once_and_excludes_both_rides(self):
        tracker = self.tracker(seconds=100)
        journey = tracker.begin(self.event, 0, self.inject)
        tracker.observe([self.taxi(1, 10, 100)], [], 100)
        tracker.release_due(110, self.inject)
        tracker.observe([], [self.bus(2, 130, 1000)], 1000)
        self.assertEqual(tracker.next_patience_seconds(), 1060)
        tracker.release_due(1010, self.inject)
        self.assertEqual(self.created[-1]["patience_remaining_seconds_at_injection"], 50)
        tracker.observe([self.taxi(3, 1020, 1200)], [], 1200)
        result = tracker.report(1200)
        self.assertEqual(result["served_passengers"], 2)
        self.assertEqual(result["generated_requests"], 1)
        self.assertEqual(result["completed_intermodal_requests"], 1)
        self.assertEqual(result["average_waiting_time_seconds"], 60)
        self.assertEqual(cumulative_wait_ticks(journey, 9999), 60)
        self.assertTrue(math.isinf(tracker.next_patience_seconds()))

    def test_transfer_gap_can_expire_without_creating_or_cancelling_native_request(self):
        tracker = self.tracker(seconds=25, buffer=10)
        journey = tracker.begin(self.event, 0, self.inject)
        tracker.observe([self.taxi(1, 20, 100)], [], 100)
        expired = tracker.expire_due(105, self.cancel)
        self.assertEqual(expired[0]["leg_kind"], "transfer")
        self.assertEqual(journey["abandoned_tick"], 105)
        self.assertEqual(self.cancellations, [])
        tracker.release_due(110, self.inject)
        self.assertEqual(len(self.created), 1)
        self.assertEqual(cumulative_wait_ticks(journey, 1000), 25)

    def test_release_due_defends_against_late_expired_transfer_injection(self):
        tracker = self.tracker(seconds=25, buffer=10)
        journey = tracker.begin(self.event, 0, self.inject)
        tracker.observe([self.taxi(1, 20, 100)], [], 200)
        tracker.release_due(200, self.inject)
        self.assertEqual(journey["abandoned_tick"], 105)
        self.assertEqual(journey["patience"]["observed_tick"], 200)
        self.assertEqual(len(self.created), 1)

    def test_recovery_uses_same_remaining_patience_budget(self):
        tracker = self.tracker(seconds=60)
        self.planner.next_departure = lambda *args: None
        journey = tracker.begin(self.event, 0, self.inject)
        tracker.observe([self.taxi(1, 20, 100)], [], 100)
        tracker.release_due(110, self.inject)
        self.assertEqual(self.created[-1]["kind"], "recovery")
        self.assertEqual(self.created[-1]["patience_remaining_seconds_at_injection"], 30)
        tracker.expire_due(140, self.cancel)
        self.assertEqual(journey["stage"], "abandoned")
        self.assertEqual(self.cancellations, [(2, 1)])

    def test_uncertain_cancellation_never_claims_abandonment_or_retries(self):
        tracker = self.tracker(mode="door_to_door")
        journey = tracker.begin(self.event, 0, self.inject)
        calls = []
        def uncertain(leg, request):
            calls.append(leg["request_id"])
            return {"confirmed": False, "native_response": {"status": "unknown"}}
        with self.assertRaisesRegex(RuntimeError, "did not confirm"):
            tracker.expire_due(60, uncertain)
        self.assertEqual(journey["stage"], "direct")
        self.assertEqual(tracker.report(60)["patience_abandoned_passengers"], 0)
        with self.assertRaisesRegex(RuntimeError, "fresh simulator"):
            tracker.expire_due(70, uncertain)
        self.assertEqual(calls, [1])

    def test_late_native_cancellation_retains_actual_time_and_lateness(self):
        tracker = self.tracker(mode="door_to_door")
        journey = tracker.begin(self.event, 0, self.inject)
        tracker.expire_due(65, self.cancel)
        self.assertEqual(journey["abandoned_tick"], 65)
        self.assertEqual(journey["patience"]["deadline_tick"], 60)
        self.assertEqual(journey["patience"]["cancellation_lateness_seconds"], 5)
        self.assertEqual(journey["patience"]["total_wait_seconds_at_abandonment"], 65)

    def test_impossible_pickup_after_confirmed_cancellation_fails(self):
        tracker = self.tracker(mode="door_to_door")
        tracker.begin(self.event, 0, self.inject)
        tracker.expire_due(60, self.cancel)
        with self.assertRaisesRegex(RuntimeError, "subsequently boarded"):
            tracker.observe([self.taxi(1, 61)], [], 61)

    def test_continuous_budget_rounds_up_to_native_tick_relative_to_start(self):
        tracker = self.tracker(mode="door_to_door", seconds=2.1, step=.5, start=100)
        journey = tracker.begin(self.event, 104, self.inject)
        self.assertEqual(waiting_deadline_tick(journey, .5), 109)
        self.assertEqual(tracker.next_patience_seconds(), 4.5)
        self.assertEqual(tracker.expire_due(108, self.cancel), [])
        tracker.expire_due(109, self.cancel)
        self.assertEqual(journey["patience"]["total_wait_seconds_at_abandonment"], 2.5)

    def test_baseline_and_connection_share_original_party_draws(self):
        policy = {"family": "lognormal", "median_seconds": 600, "sigma": .7, "seed": 8}
        baseline = self.tracker(mode="door_to_door", policy=policy)
        connections = self.tracker(mode="intermodal", policy=policy)
        direct = baseline.begin({**self.event, "patience_key": "record-47"}, 0, self.inject)
        feeder = connections.begin({**self.event, "patience_key": "record-47"}, 0, self.inject)
        self.assertEqual(direct["patience"], feeder["patience"])
        self.assertEqual(direct["legs"][0]["kind"], "direct")
        self.assertEqual(feeder["legs"][0]["kind"], "access")

    def test_disabled_model_preserves_legacy_native_wait_handling(self):
        tracker = JourneyTracker({"mode": "door_to_door"}, step_size=1, start_tick=0)
        journey = tracker.begin(self.event, 0, self.inject)
        self.assertNotIn("patience", journey)
        self.assertNotIn("patience_model_active", journey["legs"][0])
        self.assertTrue(math.isinf(tracker.next_patience_seconds()))
        self.assertEqual(tracker.expire_due(100000, self.cancel), [])
        tracker.observe_request_states([{"requestId": 1, "requestState": "abandoned", "abandonmentTick": 600}])
        self.assertEqual(tracker.report(100000)["abandoned_passengers"], 2)
        self.assertEqual(tracker.report(100000)["patience_abandoned_passengers"], 0)


class CancellableLifecycleClient(LifecycleClient):
    """Matches current native pending/matched cancellation response fields."""
    def __init__(self):
        super().__init__()
        self.cancelled, self.steps = [], []
        self.auto_pickup_tick = None
        self.cancellation_fault = None

    def dispatch_taxi(self, taxi, request, **kwargs):
        self.requests[request]["state"] = "matched"
        return super().dispatch_taxi(taxi, request, **kwargs)

    def cancel_requests(self, request, *, zoneID, rematch):
        self.cancelled.append((self.current_tick, request, zoneID, rematch))
        entry = self.requests[request]
        if entry["state"] in {"onboard", "completed"}:
            raise RuntimeError("request is on an occupied taxi trip and cannot be cancelled")
        if zoneID != entry["origin"] or rematch is not False:
            raise RuntimeError("Invalid cancellation origin or rematch")
        if self.cancellation_fault == "error":
            return {"status": "partial", "data": [{"requestId": request, "status": "error"}]}
        previous = entry["state"]
        entry["state"] = "cancelled"
        self.pending = [row for row in self.pending if row["requestId"] != request]
        row = {"requestId": request if self.cancellation_fault != "wrong_id" else request + 100,
               "zoneId": zoneID, "mode": entry["mode"], "requestState": previous, "status": "ok"}
        if previous == "matched":
            row.update(removedPickupTrip=True, currentTripRemoved=True,
                       availableAfterCancellation=True, vehicleId=min(self.taxis))
        else:
            row["action"] = "left"
        return self.result("cancelRequests", [row])

    def tick(self, count):
        previous = self.current_tick
        super().tick(count)
        self.steps.append((previous, self.current_tick))
        if self.auto_pickup_tick is not None and previous < self.auto_pickup_tick <= self.current_tick:
            self.complete_taxi(0, self.auto_pickup_tick, None)


class PatienceServiceIntegrationTests(unittest.TestCase):
    def service(self, *, seconds=17, mode="door_to_door", cadence=60):
        service = TransitService(step_size=1, default_taxi_count=1, refresh_interval_seconds=cadence)
        stops, lines, roads = fixture()
        for identifier, road in roads.items():
            road.update(id=identifier, stop_eligible=True)
        service.roads, service.road_index = list(roads.values()), roads
        service.set_scenario({"stops": stops, "lines": lines})
        service.set_demand({"mode": "events", "max_wait_seconds": 300, "events": [
            {"time_seconds": 0, "origin": "origin", "destination": "destination", "passengers": 2, "mode": "taxi"}]})
        service.set_service_strategy({"mode": mode, "transfer_buffer_seconds": 10,
            "max_bus_wait_seconds": 180, "access_speed_mps": 10, "feeder_distance_ratio_limit": 1})
        service.patience_policy = {"family": "fixed", "seconds": seconds, "seed": 21}
        service.simulation_horizon_seconds = 600
        service.client, service.mode = CancellableLifecycleClient(), "live"
        service.deploy(1)
        return service

    def test_service_stops_at_patience_deadline_to_cancel_assigned_taxi(self):
        service = self.service()
        service.step(40)
        self.assertEqual(service.client.steps[0], (0, 17))
        self.assertEqual(len(service.client.dispatches), 1)
        self.assertEqual(len(service.client.cancelled), 1)
        self.assertEqual(service.client.cancelled[0][0:2], (17, 0))
        self.assertIs(service.client.cancelled[0][3], False)
        self.assertEqual(service.client.requests[0]["kwargs"]["max_waiting_time"], 2_147_483_647)
        journey = service.results()["journeys"]["journeys"][0]
        receipt = journey["patience"]["native_cancellation"]["native_response"]["data"][0]
        self.assertEqual(receipt["requestState"], "matched")
        self.assertTrue(receipt["currentTripRemoved"])
        self.assertEqual(journey["patience"]["cancellation_lateness_seconds"], 0)
        self.assertEqual(service.results()["journeys"]["patience_abandoned_passengers"], 2)
        self.assertEqual(service.state()["metrics"]["pending_passengers"], 0)

    def test_snapshot_observes_native_pickup_before_cancelling_same_tick(self):
        service = self.service()
        service.client.auto_pickup_tick = 17
        service.step(40)
        self.assertEqual(service.client.steps[0], (0, 17))
        self.assertEqual(service.client.cancelled, [])
        journey = service.results()["journeys"]["journeys"][0]
        self.assertEqual(journey["legs"][0]["pickup_tick"], 17)
        self.assertEqual(journey["stage"], "direct")
        self.assertEqual(service.results()["journeys"]["abandoned_passengers"], 0)

    def test_bus_queue_cancel_uses_remaining_original_budget_not_legacy_bus_cap(self):
        service = self.service(mode="intermodal", seconds=37)
        service.step(1, auto_dispatch=False)
        service.client.complete_taxi(0, 5, 20)
        service.client.current_tick = 20
        service.snapshot(return_state=False)
        service.step(40, auto_dispatch=False)
        self.assertEqual(len(service.client.requests), 2)
        bus = service.client.requests[1]
        self.assertEqual(bus["mode"], "bus")
        self.assertEqual(bus["kwargs"]["max_waiting_time"], 2_147_483_647)
        self.assertEqual(service.client.cancelled, [(52, 1, bus["origin"], False)])
        journey = service.results()["journeys"]["journeys"][0]
        self.assertEqual(journey["patience"]["total_wait_seconds_at_abandonment"], 37)
        self.assertEqual(journey["legs"][1]["ready_tick"], 20)
        self.assertEqual(journey["stage"], "abandoned")

    def test_failed_or_substituted_native_receipt_stops_without_fake_abandonment(self):
        for fault in ("error", "wrong_id"):
            with self.subTest(fault=fault):
                service = self.service()
                service.client.cancellation_fault = fault
                with self.assertRaises(RuntimeError):
                    service.step(40)
                self.assertEqual(service._journeys.report(service.tick)["patience_abandoned_passengers"], 0)
                with self.assertRaisesRegex(RuntimeError, "fresh simulator"):
                    service.step(40)
                self.assertEqual(len(service.client.cancelled), 1)


if __name__ == "__main__":
    unittest.main()
