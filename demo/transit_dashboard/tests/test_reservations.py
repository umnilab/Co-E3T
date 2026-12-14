"""Physical appointment prepositioning; no early requests or clock shortcuts."""
import copy
import math
import unittest
from unittest.mock import Mock

from demo.transit_dashboard.tests.test_calibration_state import profiled_service
from demo.transit_dashboard.tests.test_transit import FakeClient
from demo.transit_dashboard.helpers.transit import TransitService
from demo.transit_dashboard.helpers.transit_metrics import METERS_PER_MILE
from demo.transit_dashboard.helpers.transit_reservations import ReservationLookahead


def event(time=100, origin="stop-2", **extra):
    return {"time_seconds": time, "origin": origin, "destination": "stop-3",
            "mode": "taxi", "passengers": 2, **extra}


class MovingNative(FakeClient):
    """Native-like availability and lifecycle; relocation is not teleportation."""
    def __init__(self):
        super().__init__()
        self.positions, self.trip, self.zone_positions = {50: (100.0, 0.0)}, {}, {}
        self.relocations, self.vehicle_queries, self.steps = [], [], []
        self.request_sequence = 0
        self.travel_ticks = 10

    def add_taxi(self, *args, **kwargs):
        response = super().add_taxi(*args, **kwargs)
        for index, identifier in enumerate(self.taxis):
            self.positions.setdefault(identifier, (float(index * 10), 0.0))
        return response

    def query_available_taxis(self):
        return {"data": [{"taxiId": identifier, "zoneId": row["zoneId"],
                           "hasEnoughBattery": row.get("hasEnoughBattery", True),
                           "passengerCount": row.get("passengerCount", 0)}
                          for identifier, row in self.taxis.items() if identifier not in self.trip]}

    def query_vehicle(self, ids, **kwargs):
        self.vehicle_queries.append((list(ids), kwargs, self.current_tick))
        return {"data": [{"vehicleId": identifier, "x": self.positions[identifier][0],
                          "y": self.positions[identifier][1]} for identifier in ids if identifier in self.positions]}

    def query_ride_hailing_snapshot(self, **kwargs):
        return {"taxis": [{"taxiId": identifier, "x": -86.8, "y": 33.5}
                          for identifier in self.taxis], "availableTaxiSummary": {}}

    def reposition_taxi(self, taxi_id, *, zoneID):
        self.relocations.append((self.current_tick, taxi_id, zoneID))
        if self.fault == "reposition":
            return self.result("reposition")
        assert taxi_id not in self.trip
        self.trip[taxi_id] = {"kind": "relocation", "finish": self.current_tick + self.travel_ticks,
                             "origin": self.positions[taxi_id], "destination": self.zone_positions[zoneID],
                             "zone": zoneID, "start": self.current_tick}
        return self.result("reposition")

    def request(self, mode, origin, destination, passengers, kwargs):
        identifier = self.request_sequence
        self.request_sequence += 1
        self.pending.append({"requestId": identifier, "originZoneId": origin, "destinationZoneId": destination,
                             "passengerCount": passengers, "currentWaitingTime": 0, "generationTick": self.current_tick,
                             "busRoute": -1 if mode == "taxi" else 1})
        self.commands.append(("request", mode, self.current_tick, kwargs))
        return self.result("request", [{"requestId": identifier, "status": "ok"}])

    def query_pending_requests(self):
        return {"data": [{**row, "currentWaitingTime": self.current_tick - row["generationTick"]} for row in self.pending]}

    def dispatch_taxi(self, taxi, request, **kwargs):
        row = next(row for row in self.pending if row["requestId"] == request)
        self.trip[taxi] = {"kind": "passenger", "pickup": self.current_tick + 5,
                           "finish": self.current_tick + 15, "request": copy.deepcopy(row)}
        return super().dispatch_taxi(taxi, request, **kwargs)

    def tick(self, count):
        self.steps.append(count)
        for _ in range(count):
            for taxi_id, row in self.taxis.items():
                if not row.get("passengerCount", 0):
                    row["transitMetrics"]["emptySeconds"] += 1
            self.current_tick += 1
            for taxi_id, trip in list(self.trip.items()):
                row = self.taxis[taxi_id]
                if trip["kind"] == "relocation":
                    fraction = min(1, (self.current_tick - trip["start"]) / self.travel_ticks)
                    position = tuple(a + fraction * (b - a) for a, b in zip(trip["origin"], trip["destination"]))
                    moved = math.dist(position, self.positions[taxi_id])
                    self.positions[taxi_id] = position
                    row["transitMetrics"]["distanceMeters"] += moved
                    row["transitMetrics"]["emptyDistanceMeters"] += moved
                    row["energyConsumed"] += moved / 1000
                    if self.current_tick == trip["finish"]:
                        row["zoneId"] = trip["zone"]
                        del self.trip[taxi_id]
                else:
                    request = trip["request"]
                    if self.current_tick == trip["pickup"]:
                        row["pickupRequests"] += 1
                        row["pickupPassengers"] += request["passengerCount"]
                        row["passengerCount"] = request["passengerCount"]
                        row["transitMetrics"]["pickupSamples"].append({"requestId": request["requestId"],
                            "passengers": request["passengerCount"], "generationTick": request["generationTick"],
                            "pickupTick": self.current_tick, "completionTick": None,
                            "waitingSeconds": self.current_tick - request["generationTick"]})
                    if self.current_tick == trip["finish"]:
                        row["dropoffRequests"] += 1
                        row["dropoffPassengers"] += request["passengerCount"]
                        row["passengerCount"] = 0
                        row["transitMetrics"]["pickupSamples"][-1]["completionTick"] = self.current_tick
                        del self.trip[taxi_id]


