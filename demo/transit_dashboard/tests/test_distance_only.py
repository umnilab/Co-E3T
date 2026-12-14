"""Distance-based stop matching and delayed native transfers without a wait cap."""
import copy
import json
import unittest

from demo.transit_dashboard.tests.test_intermodal import fixture
from demo.transit_dashboard.tests.test_journey_service import LifecycleClient
from demo.transit_dashboard.tests.test_sparse_intermodal import observed
from demo.transit_dashboard.helpers.transit import TransitService
from demo.transit_dashboard.helpers.transit_intermodal import IntermodalPlanner
from demo.transit_dashboard.helpers.transit_journeys import validate_strategy


def scenario(departure=2700, arrival=3000):
    stops, lines, roads = fixture()
    lines[0].update(stops=["alt_a", "alt_b"], supply_mode="observed_replay",
                    schedule=[observed("late-bus", departure, arrival, 300, ["alt_a", "alt_b"])])
    return stops, lines, roads


class DistanceOnlyTests(unittest.TestCase):
    def test_defaults_are_distance_only_and_json_null_wait_cap(self):
        settings = validate_strategy({})
        self.assertEqual(settings["connection_selection"], "distance_only")
        self.assertIsNone(settings["max_bus_wait_seconds"])
        self.assertIsNone(json.loads(json.dumps(settings, allow_nan=False))["max_bus_wait_seconds"])
        with self.assertRaises(ValueError):
            validate_strategy({"connection_selection": "earliest"})

    def test_stop_pair_is_independent_of_request_time_and_departure_window(self):
        stops, lines, roads = scenario()
        planner = IntermodalPlanner(stops, lines, roads, horizon_seconds=4000)
        before = planner.plan("origin", "destination", 0)
        after = planner.plan("origin", "destination", 3500)
        for plan in (before, after):
            self.assertEqual(plan["mode"], "intermodal")
            self.assertEqual((plan["board_stop_id"], plan["alight_stop_id"]), ("alt_a", "alt_b"))
            self.assertEqual(plan["planned_microtransit_distance_m"], 200)
            self.assertFalse(plan["candidate_audit"]["schedule_filter_applied"])
            self.assertNotIn("trip_id", plan)
            self.assertNotIn("board_departure_seconds", plan)
        self.assertIsNone(planner.next_departure("line-one", "alt_a", "alt_b", 3500))
        # Explicit legacy reproduction retains the old capped initial decision.
        legacy = IntermodalPlanner(stops, lines, roads, max_bus_wait_seconds=1800,
                                    connection_selection="timetable_feasible")
        self.assertEqual(legacy.plan("origin", "destination", 0)["mode"], "direct")

    def test_equal_distance_tie_does_not_prefer_an_earlier_bus(self):
        stops, lines, roads = scenario()
        late = {**copy.deepcopy(lines[0]), "id": "a-late"}
        early = {**copy.deepcopy(lines[0]), "id": "z-early",
                 "schedule": [observed("early", 100, 200, 300, ["alt_a", "alt_b"])]}
        for candidates in ([early, late], [late, early]):
            planner = IntermodalPlanner(stops, candidates, roads)
            self.assertEqual(planner.plan("origin", "destination", 0)["line_id"], "a-late")
        legacy = IntermodalPlanner(stops, [late, early], roads, connection_selection="timetable_feasible")
        self.assertEqual(legacy.plan("origin", "destination", 0)["line_id"], "z-early")

    def test_distance_choice_uses_a_supported_trace_without_fabricating_a_run(self):
        stops, lines, roads = scenario()
        lines[0]["schedule"].append(observed("short-later", 5000, 5300, 250, ["alt_a", "alt_b"]))
        planner = IntermodalPlanner(stops, lines, roads, horizon_seconds=4000)
        plan = planner.plan("origin", "destination", 0)
        self.assertEqual(plan["planning_bus_distance_m"], 250)
        self.assertEqual(plan["planning_bus_distance_basis"], "minimum_supported_run_distance_for_stop_pair")
        actual = planner.next_departure(plan["line_id"], plan["board_stop_id"], plan["alight_stop_id"], 300,
                                        max_bus_distance_m=plan["max_bus_distance_m"])
        self.assertEqual(actual["trip_id"], "late-bus")
        self.assertEqual(actual["bus_distance_m"], 300)
        self.assertIsNone(planner.next_departure("line-one", "alt_a", "alt_b", 3100))


