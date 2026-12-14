"""Spatial projections retain request mass and never learn holdout O/D shares."""
import json
import unittest

from demo.transit_dashboard.forecast_od import build_spatial_report


def fixture():
    dates = ["2023-05-15", "2023-05-22", "2023-05-23", "2023-05-29", "2023-05-30",
             "2023-06-05", "2023-06-06", "2023-06-12"]
    source = {
        "locations": [[5, 5], [15, 5], [25, 5], [35, 5], [45, 5], [-5, 5], [6, 5]],
        "atoms": [[0, 1, 32, 1, 1000], [2, 3, 32, 2, 1000],
                  [0, 1, 32, 7, 1000], [0, 5, 32, 1, 1000], [0, 6, 32, 1, 1000],
                  [4, 1, 32, 1, 1000]],
        "days": [{"date": day, "source_rows": 100} for day in dates],
        "training_day_indices": list(range(len(dates))),
        "day_atoms": [
            [[1, 90000]],  # Before the requested training window: never used.
            [[0, 30], [1, 10], [5, 10], [2, 999], [3, 999], [4, 999]],
            [[1, 40]],
            [[0, 10], [1, 20], [5, 20]],
            [[2, 100]],  # Source-present zero after the six-seat filter.
            [[0, 4], [1, 6], [2, 999], [3, 999], [4, 999]],
            [[0, 10], [5, 10]],
            [[0, 90000]],  # Later source dates cannot influence this forecast.
        ],
    }
    forecast = {"active_weekdays": list(range(5)), "validation": {
        "status": "ready", "start_date": "2023-06-05", "end_date": "2023-06-11",
        "training": {"window_start": "2023-05-22", "window_end": "2023-06-04",
                     "first_observed_date": "2023-05-22", "last_observed_date": "2023-05-30",
                     "observed_days": 4},
        "predictions": [{"date": "2023-06-05", "actual_requests": 10, "predicted_requests": 100},
                        {"date": "2023-06-06", "actual_requests": 20, "predicted_requests": 50}],
    }}
    return source, forecast


def mapper(x, y):
    if x < 0:
        raise ValueError("Unmapped endpoint")
    if x == 6:
        x = 5
    return {"road_id": str(x), "x": x, "y": y}


class ForecastODTests(unittest.TestCase):
    def report(self, source=None, forecast=None, **options):
        default_source, default_forecast = fixture()
        return build_spatial_report(source if source is not None else default_source, mapper,
                                    forecast if forecast is not None else default_forecast,
                                    extent=[0, 0, 40, 20], cell_m=10, **options)

    def test_weekday_allocation_filtering_request_units_and_mass_balance(self):
        report = self.report()
        self.assertEqual(report["training_observed_days"], 4)
        self.assertEqual(report["holdout_observed_days"], 2)
        for name in ("origin", "destination"):
            observed = report["panels"][f"observed_{name}"]
            predicted = report["panels"][f"predicted_{name}"]
            self.assertAlmostEqual(observed["total_requests"], 30)
            self.assertAlmostEqual(predicted["total_requests"], 150)
            self.assertAlmostEqual(sum(cell["percentage"] for cell in predicted["cells"]), 100)
            self.assertAlmostEqual(sum(cell["requests"] for cell in predicted["cells"]), 150)
        predicted_origin = {cell["column"]: cell["requests"] for cell in report["panels"]["predicted_origin"]["cells"]}
        self.assertEqual(predicted_origin, {0: 40, 2: 80, 4: 30})
        predicted_destination = {cell["column"]: cell["requests"] for cell in report["panels"]["predicted_destination"]["cells"]}
        self.assertEqual(predicted_destination, {1: 70, 3: 80})
        # Party size two does not double the request count; oversize, unmapped
        # and same-zone trips do not enter the source or forecast mass.
        self.assertAlmostEqual(report["panels"]["observed_origin"]["total_requests"], 30)

    def test_holdout_od_changes_never_change_predicted_distribution(self):
        source, forecast = fixture()
        before = self.report(source, forecast)
        source["day_atoms"][5] = [[5, 10]]
        source["day_atoms"][6] = [[1, 20]]
        for atom in source["atoms"]:
            atom[4] += 100000  # All-year atom weights also must never be used.
        after = self.report(source, forecast)
        for endpoint in ("origin", "destination"):
            self.assertEqual(before["panels"][f"predicted_{endpoint}"], after["panels"][f"predicted_{endpoint}"])
            self.assertNotEqual(before["panels"][f"observed_{endpoint}"], after["panels"][f"observed_{endpoint}"])

    def test_old_and_later_source_rows_cannot_enter_shares(self):
        source, forecast = fixture()
        before = self.report(source, forecast)
        source["day_atoms"][0] = [[5, 9999999]]
        source["day_atoms"][-1] = [[1, 9999999]]
        after = self.report(source, forecast)
        self.assertEqual(before, after)

    def test_outside_display_cells_remain_in_denominators(self):
        report = self.report()
        predicted = report["panels"]["predicted_origin"]
        self.assertEqual(predicted["outside_display_requests"], 30)
        self.assertAlmostEqual(sum(cell["percentage"] for cell in predicted["cells"] if cell["in_display_extent"]), 80)
        observed = report["panels"]["observed_origin"]
        self.assertEqual(observed["outside_display_requests"], 10)
        self.assertAlmostEqual(sum(cell["percentage"] for cell in observed["cells"] if cell["in_display_extent"]), 100 * 20 / 30)

    def test_zero_holdout_dates_are_observations_and_json_stays_finite(self):
        source, forecast = fixture()
        source["day_atoms"][5] = []
        source["day_atoms"][6] = [[2, 100]]
        for row in forecast["validation"]["predictions"]:
            row["actual_requests"] = row["predicted_requests"] = 0
        report = self.report(source, forecast)
        self.assertEqual(report["holdout_observed_days"], 2)
        self.assertEqual(report["training_observed_days"], 4)
        for panel in report["panels"].values():
            self.assertEqual(panel["total_requests"], 0)
        for metrics in report["spatial_metrics"].values():
            self.assertEqual(metrics["mae_requests_per_cell"], 0)
            self.assertIsNone(metrics["total_variation_pct"])
        json.dumps(report, allow_nan=False)

    def test_no_same_weekday_demand_uses_explicit_earlier_pooled_shares(self):
        source, forecast = fixture()
        source["day_atoms"][2] = []
        report = self.report(source, forecast)
        self.assertTrue(any("pooled training shares" in warning for warning in report["warnings"]))
        self.assertAlmostEqual(report["panels"]["predicted_origin"]["total_requests"], 150)

    def test_missing_holdout_date_and_mismatched_mapped_counts_are_rejected(self):
        source, forecast = fixture()
        source["training_day_indices"].remove(5)
        with self.assertRaisesRegex(ValueError, "does not match"):
            self.report(source, forecast)
        source, forecast = fixture()
        forecast["validation"]["predictions"][0]["actual_requests"] += 1
        with self.assertRaisesRegex(ValueError, "does not match"):
            self.report(source, forecast)

    def test_no_earlier_od_support_for_positive_forecast_is_rejected(self):
        source, forecast = fixture()
        for index in (1, 2, 3, 4):
            source["day_atoms"][index] = []
        with self.assertRaisesRegex(ValueError, "No earlier mapped"):
            self.report(source, forecast)


if __name__ == "__main__":
    unittest.main()
