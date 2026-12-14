"""Reactive supply changes native fleet ownership, not passenger completion rules."""
import copy
import unittest
from unittest.mock import patch

from demo.transit_dashboard.tests.test_intermodal import fixture
from demo.transit_dashboard.tests.test_journey_service import LifecycleClient
from demo.transit_dashboard.helpers.transit import TransitService
from demo.transit_dashboard.helpers.transit_metrics import METERS_PER_MILE


class ReactiveClient(LifecycleClient):
    def __init__(self):
        super().__init__()
        self.busy = set()
        self.assigned = {}
        self.births = []

    def query_capabilities(self):
        return {**super().query_capabilities(), "transitReactiveFleetVersion": 1,
                "transitZoneEndpointVersion": 1, "transitTaxiSpawnEligibilityVersion": 1,
                "transitRouteErrorVersion": 1}

    def add_taxi(self, zone, count, passenger_capacity=None, retire_after_service=False):
        result = super().add_taxi(zone, count, passenger_capacity=passenger_capacity)
        result["data"][0]["retireAfterService"] = retire_after_service
        result["data"][0]["departureRoadId"] = getattr(self, "zone_roads", {}).get(zone)
        for taxi_id in result["data"][0]["vehicleIds"]:
            self.taxis[taxi_id]["transitMetrics"].update(createdTick=self.current_tick,
                                                       snapshotTick=self.current_tick)
            self.births.append((taxi_id, zone, self.current_tick, retire_after_service))
        return result

    def query_available_taxis(self):
        return {"status": "ok", "data": [row for row in super().query_available_taxis()["data"]
                                           if row["taxiId"] not in self.busy]}

    def dispatch_taxi(self, taxi, request, **kwargs):
        self.assert_idle(taxi)
        self.busy.add(taxi)
        self.assigned[request] = taxi
        return super().dispatch_taxi(taxi, request, **kwargs)

    def assert_idle(self, taxi):
        if taxi in self.busy:
            raise RuntimeError("Taxi is already assigned")

    def complete_taxi(self, identifier, pickup, completion):
        # The inherited journal fixture picks its sole taxi. Narrow it for this
        # explicit native event, then restore all other vehicles untouched.
        fleet = self.taxis
        self.taxis = {self.assigned[identifier]: fleet[self.assigned[identifier]]}
        try:
            super().complete_taxi(identifier, pickup, completion)
        finally:
            self.taxis = fleet
        if completion is not None:
            self.busy.remove(self.assigned[identifier])