class UncappedBusJourneyTests(unittest.TestCase):
    def service(self):
        stops, lines, roads = scenario()
        # This fake client exercises the ordinary native bus-request API;
        # observed run binding is covered by the sparse observed-run tests.
        lines[0].pop("supply_mode")
        lines[0]["schedule"] = [{"trip_id": "late-bus", "departure_seconds": [2700, 3000]}]
        for identifier, road in roads.items():
            road.update(id=identifier, stop_eligible=True)
        service = TransitService(step_size=1, default_taxi_count=1)
        service.roads, service.road_index = list(roads.values()), roads
        service.set_scenario({"stops": stops, "lines": lines})
        service.set_demand({"mode": "events", "max_wait_seconds": 300, "events": [
            {"time_seconds": 0, "origin": "origin", "destination": "destination", "passengers": 2, "mode": "taxi"}]})
        service.set_service_strategy({"mode": "intermodal"})
        service.simulation_horizon_seconds = 4000
        service.client, service.mode = LifecycleClient(), "live"
        service.deploy(1)
        service.step(1, auto_dispatch=False)
        return service

    def observe(self, service, tick):
        service.client.current_tick = tick
        service.snapshot()
        service._inject_due()

    def test_long_wait_requires_bus_and_egress_pickup_dropoff_journals(self):
        service = self.service()
        service.client.complete_taxi(0, 5, 200)
        self.observe(service, 260)
        request = service.client.requests[1]
        self.assertEqual(request["mode"], "bus")
        self.assertEqual(request["kwargs"]["route_name"], "line-one")
        # Native queue age can jump by a whole minute: the uncapped value is
        # finite/int-safe and comfortably beyond horizon plus that rounding.
        self.assertGreater(request["kwargs"]["max_waiting_time"], 4000 + 60)
        self.assertLessEqual(request["kwargs"]["max_waiting_time"], 2**31 - 1)
        self.assertEqual(service.client.requests[0]["kwargs"]["max_waiting_time"], 300)
        self.observe(service, 2200)
        self.assertEqual(service._journeys.journeys[0]["stage"], "bus")
        self.assertEqual(service.results()["journeys"]["served_passengers"], 0)
        service.client.complete_bus(1, 2700, 3000)
        self.observe(service, 3060)
        self.assertEqual(service.client.requests[2]["mode"], "taxi")
        self.assertEqual(service.client.requests[2]["kwargs"]["max_waiting_time"], 300)
        service.client.complete_taxi(2, 3100, 3200)
        self.observe(service, 3200)
        report = service.results()["journeys"]
        self.assertEqual(report["served_passengers"], 2)
        self.assertEqual(report["completed_intermodal_requests"], 1)
        self.assertEqual(report["recovery_requests"], 0)
        self.assertEqual(report["average_waiting_time_seconds"], 5 + 2500 + 100)

    def test_no_remaining_run_recovers_only_after_actual_access(self):
        service = self.service()
        self.assertEqual(service._journeys.journeys[0]["stage"], "access")
        service.client.complete_taxi(0, 5, 3000)
        self.observe(service, 3060)
        self.assertEqual(service._journeys.journeys[0]["stage"], "recovery")
        self.assertEqual(service.client.requests[1]["mode"], "taxi")
        self.assertEqual(service.client.requests[1]["kwargs"]["max_waiting_time"], 300)


if __name__ == "__main__":
    unittest.main()