def service_with_events(events=None, count=1, lookahead=60, horizon=200):
    service = TransitService(step_size=1, reservation_lookahead_seconds=lookahead)
    service.set_demand({"mode": "events", "events": events if events is not None else [event()]})
    service.simulation_horizon_seconds = horizon
    client = MovingNative()
    service.client, service.mode = client, "live"
    service.deploy(count)
    client.positions.update({identifier: (float(index * 10), 0) for index, identifier in enumerate(client.taxis)})
    client.zone_positions = {stop["zone_id"]: (stop["x"], stop["y"]) for stop in service.stops}
    return service, client


class ReservationTests(unittest.TestCase):
    def test_window_boundary_physical_travel_hold_and_unchanged_request_wait(self):
        service, client = service_with_events()
        taxi = service.microtransit_metrics.taxi_ids[0]
        service.step(39)
        self.assertEqual(client.relocations, [])
        service.step(1)
        self.assertEqual(client.relocations, [(40, taxi, 2)])
        self.assertEqual(client.positions[taxi], (0, 0))
        self.assertIn(taxi, service.microtransit_metrics._baselines)
        service.step(59)
        self.assertEqual(service.generated_requests, 0)
        self.assertEqual(service.results()["reservation_audit"]["active_holds"], 1)
        self.assertEqual(client.positions[taxi], client.zone_positions[2])
        self.assertEqual(client.dispatches, [])
        service.step(1)
        self.assertEqual(service.generated_requests, 1)
        self.assertEqual([row[2] for row in client.commands if row[0] == "request"], [100])
        self.assertEqual(len(client.dispatches), 1)
        self.assertEqual(service.results()["reservation_audit"]["active_holds"], 0)
        service.step(20)
        metrics = service.results()["microtransit"]
        self.assertTrue(metrics["available"])
        self.assertEqual(metrics["waiting_time_samples"][0]["generation_tick"], 100)
        self.assertEqual(metrics["average_waiting_time_seconds"], 5)
        distance = math.dist((0, 0), client.zone_positions[2])
        self.assertAlmostEqual(metrics["total_deadhead_mileage_miles"], distance / METERS_PER_MILE)
        self.assertAlmostEqual(metrics["total_energy_kwh"], distance / 1000)
        self.assertEqual(metrics["total_vacant_time_seconds"], 110)
        self.assertEqual(service.results()["reservation_audit"]["attempted"], 1)

    def test_present_requests_first_earliest_future_event_then_nearest_owned_taxi(self):
        service, client = service_with_events([event(0), event(40, origin="stop-4"), event(30)], count=2)
        ids = service.microtransit_metrics.taxi_ids
        client.query_available_taxis = Mock(return_value={"data": [
            {"taxiId": ids[0], "zoneId": 1, "hasEnoughBattery": True, "passengerCount": 0},
            {"taxiId": ids[1], "zoneId": 1, "hasEnoughBattery": True, "passengerCount": 0},
            {"taxiId": 999, "zoneId": 2, "hasEnoughBattery": True, "passengerCount": 0}]})
        service._inject_due()
        service.dispatch(return_state=False)
        self.assertEqual(client.dispatches[0][0], ids[1])
        self.assertEqual(client.relocations, [(0, ids[0], 2)])
        self.assertNotIn(999, client.vehicle_queries[-1][0])
        self.assertEqual(service._reservations.holds[ids[0]], (1, 30.0))
        self.assertEqual(service.results()["reservation_audit"]["events_without_eligible_idle_taxi"], 1)

    def test_early_arrived_hold_not_stolen_by_new_pending_request(self):
        service, client = service_with_events()
        service.step(60)
        service._inject(event(60))
        service.dispatch(return_state=False)
        self.assertEqual(client.dispatches, [])
        service.step(40)
        self.assertEqual(client.dispatches[0][1], 0)  # oldest pending gets first priority after release
        self.assertEqual(service.generated_requests, 2)
        self.assertEqual(len(client.relocations), 1)

    def test_preposition_uses_fresh_projected_nearest_position_after_tick_change(self):
        service, client = service_with_events([event(70)], count=2)
        ids = service.microtransit_metrics.taxi_ids
        service.snapshot(return_state=False)  # cached tick-zero positions prefer second taxi
        client.tick(20)
        client.positions[ids[0]] = client.zone_positions[2]
        client.positions[ids[1]] = (0, 0)
        service.dispatch(return_state=False)
        self.assertEqual(client.relocations, [(20, ids[0], 2)])
        self.assertEqual(client.vehicle_queries[-1], (ids, {"transform_coords": True}, 20))
        self.assertEqual(service.generated_requests, 0)

    def test_unavailable_relocation_releases_without_forcing_early_availability(self):
        service, client = service_with_events()
        client.travel_ticks = 100
        service.step(100)
        audit = service.results()["reservation_audit"]
        self.assertEqual((audit["released"], audit["released_late"], audit["active_holds"]), (1, 1, 0))
        self.assertEqual(client.dispatches, [])
        self.assertEqual(service.generated_requests, 1)
        service.step(50)
        self.assertEqual(len(client.dispatches), 1)
        self.assertEqual(len(client.relocations), 1)

    def test_battery_occupancy_missing_position_and_foreign_fleet_never_reposition(self):
        service, client = service_with_events([event(30)], count=4)
        ids = service.microtransit_metrics.taxi_ids
        client.taxis[ids[0]]["hasEnoughBattery"] = False
        client.taxis[ids[1]]["passengerCount"] = 1
        client.taxis[ids[2]]["hasEnoughBattery"] = 1  # require actual boolean true
        client.positions[ids[3]] = (math.nan, 0)
        client.current_tick += 1  # The changed native position invalidates the cached frame.
        service.dispatch(return_state=False)
        service.dispatch(return_state=False)
        self.assertEqual(client.relocations, [])
        audit = service.state()["reservation_audit"]
        self.assertEqual(audit["events_without_eligible_idle_taxi"], 1)
        self.assertEqual(audit["events_with_missing_positions"], 1)
        self.assertTrue(any("Reservation prepositioning skipped" in warning for warning in service._warnings))

    def test_failed_command_latches_run_and_is_never_retried(self):
        service, client = service_with_events([event(30)])
        client.fault = "reposition"
        with self.assertRaisesRegex(RuntimeError, "must stop"):
            service.dispatch(return_state=False)
        for operation in (lambda: service.dispatch(return_state=False), lambda: service.step(30, auto_dispatch=False)):
            with self.assertRaisesRegex(RuntimeError, "previously failed"):
                operation()
        self.assertEqual(len(client.relocations), 1)
        self.assertEqual(client.current_tick, 0)
        self.assertEqual(service.state()["reservation_audit"]["failed"], 1)

    def test_step_partition_preserves_native_commands_and_exact_metrics(self):
        large, large_client = service_with_events([event(43), event(100), event(151)], lookahead=20)
        small, small_client = service_with_events([event(43), event(100), event(151)], lookahead=20)
        large.step(180)
        for seconds in (7, 16, 18, 19, 23, 17, 31, 49):
            small.step(seconds)
        self.assertEqual(large_client.relocations, small_client.relocations)
        self.assertEqual(large_client.dispatches, small_client.dispatches)
        self.assertEqual([row for row in large_client.commands if row[0] == "request"],
                         [row for row in small_client.commands if row[0] == "request"])
        self.assertEqual(large.results()["reservation_audit"], small.results()["reservation_audit"])
        self.assertEqual(large.results()["microtransit"], small.results()["microtransit"])
        self.assertLess(len(large_client.steps), 20)  # no passed-deadline one-tick spinning

    def test_no_future_knowledge_beyond_horizon_bus_events_or_time_zero_warmup(self):
        service, client = service_with_events([event(0), event(20, mode="bus"), event(200), event(210)], horizon=200)
        service.step(200)
        self.assertEqual(client.relocations, [])
        self.assertEqual(service.generated_requests, 2)
        self.assertEqual(service.results()["reservation_audit"]["attempted"], 0)
        self.assertTrue(service.results()["at_horizon"])

    def test_zero_disabled_uniform_rejection_validation_and_profile_comparison(self):
        for invalid in (-1, 3601, math.inf, math.nan, True, None, "invalid"):
            with self.subTest(value=invalid), self.assertRaises(ValueError):
                TransitService(reservation_lookahead_seconds=invalid)
        service = TransitService(reservation_lookahead_seconds=60)
        with self.assertRaisesRegex(ValueError, "explicit event"):
            service.deploy(0)
        with self.assertRaisesRegex(ValueError, "explicit event"):
            service.set_demand({"mode": "uniform"})
        service.set_demand({"mode": "events", "events": []})
        service.set_reservation_lookahead(3600)
        service.deploy(0)
        with self.assertRaisesRegex(ValueError, "after deployment"):
            service.set_reservation_lookahead(0)
        service, client = service_with_events(lookahead=0)
        service.step(120)
        self.assertEqual(client.relocations, [])
        profile_service, _ = profiled_service()
        profile_service.set_reservation_lookahead(600)
        self.assertIn("reservation lookahead", profile_service.state()["calibration_run"]["changed_settings"])
        profile_service.set_reservation_lookahead(0)
        self.assertEqual(profile_service.state()["calibration_run"]["status"], "calibrated")

    def test_next_deadline_is_strictly_future_and_audit_is_bounded(self):
        scheduler = ReservationLookahead(60, [event(30), event(100), event(100), event(200)])
        self.assertEqual(scheduler.next_deadline(0), 40)
        self.assertEqual(scheduler.next_deadline(40), 140)
        scheduler.begin(1, 8)
        scheduler.succeeded(1, 8)
        scheduler.release(100.2, {8})
        self.assertEqual(scheduler.audit()["released_after_desired"], 1)
        self.assertEqual(scheduler.audit()["released_late"], 0)
        self.assertNotIn("holds", scheduler.audit())

    def test_rejected_baseline_restores_reservation_events_and_control_state(self):
        service = TransitService(step_size=1, reservation_lookahead_seconds=60)
        service.set_demand({"mode": "events", "events": [event()]})
        original = service._reservations
        service._reservation_next_control_tick = 17
        with self.assertRaisesRegex(ValueError, "existing origin"):
            service.set_baseline({"scenario": {"stops": service.stops, "lines": service.lines},
                                  "metadata": {"duration_seconds": 200},
                                  "demand": {"mode": "events", "events": [event(origin="missing")]}})
        self.assertIs(service._reservations, original)
        self.assertEqual(service._reservations.times, [100])
        self.assertEqual(service._reservation_next_control_tick, 17)
        self.assertEqual(len(service.demand["events"]), 1)
        self.assertEqual(service._reservations.next_deadline(0), 40)


if __name__ == "__main__":
    unittest.main()
