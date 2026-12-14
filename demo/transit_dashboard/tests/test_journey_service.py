"""Service/native API integration for chained passenger journeys.

The fake emits explicit native journals at prescribed ticks. Timetable elapsed
time alone never supplies a pickup or completion to the service.
"""
import copy
import unittest

from demo.transit_dashboard.tests.test_intermodal import fixture
from demo.transit_dashboard.tests.test_transit import FakeClient
from demo.transit_dashboard.helpers.transit import TransitService


class LifecycleClient(FakeClient):
    def __init__(self):
        super().__init__()
        self.requests = {}
        self.bus_samples = []
        self.request_queries = []

    def query_capabilities(self):
        return {**super().query_capabilities(), "transitIntermodalVersion": 1}

    def query_vehicle(self, ids, **kwargs):
        return self.result("vehicle", [{"vehicleId": identifier, "x": 10., "y": 0.} for identifier in ids])

    def query_bus(self, ids=None):
        if ids is None:
            return {"busIds": [50]}
        return self.result("bus", [{"busId": 50, "routeName": "line-one",
                                    "transitMetrics": {"version": 1, "pickupSamples": copy.deepcopy(self.bus_samples)}}])

    def query_request(self, ids):
        self.request_queries.append(list(ids))
        return self.result("request-state", [{"requestId": identifier, "status": "ok",
            "requestState": self.requests[identifier]["state"],
            "abandonmentTick": self.requests[identifier].get("abandonmentTick")} for identifier in ids])

    def request(self, mode, origin, destination, passengers, kwargs):
        identifier = len(self.requests)
        row = {"requestId": identifier, "originZoneId": origin, "destinationZoneId": destination,
               "passengerCount": passengers, "busRoute": 1 if mode == "bus" else -1,
               "currentWaitingTime": 0, "status": "ok"}
        self.requests[identifier] = {"generationTick": self.current_tick, "passengers": passengers,
                                    "mode": mode, "state": "pending", "kwargs": kwargs,
                                    "origin": origin, "destination": destination}
        self.pending.append(row)
        self.commands.append(("request", mode, self.current_tick, kwargs))
        return self.result("request", [{"requestId": identifier, "status": "ok"}])

    def complete_taxi(self, identifier, pickup, completion):
        request = self.requests[identifier]
        request["state"] = "completed" if completion is not None else "onboard"
        self.pending = [row for row in self.pending if row["requestId"] != identifier]
        taxi = self.taxis[min(self.taxis)]
        samples = taxi["transitMetrics"]["pickupSamples"]
        sample = next((row for row in samples if row["requestId"] == identifier), None)
        if sample is None:
            sample = {"requestId": identifier, "passengers": request["passengers"],
                      "generationTick": request["generationTick"], "pickupTick": pickup,
                      "waitingSeconds": pickup - request["generationTick"]}
            samples.append(sample)
        sample["completionTick"] = completion
        taxi["pickupRequests"] = len(samples)
        taxi["pickupPassengers"] = sum(row["passengers"] for row in samples)
        completed = [row for row in samples if row["completionTick"] is not None]
        taxi["dropoffRequests"] = len(completed)
        taxi["dropoffPassengers"] = sum(row["passengers"] for row in completed)

    def complete_bus(self, identifier, pickup, completion, line="line-one"):
        self.requests[identifier]["state"] = "completed" if completion is not None else "onboard"
        self.pending = [row for row in self.pending if row["requestId"] != identifier]
        self.bus_samples.append({"requestId": identifier, "pickupTick": pickup,
                                 "completionTick": completion, "routeName": line})


