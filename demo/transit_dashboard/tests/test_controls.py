"""Demand-scale, native-seed lifecycle and owned-fleet dispatch contracts."""
import copy
import unittest
from unittest.mock import Mock

from demo.transit_dashboard.tests.test_annual_service import annual_service
from demo.transit_dashboard.tests.test_transit import FakeClient


class DemandMultiplierTests(unittest.TestCase):
    def test_repeated_multiplier_does_not_compound_or_drift_events(self):
        service = annual_service()
        first = service.set_demand_model({"multiplier": 2})
        self.assertEqual(first["demand_model"]["base_mean_requests_per_day"], 10)
        self.assertEqual(first["demand_model"]["mean_requests_per_day"], 20)
        self.assertEqual(first["demand_model"]["generated_requests"], 140)
        again = service.set_demand_model({"multiplier": 2})
        self.assertEqual(again["demand"], first["demand"])
        self.assertEqual(again["demand_model"], first["demand_model"])
        changed_seed = service.set_demand_model({"seed": 3})
        self.assertEqual(changed_seed["demand_model"]["mean_requests_per_day"], 20)
        self.assertEqual(changed_seed["demand_model"]["multiplier"], 2)

    def test_zero_and_reset_scale_restore_original_base_without_plan_changes(self):
        service = annual_service()
        original = copy.deepcopy(service.demand)
        plan = copy.deepcopy(service.lines)
        zero = service.set_demand_model({"multiplier": 0})
        self.assertEqual(zero["demand"]["events"], [])
        self.assertEqual(zero["demand_model"]["base_mean_requests_per_day"], 10)
        self.assertEqual(service.set_demand_model({"multiplier": 1})["demand"], original)
        self.assertEqual(service.lines, plan)

    def test_base_mean_edit_retains_scale_and_invalid_scaled_limit_is_atomic(self):
        service = annual_service()
        service.set_demand_model({"multiplier": 2})
        changed = service.set_demand_model({"base_mean_requests_per_day": 15})
        self.assertEqual(changed["demand_model"]["mean_requests_per_day"], 30)
        before = copy.deepcopy(service.state())
        for parameters in ({"multiplier": -1}, {"multiplier": 4}, {"multiplier": True},
                           {"multiplier": float("nan")}, {"base_mean_requests_per_day": 3000},
                           {"mean_requests_per_day": 1, "base_mean_requests_per_day": 2}):
            with self.subTest(parameters=parameters), self.assertRaises(ValueError):
                service.set_demand_model(parameters)
            self.assertEqual(service.demand, before["demand"])
            self.assertEqual(service.state()["demand_model"], before["demand_model"])


class NativeSimulationSeedTests(unittest.TestCase):
    def live_service(self):
        service = annual_service()
        service.client, service.mode = FakeClient(), "live"
        return service

    def test_native_callback_restarts_clock_and_does_not_change_demand_seed(self):
        service = self.live_service()
        original_demand = copy.deepcopy(service.demand)
        service.history = [{"tick": 1}]

        def restart(seed):
            self.assertFalse(service.simulation_ready)
            self.assertEqual(seed, 17)
            service.client = FakeClient()
            service.client.current_tick = 25

        service.simulation_seed_setter = Mock(side_effect=restart)
        result = service.set_simulation_seed(17)
        service.simulation_seed_setter.assert_called_once_with(17)
        self.assertTrue(result["simulation_ready"])
        self.assertEqual(result["simulation_seed"], 17)
        self.assertEqual(service.tick, 25)
        self.assertEqual(service.start_tick, 25)
        self.assertEqual(service.elapsed, 0)
        self.assertEqual(service.history, [])
        self.assertEqual(service.demand, original_demand)
        service.set_simulation_seed(17)
        self.assertEqual(service.simulation_seed_setter.call_count, 1)

    def test_restart_failure_blocks_deploy_then_same_old_seed_can_retry(self):
        service = self.live_service()
        service.simulation_seed_setter = Mock(side_effect=RuntimeError("native restart failed"))
        with self.assertRaisesRegex(RuntimeError, "native restart failed"):
            service.set_simulation_seed(7)
        self.assertFalse(service.simulation_ready)
        self.assertEqual(service.simulation_seed, 42)
        with self.assertRaisesRegex(ValueError, "unavailable after a seed restart"):
            service.deploy(1)
        self.assertEqual(service.client.commands, [])
        service.simulation_seed_setter = Mock()
        result = service.set_simulation_seed(42)
        service.simulation_seed_setter.assert_called_once_with(42)
        self.assertTrue(result["simulation_ready"])

    def test_attached_seed_relabel_and_after_deployment_changes_are_rejected(self):
        service = self.live_service()
        with self.assertRaisesRegex(ValueError, "attached simulation"):
            service.set_simulation_seed(2)
        self.assertEqual(service.simulation_seed, 42)
        service.simulation_seed_setter = Mock()
        service.deploy(0)
        for seed in (42, 7):
            with self.assertRaisesRegex(ValueError, "after deployment"):
                service.set_simulation_seed(seed)
        service.simulation_seed_setter.assert_not_called()

    def test_native_signed_int_seed_limits_are_validated_before_callback(self):
        service = self.live_service()
        service.simulation_seed_setter = Mock()
        for seed in (-1, True, 1.5, 2147483648, float("nan")):
            with self.subTest(seed=seed), self.assertRaises(ValueError):
                service.set_simulation_seed(seed)
        service.simulation_seed_setter.assert_not_called()
        self.assertTrue(service.simulation_ready)
        self.assertEqual(service.set_simulation_seed(2147483647)["simulation_seed"], 2147483647)


class OwnedFleetDispatchTests(unittest.TestCase):
    def service(self, fleet_size):
        service = annual_service()
        service.client, service.mode = FakeClient(), "live"
        service.deploy(fleet_size)
        service._inject({"origin": "stop-1", "destination": "stop-2", "mode": "taxi", "passengers": 2})
        return service

    def test_foreign_same_zone_taxi_cannot_preempt_owned_taxi(self):
        service = self.service(1)
        owned = service.microtransit_metrics.taxi_ids[0]
        service.client.query_available_taxis = lambda: {"data": [
            {"taxiId": 99, "zoneId": 1}, {"taxiId": owned, "zoneId": 2}]}
        service.dispatch()
        self.assertEqual(service.client.dispatches, [(owned, 0, {"origin_zone_id": 1})])

    def test_zero_fleet_does_not_borrow_foreign_taxis(self):
        service = self.service(0)
        service.client.query_available_taxis = lambda: {"data": [{"taxiId": 99, "zoneId": 1}]}
        service.dispatch()
        self.assertEqual(service.client.dispatches, [])
        self.assertEqual(len(service.client.pending), 1)

    def test_unavailable_owned_fleet_leaves_request_pending(self):
        service = self.service(1)
        service.client.query_available_taxis = lambda: {"data": [{"taxiId": 99, "zoneId": 1}]}
        service.dispatch()
        self.assertEqual(service.client.dispatches, [])
        self.assertEqual(len(service.client.pending), 1)


if __name__ == "__main__":
    unittest.main()
