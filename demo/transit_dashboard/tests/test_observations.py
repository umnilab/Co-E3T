"""Checks for cohort selection, censored estimation, and portable HTTP results."""
from datetime import datetime, time
import json
from pathlib import Path
import tempfile
import threading
import unittest
from urllib.request import urlopen

import numpy as np

from demo.transit_dashboard.prepare_observations import aggregate_rows
from demo.transit_dashboard.reneging import (
    cohort_arrays, fit_model, kaplan_meier, conditional_leaving_probability,
)
from demo.transit_dashboard.observations import load_observations
from demo.transit_dashboard.server import make_server


def record(identifier, status="comp", **kwargs):
    return {"Trip ID": identifier, "Trip Date": datetime(2023, 1, 2), "Trip Status": status,
            "Vehicle ID": "vehicle-A", "Run ID": f"run-{identifier}", "Total Passengers": 1,
            "Requested Pick-up Time": time(9), "Earliest Pick-up": time(8, 45),
            "Promised Pick-up Time": time(9), "Reported Pick-up Arrival Time": time(9, 10),
            "Cancel Time": None, "Cancel Type": None, **kwargs}


class ObservationTests(unittest.TestCase):
    def test_vehicle_ids_are_distinct_from_run_ids_and_missing_days_are_not_zero(self):
        rows = [record(1), record(2), record(3, **{"Trip Date": datetime(2023, 1, 4), "Vehicle ID": "vehicle-B"}), record(1)]
        result, data = aggregate_rows(rows)
        self.assertEqual(result["supply"]["distinct_completed_vehicle_ids"], 2)
        self.assertEqual(result["daily"][0]["completed_runs"], 2)
        self.assertEqual(result["daily"][0]["vehicles_with_completed_trips"], 1)
        self.assertEqual(result["period"]["missing_source_days"], 1)
        self.assertEqual(result["audit"]["duplicate_trip_id"], 1)
        serialized = json.dumps([result, data])
        self.assertNotIn("vehicle-A", serialized)
        self.assertNotIn("run-1", serialized)

    def test_event_definition_excludes_advance_cancel_no_show_and_arrived_vehicle(self):
        rows = [record(1), record(2, **{"Reported Pick-up Arrival Time": time(8, 50)})]
        for identifier, reason, timestamp, arrival in (
            (3, "Late Cancel", datetime(2023, 1, 2, 9, 20), None),
            (4, "Late Cancel", datetime(2023, 1, 2, 8, 55), None),
            (5, "Late Cancel", datetime(2023, 1, 2, 9, 20), time(9, 15)),
            (6, "Denial", datetime(2023, 1, 2, 9, 20), None),
            (7, "Advanced Cancel", datetime(2023, 1, 2, 9, 20), None),
        ):
            rows.append(record(identifier, "cancel", **{"Cancel Type": reason, "Cancel Time": timestamp,
                                                         "Reported Pick-up Arrival Time": arrival}))
        rows.append(record(8, "noshow"))
        summary, cohort = aggregate_rows(rows)
        _, times, events, counts = cohort_arrays(cohort)
        self.assertEqual(counts.sum(), 3)
        self.assertEqual(counts[events].sum(), 1)
        self.assertIn(0, times)
        self.assertEqual(summary["pickup_lateness"]["early_pickups"], 1)
        _, _, broad_events, broad_counts = cohort_arrays(cohort, broad=True)
        self.assertEqual(broad_counts[broad_events].sum(), 2)

    def test_censoring_horizon_does_not_turn_later_cancels_into_events(self):
        cohort = {"rows": [["2023-01-01", 12000, "late_cancel", 2], ["2023-01-01", 600, "pickup", 10]]}
        _, t, e, c = cohort_arrays(cohort)
        self.assertEqual(c[e].sum(), 0)
        self.assertEqual(t.max(), 180)

    def test_known_censored_weibull_is_recovered(self):
        rng = np.random.default_rng(41)
        latent = rng.weibull(1.7, 12000) * 40
        pickup = rng.uniform(0, 60, len(latent))
        times, events = np.minimum(latent, pickup), latent <= pickup
        model = fit_model(times, events, np.ones(len(times)), "weibull")
        self.assertAlmostEqual(model["shape"], 1.7, delta=.1)
        self.assertAlmostEqual(model["scale_minutes"], 40, delta=2)
        self.assertGreater(conditional_leaving_probability(30, 1, 1.7, 40),
                           conditional_leaving_probability(0, 1, 1.7, 40))
        self.assertEqual(conditional_leaving_probability(30, 0, 1.7, 40), 0)

    def test_km_ties_remove_events_before_censors(self):
        curve = kaplan_meier(np.array([0., 10., 10., 20.]), np.array([False, True, False, False]), np.array([1., 1., 1., 1.]))
        self.assertAlmostEqual(curve[1]["cdf"], 1 / 3)
        self.assertEqual(curve[1]["at_risk"], 3)

    def test_fit_source_mismatch_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "summary.json").write_text(json.dumps({"schema_version": 1, "source": {"sha256": "one"}}))
            (root / "reneging_fit.json").write_text(json.dumps({"source_sha256": "two"}))
            with self.assertRaisesRegex(ValueError, "does not match"):
                load_observations(root)

    def test_bundled_reconciliation_and_http_downloads(self):
        observations = load_observations()
        self.assertEqual(observations["demand"]["unique_trip_records"], 121281)
        self.assertEqual(sum(row["count"] for row in observations["pickup_lateness"]["histogram"]), 63841)
        self.assertEqual(sum(row["source_rows"] for row in observations["daily"]), 121281)
        self.assertEqual(observations["supply"]["distinct_completed_vehicle_ids"], 48)
        self.assertFalse(observations["reneging"]["simulation_ready"])
        server = make_server(object(), port=0)
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            base = f"http://127.0.0.1:{server.server_port}"
            with urlopen(base + "/api/observations") as response:
                self.assertEqual(json.load(response)["reneging"]["selected"]["events"], 151)
            with urlopen(base + "/api/reneging.ipynb") as response:
                notebook = json.load(response)
                self.assertEqual(notebook["nbformat"], 4)
        finally:
            server.shutdown()
            server.server_close()
            worker.join()


if __name__ == "__main__":
    unittest.main()