class JourneyServiceTests(unittest.TestCase):
    def service(self, mode="intermodal", live=True, alpha=1):
        service = TransitService(step_size=1, default_taxi_count=1, refresh_interval_seconds=10)
        stops, lines, roads = fixture()
        for identifier, road in roads.items():
            road["id"] = identifier
            road["stop_eligible"] = True
        service.roads, service.road_index = list(roads.values()), roads
        service.set_scenario({"stops": stops, "lines": lines})
        service.set_demand({"mode": "events", "max_wait_seconds": 300, "events": [
            {"time_seconds": 0, "origin": "origin", "destination": "destination", "passengers": 2, "mode": "taxi"}]})
        service.set_service_strategy({"mode": mode, "transfer_buffer_seconds": 10,
                                      "max_bus_wait_seconds": 180, "access_speed_mps": 10,
                                      "feeder_distance_ratio_limit": alpha})
        service.simulation_horizon_seconds = 600
        if live:
            service.client, service.mode = LifecycleClient(), "live"
        service.deploy(1)
        return service

    def observe_at(self, service, tick):
        service.client.current_tick = tick
        return service.snapshot()

    def test_live_native_journals_produce_exactly_three_legs_and_one_served_party(self):
        service = self.service()
        service.step(1, auto_dispatch=False)
        self.assertEqual(service._journeys.journeys[0]["stage"], "access")
        service.client.complete_taxi(0, 5, 20)
        self.observe_at(service, 20)
        self.assertEqual(service._journey_report["served_passengers"], 0)
        # Merely passing a scheduled stop time does not fabricate service.
        self.assertEqual(len(service.client.requests), 1)
        self.observe_at(service, 29)
        service._inject_due()
        self.assertEqual(len(service.client.requests), 1)
        self.observe_at(service, 30)
        service._inject_due()
        self.assertEqual(len(service.client.requests), 2)
        bus = service.client.requests[1]
        self.assertEqual(bus["mode"], "bus")
        self.assertEqual(bus["kwargs"]["route_name"], "line-one")
        self.assertEqual(bus["kwargs"]["max_waiting_time"], 180)
        self.assertEqual(bus["passengers"], 2)
        service.client.complete_bus(1, 100, 200)
        self.observe_at(service, 200)
        self.assertEqual(service._journey_report["served_passengers"], 0)
        self.observe_at(service, 210)
        service._inject_due()
        self.assertEqual(len(service.client.requests), 3)

        egress = service.client.requests[2]
        stops = {stop["id"]: stop for stop in service.stops}
        self.assertEqual(egress["origin"], stops["b"]["zone_id"])
        self.assertEqual(egress["destination"], stops["destination"]["zone_id"])
        self.assertEqual(egress["kwargs"]["max_waiting_time"], 300)
        service.client.complete_taxi(2, 220, 250)
        state = self.observe_at(service, 250)
        result = service.results()
        self.assertEqual(result["journeys"]["generated_requests"], 1)
        self.assertEqual(result["journeys"]["generated_passengers"], 2)
        self.assertEqual(result["journeys"]["served_passengers"], 2)
        self.assertEqual(result["microtransit"]["served_passengers"], 4)
        self.assertEqual(result["journeys"]["average_waiting_time_seconds"], 105)
        self.assertEqual(result["journeys"]["average_journey_time_seconds"], 250)
        self.assertEqual(state["metrics"]["served_passengers"], 2)
        self.assertEqual(state["metrics"]["average_waiting_time_seconds"], 105)
        self.observe_at(service, 260)
        service._inject_due()
        self.assertEqual(len(service.client.requests), 3)

    def test_feeder_alpha_passes_from_service_strategy_into_native_journey_planning(self):
        service = self.service(alpha=0.5)
        service.step(1, auto_dispatch=False)
        journey = service._journeys.journeys[0]
        self.assertEqual(service._journeys.planner.feeder_distance_ratio_limit, 0.5)
        self.assertEqual(journey["stage"], "direct")
        self.assertEqual(journey["plan"]["max_feeder_distance_m"], 250)
        self.assertEqual(service.results()["journeys"]["feeder_distance_ratio_limit"], 0.5)

    def test_missing_pickup_does_not_become_a_completion_or_transfer(self):
        service = self.service()
        service.step(1, auto_dispatch=False)
        service.client.pending = []
        service.client.requests[0]["state"] = "assigned"
        self.observe_at(service, 300)
        service._inject_due()
        self.assertEqual(service._journey_report["served_passengers"], 0)
        self.assertEqual(service._journeys.journeys[0]["stage"], "access")
        self.assertEqual(len(service.client.requests), 1)
        self.assertEqual(service.client.request_queries[-1], [0])

    def test_native_abandonment_is_reported_for_baseline_and_intermodal(self):
        for mode in ("door_to_door", "intermodal"):
            service = self.service(mode)
            service.step(1, auto_dispatch=False)
            service.client.pending = []
            service.client.requests[0].update(state="abandoned", abandonmentTick=60)
            self.observe_at(service, 60)
            result = service.results()["journeys"]
            self.assertEqual(result["abandoned_requests"], 1)
            self.assertEqual(result["served_passengers"], 0)
            self.assertEqual(result["journeys"][0]["abandoned_tick"], 60)

    def test_bus_journal_route_mismatch_fails_visibly(self):
        service = self.service()
        service.step(1, auto_dispatch=False)
        service.client.complete_taxi(0, 5, 20)
        self.observe_at(service, 30)
        service._inject_due()
        service.client.complete_bus(1, 100, None, line="different-line")
        with self.assertRaisesRegex(RuntimeError, "different bus line"):
            self.observe_at(service, 100)

    def test_missing_or_failed_terminal_state_query_is_not_silently_ignored(self):
        for response in ({"status": "ok", "data": []}, {"status": "error", "data": []}):
            service = self.service()
            service.step(1, auto_dispatch=False)
            service.client.pending = []
            service.client.query_request = lambda ids: copy.deepcopy(response)
            with self.assertRaises(RuntimeError):
                self.observe_at(service, 100)

    def test_missed_last_bus_creates_recovery_from_actual_transfer_stop(self):
        service = self.service()
        service.step(1, auto_dispatch=False)
        service.client.complete_taxi(0, 5, 500)
        self.observe_at(service, 510)
        service._inject_due()
        self.assertEqual(service._journeys.journeys[0]["stage"], "recovery")
        stops = {stop["id"]: stop for stop in service.stops}
        request = service.client.requests[1]
        self.assertEqual(request["mode"], "taxi")
        self.assertEqual(request["origin"], stops["a"]["zone_id"])
        self.assertEqual(request["destination"], stops["destination"]["zone_id"])
        service.client.complete_taxi(1, 520, 550)
        self.observe_at(service, 550)
        report = service.results()["journeys"]
        self.assertEqual(report["served_passengers"], 2)
        self.assertEqual(report["recovery_requests"], 1)
        self.assertEqual(report["completed_intermodal_requests"], 0)

    def test_preview_can_plan_but_cannot_fake_journey_scores(self):
        service = self.service(live=False)
        service.step(600, auto_dispatch=False)
        result = service.results()["journeys"]
        self.assertEqual(result["planned_intermodal_requests"], 1)
        self.assertIsNone(result["served_passengers"])
        self.assertEqual(result["completed_intermodal_requests"], 0)

    def test_missing_native_capability_rejects_before_any_mutation(self):
        service = TransitService(step_size=1)
        service.client, service.mode = LifecycleClient(), "live"
        service.set_demand({"mode": "events", "events": [], "max_wait_seconds": 300})
        service.set_service_strategy({"mode": "intermodal"})
        service.client.query_capabilities = lambda: FakeClient().query_capabilities()
        with self.assertRaisesRegex(ValueError, "bus journey extension"):
            service.deploy(1)
        self.assertEqual(service.client.commands, [])


if __name__ == "__main__":
    unittest.main()