class ReactiveServiceTests(unittest.TestCase):
    def setUp(self):
        self.selector_patch = patch("demo.transit_dashboard.helpers.transit_reactive_fleet.ReactiveFeederStopSelector")
        self.selector = self.selector_patch.start().return_value
        self.addCleanup(self.selector_patch.stop)

    def service(self, count=1, mode="intermodal", radius=5):
        service = TransitService(step_size=1, default_taxi_count=count)
        stops, lines, roads = fixture()
        for identifier, road in roads.items():
            road.update(id=identifier, stop_eligible=True)
        service.roads, service.road_index = list(roads.values()), roads
        service.set_scenario({"stops": stops, "lines": lines})
        service.set_demand({"mode": "events", "max_wait_seconds": 300, "events": [
            {"time_seconds": 0, "origin": "origin", "destination": "destination",
             "passengers": 2, "mode": "taxi"}]})
        service.set_service_strategy({"mode": mode, "feeder_fleet_policy": "reactive_bus_stop",
            "feeder_reuse_radius_miles": radius,
            "feeder_distance_ratio_limit": 1, "transfer_buffer_seconds": 10,
            "max_bus_wait_seconds": None})
        service.client, service.mode = ReactiveClient(), "live"
        service.simulation_horizon_seconds = 600
        service.deploy(count)
        service.client.zone_roads = {stop["zone_id"]: stop["road_id"] for stop in service.stops}
        board = next(stop for stop in service.stops if stop["id"] == "a")
        self.selector.select.return_value = {"selection_certified": True, "stop_id": "a",
            "zone_id": board["zone_id"], "stop_road_id": board["road_id"], "distance_m": 100}
        return service

    def observe_at(self, service, tick):
        service.client.current_tick = tick
        return service.snapshot()

    def test_first_access_creates_dedicated_reusable_vehicle_and_preserves_initial_pool(self):
        service = self.service()
        initial = set(service.microtransit_metrics.taxi_ids)
        service._inject_due()
        service.dispatch(return_state=False)
        taxi = service.client.assigned[0]
        self.assertNotIn(taxi, initial)
        self.assertEqual(service.client.births[-1][1], self.selector.select.return_value["zone_id"])
        self.assertFalse(service.client.births[-1][3])
        self.assertEqual(service.microtransit_metrics.fleet_summary["created_vehicle_count"], 1)
        service.dispatch(return_state=False)
        self.assertEqual(len(service.client.dispatches), 1)
        self.assertEqual(service._journeys.report(0)["served_passengers"], 0)

    def test_egress_is_released_after_real_bus_dropoff_and_reuses_access_vehicle(self):
        service = self.service()
        service._inject_due()
        service.dispatch(return_state=False)
        taxi = service.client.assigned[0]
        service.client.complete_taxi(0, 5, 20)
        self.observe_at(service, 30)
        service._inject_due()
        self.assertEqual(len(service.client.births), 2)  # initial + one feeder
        service.client.complete_bus(1, 100, 200)
        self.observe_at(service, 209)
        service._inject_due()
        self.assertNotIn(2, service.client.requests)
        self.observe_at(service, 210)
        service._inject_due()
        service.dispatch(return_state=False)
        self.assertEqual(service.client.assigned[2], taxi)
        self.assertFalse(service._reactive_fleet_audit[-1]["created_new"])
        self.assertEqual(self.selector.select.call_count, 1)
        service.client.complete_taxi(2, 220, 250)
        state = self.observe_at(service, 250)
        self.assertEqual(state["metrics"]["served_passengers"], 2)
        self.assertEqual(state["metrics"]["created_vehicle_count"], 1)
        self.assertEqual(state["metrics"]["retired_vehicle_count"], 0)
        self.assertEqual(state["microtransit"]["served_passengers"], 4)

    def test_busy_feeder_causes_new_bus_stop_birth(self):
        service = self.service(count=0)
        service._inject_due()
        service._inject(copy.deepcopy(service.demand["events"][0]))
        service.dispatch(return_state=False)
        self.assertNotEqual(service.client.assigned[0], service.client.assigned[1])
        state = service.snapshot()
        self.assertEqual(state["microtransit"]["initial_pool_size"], 0)
        self.assertEqual(state["microtransit"]["created_vehicle_count"], 2)
        self.assertTrue(state["microtransit"]["available"])

    def test_door_to_door_uses_only_initial_pool(self):
        service = self.service(mode="door_to_door")
        service._inject_due()
        service.dispatch(return_state=False)
        self.assertEqual(len(service.client.births), 1)
        self.assertEqual(service.microtransit_metrics.fleet_summary["created_vehicle_count"], 0)
        self.selector.select.assert_not_called()

    def test_reuse_chooses_closest_idle_feeder_from_its_current_position(self):
        service = self.service(count=0)
        service._inject_due()
        service._inject(copy.deepcopy(service.demand["events"][0]))
        service.dispatch(return_state=False)
        first, second = service.client.assigned[0], service.client.assigned[1]
        service.client.complete_taxi(0, 5, 20)
        service.client.complete_taxi(1, 6, 21)
        self.observe_at(service, 100)
        pickup = next(stop for stop in service.stops if stop["id"] == "origin")
        service.client.query_vehicle = lambda ids, **kwargs: {"status": "ok", "data": [
            {"vehicleId": identifier, "x": pickup["x"] + (1 if identifier == second else 10000),
             "y": pickup["y"]} for identifier in ids]}
        service._inject(copy.deepcopy(service.demand["events"][0]))
        service.dispatch(return_state=False)
        self.assertEqual(service.client.assigned[2], second)
        self.assertNotEqual(service.client.assigned[2], first)
        self.assertEqual(len(service.client.births), 2)

    def radius_assignment(self, dx, dy=0, *, radius=5):
        service = self.service(count=0, radius=radius)
        service._inject_due()
        service.dispatch(return_state=False)
        taxi = service.client.assigned[0]
        service.client.complete_taxi(0, 5, 20)
        self.observe_at(service, 30)
        pickup = next(stop for stop in service.stops if stop["id"] == "origin")
        native_positions = service.client.query_vehicle
        def located(ids, **kwargs):
            self.assertIs(kwargs.get("transform_coords"), True)
            response = native_positions(ids, **kwargs)
            for row in response["data"]:
                if row["vehicleId"] == taxi:
                    row.update(x=pickup["x"] + dx, y=pickup["y"] + dy)
            return response
        service.client.query_vehicle = located
        service._inject(copy.deepcopy(service.demand["events"][0]))
        service.dispatch(return_state=False)
        return service, taxi, service._reactive_fleet_audit[-1]

    def test_reuse_radius_is_five_miles_inclusive_and_euclidean(self):
        limit = 5 * METERS_PER_MILE
        for dx, dy, reuse in ((limit - .5, 0, True), (0, limit, True),
                              (limit + .5, 0, False), (6000, 6000, False)):
            with self.subTest(dx=dx, dy=dy):
                service, original, audit = self.radius_assignment(dx, dy)
                self.assertEqual(service.client.assigned[1] == original, reuse)
                self.assertEqual(len(service.client.births), 1 if reuse else 2)
                self.assertEqual(audit["created_new"], not reuse)
                self.assertEqual(audit["reuse_search"]["radius_meters"], 8046.72)
                self.assertEqual(audit["reuse_search"]["within_radius_feeder_count"], int(reuse))
                self.assertAlmostEqual(audit["reuse_search"]["nearest_available_distance_m"],
                                       (dx * dx + dy * dy) ** .5)
                if not reuse:
                    self.assertEqual(audit["creation_reason"], "all_available_feeders_outside_reuse_radius")
                    self.assertEqual(service.client.births[-1][1], self.selector.select.return_value["zone_id"])
                    self.assertFalse(service.client.births[-1][3])

    def test_radius_can_change_and_legacy_unlimited_remains_explicit(self):
        for radius, distance, reuse in ((0, 0, True), (0, 1, False),
                                         (2, 3 * METERS_PER_MILE, False),
                                         (None, 20 * METERS_PER_MILE, True)):
            with self.subTest(radius=radius, distance=distance):
                service, original, audit = self.radius_assignment(distance, radius=radius)
                self.assertEqual(service.client.assigned[1] == original, reuse)
                self.assertEqual(audit["reuse_search"]["radius_miles"], radius)

    def test_uncertain_dispatch_is_not_retried_or_duplicated(self):
        service = self.service()
        def failure(*args, **kwargs):
            raise RuntimeError("lost dispatch response")
        service.client.dispatch_taxi = failure
        service._inject_due()
        with self.assertRaisesRegex(RuntimeError, "lost dispatch response"):
            service.dispatch(return_state=False)
        with self.assertRaisesRegex(RuntimeError, "Journey mutation failed"):
            service.dispatch(return_state=False)
        self.assertEqual(len(service.client.births), 2)
        self.assertEqual(service._reactive_fleet_audit[0]["status"], "failed")

    def test_uncertified_spawn_preserves_selection_evidence_without_creating_vehicle(self):
        from demo.transit_dashboard.helpers.transit_reactive_fleet import NativeFeederRouteQueryError
        service = self.service()
        selection = {"selection_certified": False, "exceptional_route_batches": [
            {"response": {"status": "partial", "data": [{"status": "error"}]}}]}
        self.selector.select.return_value = selection
        service._inject_due()
        with self.assertRaises(NativeFeederRouteQueryError) as raised:
            service.dispatch(return_state=False)
        self.assertEqual(raised.exception.diagnostic["selection"], selection)
        self.assertEqual(raised.exception.diagnostic["request_id"], 0)
        self.assertEqual(len(service.client.births), 1)
        self.assertEqual(service.client.dispatches, [])

    def test_manual_dispatch_control_does_not_create_or_dispatch_early(self):
        service = self.service()
        service.step(1, auto_dispatch=False)
        self.assertEqual(len(service.client.births), 1)
        self.assertEqual(service.client.dispatches, [])
        service.dispatch(return_state=False)
        self.assertEqual(len(service.client.births), 2)
        self.assertEqual(len(service.client.dispatches), 1)

    def test_missing_or_substituted_birth_cannot_dispatch_unmeasured_vehicle(self):
        for substitute in (False, True):
            with self.subTest(substitute=substitute):
                service = self.service()
                query = service.client.query_taxi
                def bad_birth(ids):
                    response = query(ids)
                    if substitute:
                        response["data"][0]["taxiId"] += 999
                    else:
                        response["data"] = []
                    return response
                service.client.query_taxi = bad_birth
                service._inject_due()
                with self.assertRaisesRegex(RuntimeError, "birth query"):
                    service.dispatch(return_state=False)
                self.assertEqual(service.client.dispatches, [])
                with self.assertRaisesRegex(RuntimeError, "Journey mutation failed"):
                    service.dispatch(return_state=False)

    def test_party_over_six_seats_waits_without_creating_unusable_feeder(self):
        service = self.service()
        event = {**service.demand["events"][0], "passengers": 7}
        service._inject(event)
        service.dispatch(return_state=False)
        self.assertEqual(len(service.client.births), 1)
        self.assertEqual(service.client.dispatches, [])
        self.assertIn(0, service._reactive_legs_waiting)
        service.client.pending = []
        service.client.requests[0].update(state="abandoned", abandonmentTick=300)
        self.observe_at(service, 300)
        self.assertEqual(service._journey_report["abandoned_passengers"], 7)
        self.assertNotIn(0, service._reactive_legs_waiting)


if __name__ == "__main__":
    unittest.main()
