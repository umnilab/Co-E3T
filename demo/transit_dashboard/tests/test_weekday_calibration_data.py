import copy
import unittest

from demo.transit_dashboard.weekday_calibration_data import date_subset, summarize


class WeekdayCalibrationDataTests(unittest.TestCase):
    def test_request_and_passenger_weights_remain_distinct(self):
        common = {"date": "2023-01-02", "pickup_seconds": 3600,
                  "cancel_reason": "", "cancel_elapsed_seconds": None,
                  "arrival_precedes_cancel": False}
        rows = [{**common, "status": "completed", "passengers": 2, "lateness_seconds": 120},
                {**common, "status": "cancel", "passengers": 1, "lateness_seconds": None}]
        result = summarize(rows)
        self.assertEqual(result["request_service_rate"], 0.5)
        self.assertEqual(result["passenger_service_rate"], 2 / 3)
        self.assertEqual(result["completed_lateness"]["counts"], [1])
        self.assertEqual(result["completed_lateness_passenger_weighted"]["counts"], [2])

    def test_subset_weights_and_locations_exclude_other_dates(self):
        def day(date, passengers):
            return {"date": date, "weekday": 0, "source_rows": 2,
                    "status_counts": {"completed": 1, "supply_issue": 1},
                    "eligible_requests": 2, "valid_requests": 2, "valid_passengers": passengers}
        model = {"locations": [[0, 0], [1, 1], [2, 2]],
                 "atoms": [[0, 1, 32, 1, 2], [1, 2, 40, 2, 2]],
                 "atom_metrics": [{"pooled": 99}, {"pooled": 999}],
                 "days": [day("2023-03-27", 2), day("2023-04-03", 4)],
                 "day_atoms": [[[0, 2]], [[1, 2]]], "source": {},
                 "pickup_time_basis_counts": {"unavailable_by_date": 4},
                 "counts": {}, "summary": {}}
        before = copy.deepcopy(model)
        result = date_subset(model, "2023-01-01", "2023-03-31")
        self.assertEqual(model, before)
        self.assertEqual(result["locations"], [[0, 0], [1, 1]])
        self.assertEqual(result["atoms"], [[0, 1, 32, 1, 2]])
        self.assertEqual(result["training_day_indices"], [0])
        self.assertEqual(result["counts"]["valid_requests"], 2)
        self.assertEqual(result["summary"]["observed_day_requests"]["mean"], 2)
        self.assertEqual(result["summary"]["time_bin_counts"], [[32, 2]])
        self.assertEqual(result["atom_metrics"], [{}])
        self.assertEqual(result["pickup_time_basis_counts"], {})
        self.assertEqual(result["summary"]["source_calibration"], {})


if __name__ == "__main__":
    unittest.main()
