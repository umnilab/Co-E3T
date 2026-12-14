import copy
import json
import unittest
from datetime import date, timedelta

from demo.transit_dashboard.helpers.transit_calibration import calibration_report


class CalibrationReportTests(unittest.TestCase):
    def setUp(self):
        self.metadata = {"status": "ready", "service_date": "2023-06-01", "start_time": "06:30",
                         "step_size": 0.2, "injection_boundary_policy": "exclusive",
                         "observed": {"requests": 3, "passengers": 6,
                                      "hourly_requests": [{"hour": 6, "requests": 2}, {"hour": 7, "requests": 1}]}}
        self.demand = {"mode": "events", "events": [
            {"time_seconds": 0, "mode": "taxi", "passengers": 2},
            {"time_seconds": 0.21, "mode": "taxi", "passengers": 1},
            {"time_seconds": 1800, "mode": "bus", "passengers": 3}]}

    def report(self, elapsed, metrics=None, history=None):
        return calibration_report(self.metadata, self.demand, elapsed, metrics or {}, history or [])

    def test_due_counts_use_half_open_tick_grid_and_passenger_units(self):
        self.assertEqual(self.report(0)["replay"]["expected_requests"], 0)
        at_boundary = self.report(.4, {"generated_requests": 1, "generated_passengers": 2})["replay"]
        self.assertEqual(at_boundary["expected_requests"], 1)
        self.assertEqual(at_boundary["expected_passengers"], 2)
        self.assertEqual(at_boundary["request_gap"], 0)
        after = self.report(.6, {"generated_requests": 2, "generated_passengers": 3})["replay"]
        self.assertEqual(after["expected_requests"], 2)
        self.assertEqual(after["passenger_gap"], 0)
        self.assertEqual(self.report(1800)["replay"]["expected_requests"], 2)
        self.assertEqual(self.report(1800.2)["replay"]["expected_requests"], 3)

    def test_reports_real_input_gaps_and_hourly_counts(self):
        report = self.report(1801, {"generated_requests": 2, "generated_passengers": 3})
        self.assertEqual(report["replay"]["request_gap"], -1)
        self.assertEqual(report["replay"]["passenger_gap"], -3)
        self.assertEqual(report["replay"]["source_request_gap"], 0)
        first, second = report["replay"]["hourly"]
        self.assertEqual((first["hour"], first["planned_requests"], first["planned_passengers"]), (6, 2, 3))
        self.assertEqual((second["hour"], second["planned_requests"]), (7, 1))

    def test_unknown_boundary_reports_range_without_hiding_outside_errors(self):
        self.metadata.pop("injection_boundary_policy")
        for requests, passengers in ((1, 2), (2, 3)):
            report = self.report(.4, {"generated_requests": requests, "generated_passengers": passengers})
            replay = report["replay"]
            self.assertIsNone(replay["expected_requests"])
            self.assertEqual((replay["expected_requests_min"], replay["expected_requests_max"]), (1, 2))
            self.assertEqual((replay["expected_passengers_min"], replay["expected_passengers_max"]), (2, 3))
            self.assertEqual((replay["request_gap"], replay["passenger_gap"]), (0, 0))
            self.assertEqual(replay["boundary_status"], "ambiguous")
            measure = next(row for row in report["measures"] if row["key"] == "injected_requests")
            self.assertIsNone(measure["observed"])
            self.assertEqual(measure["gap"], 0)
            self.assertIn("Expected 1–2 requests", measure["note"])
        outside = self.report(.4, {"generated_requests": 3, "generated_passengers": 5})["replay"]
        self.assertEqual((outside["request_gap"], outside["passenger_gap"]), (1, 2))
        missing = self.report(.4, {"generated_requests": 0})["replay"]
        self.assertEqual(missing["request_gap"], -1)
        self.assertIsNone(missing["passenger_gap"])

    def test_inclusive_policy_counts_current_tick_and_keeps_fractional_roundup(self):
        self.metadata["injection_boundary_policy"] = "inclusive"
        self.assertEqual(self.report(0)["replay"]["expected_requests"], 1)
        self.assertEqual(self.report(.21)["replay"]["expected_requests"], 1)
        current = self.report(.4, {"generated_requests": 2, "generated_passengers": 3})["replay"]
        self.assertEqual((current["expected_requests"], current["expected_passengers"]), (2, 3))
        self.assertEqual(current["request_gap"], 0)
        self.assertEqual(current["hourly"][0]["due_requests"], 2)

    def test_unknown_policy_is_exact_away_from_event_boundaries_and_with_no_events(self):
        self.metadata.pop("injection_boundary_policy")
        after = self.report(.6, {"generated_requests": 1})["replay"]
        self.assertEqual((after["expected_requests_min"], after["expected_requests_max"]), (2, 2))
        self.assertEqual((after["expected_requests"], after["request_gap"], after["boundary_status"]), (2, -1, "exact"))
        self.demand["events"] = []
        empty = self.report(0, {"generated_requests": 0, "generated_passengers": 0})["replay"]
        self.assertEqual((empty["expected_requests"], empty["expected_passengers"], empty["request_gap"]), (0, 0, 0))
        json.dumps(empty, allow_nan=False)

    def test_horizon_excludes_exact_and_rounded_up_horizon_ticks_under_all_policies(self):
        self.metadata["duration_seconds"] = 1
        self.demand["events"] = [{"time_seconds": .8, "passengers": 2},
                                  {"time_seconds": .81, "passengers": 3},
                                  {"time_seconds": 1, "passengers": 4}]
        for policy in ("exclusive", "inclusive", "unknown"):
            self.metadata["injection_boundary_policy"] = policy
            report = self.report(1, {"generated_requests": 1, "generated_passengers": 2},
                                 [{"seconds": 1, "generated_requests": 1}])
            self.assertEqual(report["replay"]["expected_requests"], 1)
            self.assertEqual(report["replay"]["expected_passengers"], 2)
            self.assertEqual(report["replay"]["request_gap"], 0)
            self.assertEqual(report["history_checks"][0]["expected_requests"], 1)

    def test_unknown_history_and_calendar_buckets_keep_boundary_uncertainty(self):
        self.metadata.pop("injection_boundary_policy")
        report = self.report(1800, {"generated_requests": 3, "generated_passengers": 6},
                             [{"seconds": .4, "generated_requests": 2},
                              {"seconds": .6, "generated_requests": 2},
                              {"seconds": 1800, "generated_requests": 3}])
        self.assertEqual([row["request_gap"] for row in report["history_checks"]], [0, 0, 0])
        self.assertEqual([row["expected_requests"] for row in report["history_checks"]], [None, 2, None])
        last = report["replay"]["hourly"][-1]
        self.assertIsNone(last["due_requests"])
        self.assertEqual((last["due_requests_min"], last["due_requests_max"]), (0, 1))
        day = report["replay"]["daily"][0]
        self.assertIsNone(day["due_requests"])
        self.assertEqual((day["due_requests_min"], day["due_requests_max"]), (2, 3))

    def test_importer_clock_hours_preserve_retained_and_raw_source_counts(self):
        # Exact shape returned by load_baseline: requests are retained/mapped;
        # source_requests include records subsequently excluded by road mapping.
        self.metadata["observed"]["hourly_requests"] = [
            {"hour": "06:00", "requests": 2, "source_requests": 5},
            {"hour": "07:00", "requests": 1, "source_requests": 4},
            {"hour": "08:00", "requests": 0, "source_requests": 2},
        ]
        hourly = self.report(1801)["replay"]["hourly"]
        self.assertEqual([row["hour"] for row in hourly], [6, 7, 8])
        self.assertEqual([row["source_requests"] for row in hourly], [2, 1, 0])
        self.assertEqual([row["raw_source_requests"] for row in hourly], [5, 4, 2])
        self.assertEqual([row["planned_requests"] for row in hourly], [2, 1, 0])
        self.assertEqual([row["due_requests"] for row in hourly], [2, 1, 0])

    def test_missing_outcomes_are_null_and_pending_wait_is_not_completed_wait(self):
        report = self.report(10, {"mean_pending_wait_seconds": 600,
                                  "generated_taxi_passengers": 3, "completed_taxi_passengers": None})
        measures = {row["key"]: row for row in report["measures"]}
        self.assertIsNone(measures["completed_trip_wait_minutes"]["simulated"])
        self.assertIsNone(measures["completed_taxi_percent"]["simulated"])
        self.assertIsNone(measures["completed_trip_wait_minutes"]["observed"])
        self.assertEqual(report["reference"]["completed_trip_wait_minutes"]["mean"], 15.46)
        json.dumps(report, allow_nan=False)

    def test_live_completion_uses_only_taxi_passenger_denominator(self):
        report = self.report(2000, {"generated_passengers": 6, "generated_taxi_passengers": 3,
                                    "completed_taxi_passengers": 1, "completed_passengers": 4})
        measures = {row["key"]: row for row in report["measures"]}
        self.assertAlmostEqual(measures["completed_taxi_percent"]["simulated"], 100 / 3)
        self.assertIsNone(measures["completed_taxi_percent"]["gap"])

    def test_modified_and_uniform_inputs_do_not_claim_source_comparison(self):
        self.metadata["baseline_modified"] = True
        report = self.report(1)
        self.assertFalse(report["source_comparison_available"])
        self.assertIsNone(report["replay"]["source_request_gap"])
        self.assertIsNone(report["measures"][0]["gap"])
        self.demand = {"mode": "uniform"}
        report = self.report(1, {"generated_requests": 500})
        self.assertEqual(report["status"], "unavailable")
        self.assertIsNone(report["replay"]["request_gap"])

    def test_history_checks_cumulative_injections_without_inventing_hourly_outcomes(self):
        history = [{"seconds": 0.4, "generated_requests": 1},
                   {"seconds": 0.6, "metrics": {"generated_requests": 1}}]
        before = copy.deepcopy((self.metadata, self.demand, history))
        report = self.report(.6, history=history)
        self.assertEqual([row["request_gap"] for row in report["history_checks"]], [0, -1])
        self.assertEqual(before, (self.metadata, self.demand, history))

    def test_full_week_retains_dates_and_separates_missing_weekend_from_zero_hours(self):
        self.metadata.update(service_date="2023-06-05", start_time="00:00", duration_seconds=7 * 86400)
        hourly, daily = [], []
        for index in range(7):
            day = (date(2023, 6, 5) + timedelta(days=index)).isoformat()
            coverage = "observed_records" if index < 5 else "no_source_rows"
            count = 1 if index in (0, 1) else 0
            daily.append({"date": day, "requests": count, "source_requests": count, "coverage": coverage})
            for hour in range(24):
                requests = count if hour == 8 else 0
                hourly.append({"date": day, "hour": f"{hour:02d}:00", "requests": requests,
                               "source_requests": requests, "coverage": coverage})
        self.metadata["observed"] = {"requests": 2, "passengers": 2, "hourly_requests": hourly, "daily_requests": daily}
        self.demand = {"mode": "events", "events": [{"time_seconds": 8 * 3600, "passengers": 1},
                                                    {"time_seconds": 32 * 3600, "passengers": 1}]}
        report = self.report(32 * 3600)
        rows, days = report["replay"]["hourly"], report["replay"]["daily"]
        self.assertEqual(len(rows), 168)
        self.assertEqual(len(days), 7)
        self.assertEqual((rows[8]["date"], rows[8]["hour"]), ("2023-06-05", 8))
        self.assertEqual((rows[32]["date"], rows[32]["hour"]), ("2023-06-06", 8))
        self.assertEqual(rows[32]["hour_label"], "2023-06-06 08:00")
        self.assertEqual(rows[8]["planned_requests"], rows[32]["planned_requests"])
        self.assertEqual((rows[8]["due_requests"], rows[32]["due_requests"]), (1, 0))
        self.assertEqual(rows[9]["source_requests"], 0)  # Observed hour with no rows.
        self.assertIsNone(rows[120]["source_requests"])  # Entire Saturday unobserved.
        self.assertEqual(rows[120]["raw_source_requests"], 0)
        self.assertEqual(rows[120]["planned_requests"], 0)
        self.assertEqual(days[5]["weekday"], "Saturday")
        self.assertEqual(days[6]["weekday"], "Sunday")
        self.assertEqual(days[0]["source_requests"], 1)
        self.assertIsNone(days[5]["source_requests"])
        self.assertEqual(days[5]["retained_source_requests"], 0)
        self.assertTrue(any("zero real demand" in note for note in report["limitations"]))

    def test_legacy_gtfs_hours_over_24_roll_into_next_calendar_date(self):
        self.metadata.update(service_date="2023-06-09", start_time="23:30", duration_seconds=3600)
        self.metadata["observed"]["hourly_requests"] = [{"hour": "23:00", "requests": 1},
                                                         {"hour": "24:00", "requests": 1}]
        self.demand = {"mode": "events", "events": [{"time_seconds": 0}, {"time_seconds": 1800}]}
        report = self.report(1800)
        first, second = report["replay"]["hourly"]
        self.assertEqual((first["date"], first["hour"], first["service_hour"]), ("2023-06-09", 23, 23))
        self.assertEqual((second["date"], second["hour"], second["service_hour"]), ("2023-06-10", 0, 24))
        self.assertEqual((first["due_requests"], second["due_requests"]), (1, 0))
        self.assertEqual(len(report["replay"]["daily"]), 2)

    def test_missing_hourly_observations_are_not_filled_with_source_zero(self):
        self.metadata.update(start_time="06:00", duration_seconds=3 * 3600)
        self.metadata["observed"]["hourly_requests"] = [{"hour": 6, "requests": 0}, {"hour": 8}]
        self.demand = {"mode": "events", "events": []}
        rows = self.report(3600)["replay"]["hourly"]
        self.assertEqual(rows[0]["source_requests"], 0)
        self.assertIsNone(rows[1]["source_requests"])
        self.assertIsNone(rows[2]["source_requests"])
        self.assertEqual([row["planned_requests"] for row in rows], [0, 0, 0])
        self.demand = {"mode": "uniform"}
        self.assertTrue(all(row["planned_requests"] is None for row in self.report(3600)["replay"]["hourly"]))

    def test_enriched_completed_trip_evidence_stays_observed_only_and_lateness_is_not_wait(self):
        self.metadata["observed"]["calibration"] = {
            "in_vehicle_minutes": {"n": 3, "mean": 12.5, "median": 10},
            "detour_ratio": {"n": 2, "mean": 1.3, "median": 1.2},
            "pickup_lateness_minutes": {"n": 3, "mean": -2.5, "median": -3},
        }
        report = self.report(1, {"mean_pending_wait_seconds": 99})
        measures = {row["key"]: row for row in report["measures"]}
        self.assertEqual(measures["completed_trip_in_vehicle_minutes"]["observed"], 12.5)
        self.assertEqual(measures["completed_trip_in_vehicle_minutes"]["status"], "reference_only")
        self.assertIsNone(measures["completed_trip_in_vehicle_minutes"]["simulated"])
        self.assertIsNone(measures["completed_trip_detour_ratio"]["gap"])
        self.assertEqual(measures["pickup_lateness_minutes"]["observed"], -2.5)
        self.assertIsNone(measures["completed_trip_wait_minutes"]["observed"])
        self.assertEqual(report["observed_statistics"]["in_vehicle_minutes"]["n"], 3)
        self.assertEqual(report["observed_statistics"]["in_vehicle_minutes"]["median"], 10)
        self.assertIn("statistics describe completed requests only", measures["completed_taxi_passengers"]["note"])
        json.dumps(report, allow_nan=False)

    def test_ingredient_report_does_not_override_separate_calibration_status(self):
        for model in ({}, {"kind": "annual_empirical"}):
            self.metadata["demand_model"] = model
            report = self.report(1)
            limits = " ".join(report["limitations"])
            self.assertIn("This report supplies source statistics and demand-injection diagnostics only", limits)
            self.assertIn("pass/fail evidence are provided separately", limits)
            self.assertNotIn("are not calibrated", limits)
            self.assertNotIn("no demand model or dispatcher has been fitted", limits)
            self.assertNotIn("supplies no separate unmet-demand cohort", report["reference"]["note"])

    def test_week_history_does_not_wrap_event_counts_at_midnight(self):
        self.metadata.update(start_time="00:00", duration_seconds=7 * 86400)
        self.demand = {"mode": "events", "events": [{"time_seconds": 0}, {"time_seconds": 86400},
                                                    {"time_seconds": 6 * 86400 + .21}]}
        history = [{"seconds": 86400, "generated_requests": 1},
                   {"seconds": 6 * 86400 + .4, "generated_requests": 2},
                   {"seconds": 7 * 86400, "generated_requests": 3}]
        checks = self.report(7 * 86400, history=history)["history_checks"]
        self.assertEqual([row["expected_requests"] for row in checks], [1, 2, 3])
        self.assertEqual([row["request_gap"] for row in checks], [0, 0, 0])

    def test_weekly_source_keeps_passengers_and_status_filters_distinct_from_requests(self):
        self.metadata.update(service_date="2023-06-05", start_time="00:00", duration_seconds=86400)
        self.metadata["observed"] = {
            "hourly_requests": [{"date": "2023-06-05", "hour": "08:00", "requests": 2,
                                 "passengers": 3, "source_requests": 4, "coverage": "records_present"}],
            "daily_requests": [{"date": "2023-06-05", "requests": 2, "passengers": 3,
                                "source_requests": 4, "source_rows": 10, "coverage": "records_present"}]}
        report = self.report(0)
        hour, day = report["replay"]["hourly"][8], report["replay"]["daily"][0]
        self.assertEqual((hour["source_requests"], hour["source_passengers"]), (2, 3))
        self.assertEqual((day["source_requests"], day["source_passengers"]), (2, 3))
        self.assertEqual((day["raw_source_requests"], day["raw_source_rows"]), (4, 10))


if __name__ == "__main__":
    unittest.main()
