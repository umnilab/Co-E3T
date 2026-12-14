"""Annual controls, six-seat enforcement, and HTTP integration contracts."""
import copy
import json
import threading
import unittest
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from demo.transit_dashboard.annual_demand import generate_annual_demand
from demo.transit_dashboard.server import make_server
from demo.transit_dashboard.tests.test_transit import FakeClient
from demo.transit_dashboard.helpers.transit import TransitService


def annual_service():
    service = TransitService()
    model = {
        "atoms": [{"origin": "stop-1", "destination": "stop-2", "passengers": 6,
                   "time_bin": 32, "weight": 10}],
        "cumulative_weights": [10], "total_weight": 10, "bin_seconds": 900,
        "default_params": {"mean_requests_per_day": 10, "daily_cv": 0, "seed": 42},
        "audit": {"profile_source": "Annual test", "training_day_count": 2,
                  "source": {"date_start": "2022-07-01", "date_end": "2023-06-30"}},
    }
    generated = generate_annual_demand(model, service_date="2023-06-05", start_time="00:00:00",
                                       duration_seconds=7 * 86400)
    service.set_baseline({"scenario": {"stops": service.stops, "lines": service.lines},
                          "demand": generated["demand"], "annual_model": model,
                          "metadata": {"status": "ready", "service_date": "2023-06-05",
                                       "start_time": "00:00:00", "duration_seconds": 7 * 86400,
                                       "demand_model": generated["demand_model"]}})
    return service


class AnnualServiceTests(unittest.TestCase):
    def test_controls_regenerate_all_days_reproducibly_and_preserve_plan(self):
        service = annual_service()
        plan = copy.deepcopy(service.lines)
        params = {"mean_requests_per_day": 20, "daily_cv": 0, "seed": 7}
        state = service.set_demand_model(params)
        self.assertEqual([d["requests"] for d in state["demand_model"]["daily_counts"]], [20] * 7)
        self.assertEqual(len(state["demand"]["events"]), 140)
        self.assertEqual(service.set_demand_model(params)["demand"], state["demand"])
        self.assertEqual(service.lines, plan)
        self.assertFalse(state["calibration"]["source_comparison_available"])
        self.assertTrue(all(d["coverage"] == "modeled_from_annual_profile" for d in state["calibration"]["replay"]["daily"]))
        self.assertEqual(state["microtransit_capacity"], 6)

    def test_rejected_parameters_are_atomic_and_applied_plan_is_locked(self):
        service = annual_service()
        original = service.state()
        for params in ({"daily_cv": -1}, {"mean_requests_per_day": 5001}, {"seed": True}, {"unexpected": 1}):
            with self.subTest(params=params), self.assertRaises(ValueError):
                service.set_demand_model(params)
            self.assertEqual(service.state()["demand"], original["demand"])
            self.assertEqual(service.state()["demand_model"], original["demand_model"])
        service.deploy(0)
        with self.assertRaisesRegex(ValueError, "after applying"):
            service.set_demand_model({"seed": 2})

    def test_plan_validation_preserves_model_and_custom_demand_clears_it(self):
        service = annual_service()
        service.set_scenario({"stops": service.stops, "lines": service.lines})
        self.assertIsNotNone(service.state()["demand_model"])
        service.set_demand({"mode": "events", "events": []})
        self.assertIsNone(service.state()["demand_model"])
        with self.assertRaisesRegex(ValueError, "no annual"):
            service.set_demand_model({"seed": 2})

    def test_http_model_endpoint_and_invalid_controls(self):
        service = annual_service()
        server = make_server(service, port=0)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            def post(payload):
                request = Request(f"http://127.0.0.1:{server.server_port}/api/demand_model",
                                  data=json.dumps(payload).encode(), headers={"Content-Type": "application/json"})
                with urlopen(request) as response:
                    return json.load(response)
            self.assertEqual(post({"mean_requests_per_day": 0})["demand_model"]["generated_requests"], 0)
            with self.assertRaises(HTTPError) as error:
                post({"daily_cv": 4})
            self.assertEqual(error.exception.code, 400)
            self.assertEqual(service.demand["events"], [])
        finally:
            server.shutdown()
            server.server_close()
            thread.join()

    def test_microtransit_party_capacity_and_native_confirmation(self):
        service = annual_service()
        event = {**service.demand["events"][0], "passengers": 7}
        with self.assertRaises(ValueError):
            service.set_demand({"mode": "events", "events": [event]})
        client = FakeClient()
        service.client = client
        service.mode = "live"
        service.deploy(1)
        self.assertEqual(client.last_taxi_capacity, 6)

    def test_old_simulator_rejected_before_any_creation(self):
        service = annual_service()
        client = FakeClient()
        client.query_capabilities = lambda: {"status": "ok"}
        service.client = client
        with self.assertRaisesRegex(ValueError, "No simulator changes"):
            service.deploy(1)
        self.assertEqual(client.commands, [])
        self.assertFalse(service.deployment_started)


if __name__ == "__main__":
    unittest.main()
