"""Forecasting reads the active cohort and never mutates simulation demand."""
import copy
from datetime import date, timedelta
import json
import threading
import unittest
from urllib.error import HTTPError
from urllib.request import urlopen

from demo.transit_dashboard.helpers.transit import TransitService
from demo.transit_dashboard.server import make_server


class DemandForecastEndpointTests(unittest.TestCase):
    def setUp(self):
        self.service = TransitService()
        start = date(2022, 7, 1)
        observations = [
            {"date": (start + timedelta(days=i)).isoformat(),
             "weekday": (start + timedelta(days=i)).weekday(), "requests": 100 + i % 7}
            for i in range(365) if (start + timedelta(days=i)).weekday() < 5
        ]
        self.service._annual_demand_model = {
            "weekday_only": True, "active_weekdays": list(range(5)),
            "audit": {"source": {"date_start": "2022-07-01", "date_end": "2023-06-30", "weekday_only": True},
                      "daily_training_counts": observations},
        }
        self.server = make_server(self.service, port=0)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.close_server)
        self.url = f"http://127.0.0.1:{self.server.server_port}/api/demand_forecast"

    def close_server(self):
        self.server.shutdown()
        self.thread.join(timeout=2)
        self.server.server_close()

    def test_forecast_uses_active_mapped_history_without_changing_demand(self):
        original = copy.deepcopy(self.service.demand)
        model = copy.deepcopy(self.service._annual_demand_model)
        with urlopen(self.url + "?horizon_days=3&history_days=365&validation_days=28") as response:
            report = json.load(response)
            self.assertIn("transit-demand-forecast.json", response.headers["Content-Disposition"])
        self.assertEqual(len(report["forecast"]), 3)
        self.assertEqual(report["forecast"][0]["date"], "2023-07-01")
        self.assertEqual(report["forecast"][0]["predicted_requests"], 0)
        self.assertGreater(report["forecast"][2]["predicted_requests"], 0)
        self.assertEqual(report["training"]["observed_days"], 261)
        self.assertEqual(self.service.demand, original)
        self.assertEqual(self.service._annual_demand_model, model)

    def test_historical_cutoff_excludes_later_records(self):
        with urlopen(self.url + "?forecast_start=2023-06-01") as response:
            report = json.load(response)
        self.assertLess(report["training"]["last_observed_date"], "2023-06-01")
        self.assertEqual(report["forecast"][0]["date"], "2023-06-01")

    def test_invalid_query_returns_400(self):
        for query in ("horizon_days=abc", "horizon_days=0", "horizon_days=91",
                      "history_days=-1", "forecast_start=2023-02-30", "validation_days=0",
                      "horizon_days=7&horizon_days=8", "source=arbitrary.json"):
            with self.subTest(query=query), self.assertRaises(HTTPError) as error:
                urlopen(self.url + "?" + query)
            self.assertEqual(error.exception.code, 400)

    def test_custom_scenario_does_not_fall_back_to_unrelated_history(self):
        self.service._annual_demand_model = None
        with urlopen(self.url) as response:
            report = json.load(response)
        self.assertEqual(report["status"], "unavailable")
        self.assertNotIn("forecast", report)
