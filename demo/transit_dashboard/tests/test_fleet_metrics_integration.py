"""Fleet origin allocation and native outcome integration across service APIs."""
import unittest

from demo.transit_dashboard.tests.test_annual_service import annual_service
from demo.transit_dashboard.tests.test_transit import FakeClient
from demo.transit_dashboard.helpers.transit import TransitService


class FleetAllocationTests(unittest.TestCase):
    def service(self):
        service = annual_service()
        # The first two stops are fixed-route-only; origins occupy later zones.
        service._annual_demand_model["atoms"] = [
            {"origin": "stop-3", "weight": 1},
            {"origin": "stop-4", "weight": 2},
            {"origin": "stop-4", "weight": 1},
        ]
        return service

    def test_exact_weighted_quantiles_exclude_fixed_stop_prefix(self):
        service = self.service()
        self.assertEqual(service._taxi_allocation(8), [0, 0, 2, 6])
        self.assertEqual(service.taxi_allocation_policy, "annual_origin_weighted")
        for count in (0, 1, 2, 3, 20, 1000):
            allocation = service._taxi_allocation(count)
            self.assertEqual(sum(allocation), count)
            self.assertEqual(allocation[:2], [0, 0])
            self.assertLessEqual(abs(allocation[2] - count / 4), 1)

    def test_policy_is_independent_of_stop_order_and_rng_seed(self):
        service = self.service()
        first = dict(zip([s["id"] for s in service.stops], service._taxi_allocation(7)))
        service.stops.reverse()
        service._demand_rng.seed(999)
        second = dict(zip([s["id"] for s in service.stops], service._taxi_allocation(7)))
        self.assertEqual(first, second)

    def test_missing_origin_is_rejected_without_silent_redistribution(self):
        service = self.service()
        service._annual_demand_model["atoms"].append({"origin": "missing", "weight": 100})
        client = FakeClient()
        service.client = client
        with self.assertRaisesRegex(ValueError, "origin zones"):
            service.deploy(10)
        self.assertEqual(client.commands, [])
        self.assertFalse(service.deployment_started)

    def test_legacy_stop_round_robin_is_preserved(self):
        service = TransitService()
        self.assertEqual(service._taxi_allocation(6), [2, 2, 1, 1])
        self.assertEqual(service.taxi_allocation_policy, "stop_round_robin")

    def test_live_spawn_uses_annual_allocations_and_baselines_only_created_taxis(self):
        service = self.service()
        service.client, service.mode = FakeClient(), "live"
        state = service.deploy(4)
        self.assertEqual([command for command in service.client.commands if command[0] == "taxi"],
                         [("taxi", 3, 1), ("taxi", 4, 3)])
        self.assertEqual(len(service.microtransit_metrics.taxi_ids), 4)
        self.assertTrue(state["microtransit"]["available"])
        self.assertEqual(state["metrics"]["total_vehicle_mileage_miles"], 0)


class ServiceMetricIntegrationTests(unittest.TestCase):
    def test_actual_native_outcomes_reach_state_history_results_and_export(self):
        service = annual_service()
        service.client, service.mode = FakeClient(), "live"
        service.deploy(1)
        service.generated_by_mode["taxi"] = 5
        service.generated_requests_by_mode["taxi"] = 3
        taxi = service.client.taxis[service.microtransit_metrics.taxi_ids[0]]
        taxi.update(energyConsumed=0.25, pickupRequests=2, pickupPassengers=3,
                    dropoffRequests=1, dropoffPassengers=2)
        taxi["transitMetrics"].update(distanceMeters=1609.344, emptyDistanceMeters=804.672,
            emptySeconds=120, pickupSamples=[
                {"requestId": 1, "passengers": 2, "generationTick": 0, "pickupTick": 100,
                 "waitingSeconds": 20, "completionTick": 200},
                {"requestId": 2, "passengers": 1, "generationTick": 0, "pickupTick": 400,
                 "waitingSeconds": 80, "completionTick": None},
            ])
        # Foreign zone totals must not alter taxi-only exact outcomes.
        service.client.zones[0]["dropoffBusPassengers"] += 900
        service.client.zones[0]["dropoffTaxiPassengers"] += 700
        state = service.snapshot()
        self.assertEqual(state["metrics"]["served_passengers"], 2)
        self.assertEqual(state["metrics"]["service_rate_percent"], 40)
        self.assertEqual(state["metrics"]["average_waiting_time_seconds"], 40)
        self.assertEqual(state["metrics"]["total_vehicle_mileage_miles"], 1)
        self.assertNotIn("waiting_time_samples", state["microtransit"])
        self.assertEqual(service.history[-1]["served_passengers"], 2)
        result = service.results()["microtransit"]
        self.assertEqual([s["status"] for s in result["waiting_time_samples"]], ["completed", "on_board"])
        self.assertEqual(service.export()["results"]["microtransit"], result)

    def test_missing_metric_capability_fails_before_creation(self):
        service = annual_service()
        service.client = FakeClient()
        service.client.query_capabilities = lambda: {"taxiPassengerCapacity": True}
        with self.assertRaisesRegex(ValueError, "metric collection"):
            service.deploy(1)
        self.assertEqual(service.client.commands, [])

    def test_old_snapshot_cannot_silently_supply_zero_counters(self):
        service = annual_service()
        service.client, service.mode = FakeClient(), "live"
        service.deploy(1)
        taxi = service.client.taxis[service.microtransit_metrics.taxi_ids[0]]
        del taxi["transitMetrics"]
        state = service.snapshot()
        self.assertFalse(state["microtransit"]["available"])
        self.assertIsNone(state["metrics"]["total_vehicle_mileage_miles"])

    def test_old_six_seat_runtime_without_idle_lane_fix_fails_before_creation(self):
        service = annual_service()
        service.client = FakeClient()
        service.client.query_capabilities = lambda: {"taxiPassengerCapacity": True, "taxiLifecycleMetricsVersion": 1}
        with self.assertRaisesRegex(ValueError, "idle-lane correction"):
            service.deploy(1)
        self.assertEqual(service.client.commands, [])


if __name__ == "__main__":
    unittest.main()
