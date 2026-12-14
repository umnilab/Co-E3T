import json
import math
from collections import Counter
from copy import deepcopy
from datetime import date, timedelta
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from demo.transit_dashboard.annual_demand import GENERATOR_VERSION, load_annual_model, generate_annual_demand


class AnnualDemandTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "annual.json"
        self.source = {
            "schema_version": 1, "bin_seconds": 900,
            "locations": [[0, 0], [1, 1], [50, 50]],
            "atoms": [[0, 1, 20, 1, 6], [1, 0, 60, 3, 3], [0, 2, 40, 1, 2],
                      [0, 1, 50, 7, 1], [0, 0, 10, 1, 1]],
            "days": [{"date": "2022-07-01", "source_rows": 8},
                     {"date": "2022-07-02", "source_rows": 8},
                     {"date": "2022-07-03", "source_rows": 1},
                     {"date": "2022-07-04", "source_rows": 0}],
            "day_atoms": [[[0, 4], [1, 1], [2, 2]], [[0, 2], [1, 2], [3, 1], [4, 1]], [], []],
            "training_day_indices": [0, 1, 2],
            "source": {"date_start": "2022-07-01", "date_end": "2023-06-30"},
        }
        self.write_source()

    def write_source(self):
        self.path.write_text(json.dumps(self.source), encoding="utf-8")

    @staticmethod
    def mapper(lon, lat):
        if lon == 50:
            raise ValueError("outside map")
        return {"road_id": "a" if lon == 0 else "b", "x": lon * 100,
                "y": lat * 100, "snap_distance_m": 2}

    def load(self):
        return load_annual_model(self.path, self.mapper)

    def test_mapping_capacity_and_observed_day_denominator(self):
        prepared = self.load()
        audit = prepared["audit"]
        self.assertEqual(audit["retained_requests"], 9)
        self.assertEqual(audit["retained_passengers"], 15)
        self.assertEqual(audit["training_day_count"], 3)
        self.assertEqual(audit["missing_source_day_count"], 1)
        self.assertEqual(audit["empirical_mean_requests_per_day"], 3)
        self.assertEqual([row["requests"] for row in audit["daily_training_counts"]], [5, 4, 0])
        self.assertAlmostEqual(audit["pooled_observed_daily_cv"], math.sqrt(14 / 3) / 3)
        self.assertAlmostEqual(audit["empirical_daily_cv"], math.sqrt(8 / 3) / 3)
        self.assertEqual(audit["filters"]["excluded_party_over_capacity"], 1)
        self.assertEqual(audit["filters"]["excluded_unmapped_or_invalid_od"], 2)
        self.assertEqual(audit["filters"]["excluded_same_zone"], 1)
        self.assertEqual(len(prepared["stops"]), 2)

    def test_seeded_daily_volume_preserves_weekday_means_and_joint_correlation(self):
        model = self.load()["model"]
        args = dict(service_date="2023-06-05", start_time="00:00:00", duration_seconds=7 * 86400,
                    mean_requests_per_day=9, daily_cv=0, seed=42)
        generated = generate_annual_demand(model, **args)
        self.assertEqual(generated, generate_annual_demand(model, **args))
        self.assertEqual([d["requests"] for d in generated["demand_model"]["daily_counts"]], [9, 9, 9, 9, 15, 12, 0])
        self.assertEqual(len(generated["demand"]["events"]), 63)
        permitted = {(atom["origin"], atom["destination"], atom["passengers"], atom["time_bin"])
                     for atom in model["atoms"]}
        for event in generated["demand"]["events"]:
            key = (event["origin"], event["destination"], event["passengers"],
                   int(event["time_seconds"] % 86400) // 900)
            self.assertIn(key, permitted)
        self.assertNotEqual(generated["demand"]["events"],
                            generate_annual_demand(model, **{**args, "seed": 43})["demand"]["events"])

    def test_variability_changes_daily_volume_and_zero_mean_is_empty(self):
        model = self.load()["model"]
        args = dict(service_date="2023-06-05", start_time="00:00:00", duration_seconds=7 * 86400, seed=42)
        variable = generate_annual_demand(model, **args, mean_requests_per_day=30, daily_cv=0.5)
        self.assertGreater(len({d["requests"] for d in variable["demand_model"]["daily_counts"]}), 1)
        empty = generate_annual_demand(model, **args, mean_requests_per_day=0, daily_cv=3)
        self.assertEqual(empty["demand"]["events"], [])

    def test_partial_day_respects_half_open_window(self):
        model = self.load()["model"]
        full = generate_annual_demand(model, service_date="2023-06-05", start_time="00:00:00",
                                      duration_seconds=86400, mean_requests_per_day=100, daily_cv=0, seed=8)
        partial = generate_annual_demand(model, service_date="2023-06-05", start_time="05:00:00",
                                         duration_seconds=900, mean_requests_per_day=100, daily_cv=0, seed=8)
        expected = [{**e, "time_seconds": e["time_seconds"] - 18000} for e in full["demand"]["events"]
                    if 18000 <= e["time_seconds"] < 18900]
        self.assertEqual(partial["demand"]["events"], expected)

    def test_bad_parameters_and_inconsistent_source_counts_are_rejected(self):
        model = self.load()["model"]
        args = dict(service_date="2023-06-05", start_time="00:00:00", duration_seconds=86400)
        for key, value in [("mean_requests_per_day", -1), ("mean_requests_per_day", 5001),
                           ("daily_cv", 4), ("daily_cv", float("nan")), ("seed", True)]:
            with self.assertRaises(ValueError):
                generate_annual_demand(model, **args, **{key: value})
        self.source["day_atoms"][0][0][1] += 1
        self.write_source()
        with self.assertRaisesRegex(ValueError, "do not reconcile"):
            self.load()

    def complete_week_model(self, varying=True):
        """Two source-present observations per weekday, with distinct trips."""
        source = {**self.source, "atoms": [], "days": [], "day_atoms": [], "training_day_indices": []}
        for weekday in range(7):
            counts = [weekday + 1, 3 * (weekday + 1)] if varying else [2 * (weekday + 1)] * 2
            source["atoms"].append([weekday % 2, 1 - weekday % 2, 8 * (weekday + 1), 1 + weekday % 3, sum(counts)])
            for week, count in enumerate(counts):
                service_date = date(2022, 7, 4) + timedelta(days=weekday + 7 * week)
                source["days"].append({"date": service_date.isoformat(), "source_rows": count})
                source["day_atoms"].append([[weekday, count]])
                source["training_day_indices"].append(len(source["days"]) - 1)
        self.source = source
        self.write_source()
        return self.load()["model"]

    def test_weekday_variance_excludes_between_weekday_mean_differences(self):
        model = self.complete_week_model()
        self.assertEqual(model["default_params"]["mean_requests_per_day"], 8)
        self.assertAlmostEqual(model["default_params"]["daily_cv"], math.sqrt(20) / 8)
        self.assertEqual(model["audit"]["pooled_observed_std_requests_per_day"], 6)
        generated = generate_annual_demand(model, service_date="2023-06-05", start_time="00:00",
                                            duration_seconds=7 * 86400)
        self.assertEqual(generated["demand_model"]["generator_version"], GENERATOR_VERSION)
        for weekday, profile in enumerate(generated["demand_model"]["weekday_profiles"]):
            self.assertEqual(profile["weekday"], weekday)
            self.assertEqual(profile["training_day_count"], 2)
            self.assertEqual(profile["effective_mean_requests_per_day"], 2 * (weekday + 1))
            self.assertAlmostEqual(profile["effective_std_requests_per_day"], weekday + 1)
            self.assertAlmostEqual(profile["effective_daily_cv"], 0.5)

    def test_each_weekday_samples_only_its_own_joint_od_time_party_atoms(self):
        model = self.complete_week_model()
        generated = generate_annual_demand(model, service_date="2023-06-05", start_time="00:00",
                                            duration_seconds=7 * 86400, daily_cv=0)
        self.assertEqual([d["requests"] for d in generated["demand_model"]["daily_counts"]], list(range(2, 15, 2)))
        for event in generated["demand"]["events"]:
            weekday = int(event["time_seconds"] // 86400)
            atom = model["atoms"][weekday]
            self.assertEqual((event["origin"], event["destination"], event["passengers"]),
                             (atom["origin"], atom["destination"], atom["passengers"]))
            self.assertEqual(int(event["time_seconds"] % 86400) // 900, atom["time_bin"])

    def test_observed_zero_weekday_differs_from_missing_weekday_fallback(self):
        model = self.load()["model"]
        monday, sunday = model["weekday_profiles"][0], model["weekday_profiles"][6]
        self.assertEqual(monday["training_day_count"], 0)
        self.assertEqual(monday["missing_source_day_count"], 1)
        self.assertEqual(monday["profile_basis"], "pooled_fallback_no_observed_days")
        self.assertEqual(monday["empirical_mean_requests_per_day"], 3)
        self.assertEqual(sunday["training_day_count"], 1)
        self.assertEqual(sunday["profile_basis"], "weekday_observed")
        self.assertEqual(sunday["empirical_mean_requests_per_day"], 0)
        self.assertEqual(sunday["atom_indices"], [])
        self.assertTrue(monday["warnings"] and sunday["warnings"])

    def test_mean_multiplier_and_cv_controls_have_equal_weekday_normalization(self):
        model = self.complete_week_model()
        generated = generate_annual_demand(model, service_date="2023-06-05", start_time="00:00",
            duration_seconds=86400, mean_requests_per_day=16, multiplier=1.5, daily_cv=0.7)
        profiles = generated["demand_model"]["weekday_profiles"]
        means = [p["effective_mean_requests_per_day"] for p in profiles]
        stds = [p["effective_std_requests_per_day"] for p in profiles]
        self.assertEqual(sum(means) / 7, 24)
        self.assertAlmostEqual(math.sqrt(sum(s * s for s in stds) / 7) / 24, 0.7)
        self.assertEqual(means, list(range(6, 43, 6)))
        for weekday, std in enumerate(stds):
            self.assertAlmostEqual(std / (weekday + 1), stds[0])

    def test_zero_empirical_residual_variance_accepts_explicit_positive_cv(self):
        model = self.complete_week_model(varying=False)
        self.assertEqual(model["default_params"]["daily_cv"], 0)
        generated = generate_annual_demand(model, service_date="2023-06-05", start_time="00:00",
                                            duration_seconds=7 * 86400, daily_cv=0.3)
        profiles = generated["demand_model"]["weekday_profiles"]
        residual = math.sqrt(sum(p["effective_std_requests_per_day"] ** 2 for p in profiles) / 7)
        self.assertAlmostEqual(residual / 8, 0.3)
        self.assertTrue(any("variance is zero" in warning for warning in generated["demand_model"]["warnings"]))

    def test_volume_and_trip_streams_are_monotone_under_multiplier_and_date_stable(self):
        model = self.complete_week_model()
        args = dict(service_date="2023-06-05", start_time="00:00", duration_seconds=7 * 86400,
                    mean_requests_per_day=100, daily_cv=0.4, seed=17)
        lower = generate_annual_demand(model, **args, multiplier=0.7)
        higher = generate_annual_demand(model, **args, multiplier=1.4)
        for low_day, high_day in zip(lower["demand_model"]["daily_counts"], higher["demand_model"]["daily_counts"]):
            self.assertLessEqual(low_day["requests"], high_day["requests"])
        def event_multiset(events):
            return Counter(tuple(event[key] for key in ("time_seconds", "origin", "destination", "passengers")) for event in events)
        self.assertFalse(event_multiset(lower["demand"]["events"]) - event_multiset(higher["demand"]["events"]))
        later = generate_annual_demand(model, **{**args, "service_date": "2023-06-07", "duration_seconds": 86400}, multiplier=0.7)
        expected = [{**event, "time_seconds": event["time_seconds"] - 2 * 86400}
                    for event in lower["demand"]["events"] if 2 * 86400 <= event["time_seconds"] < 3 * 86400]
        self.assertEqual(later["demand"]["events"], expected)

    def test_atom_reconciliation_rejects_redistribution_with_same_total(self):
        self.source["day_atoms"][0][0][1] -= 1
        self.source["day_atoms"][0][1][1] += 1
        self.write_source()
        with self.assertRaisesRegex(ValueError, "do not reconcile"):
            self.load()

    def test_legacy_in_memory_model_reports_pooled_fallback(self):
        model = deepcopy(self.load()["model"])
        del model["weekday_profiles"]
        generated = generate_annual_demand(model, service_date="2023-06-05", start_time="00:00",
                                            duration_seconds=7 * 86400, mean_requests_per_day=10, daily_cv=0)
        self.assertEqual([d["requests"] for d in generated["demand_model"]["daily_counts"]], [10] * 7)
        self.assertTrue(all(p["profile_basis"] == "legacy_pooled_fallback" for p in generated["demand_model"]["weekday_profiles"]))

    def test_runtime_definitions_distinguish_original_pooled_preparation(self):
        self.source["definitions"] = {"generation": "A pooled annual joint profile can generate every simulation day."}
        self.source["limitations"] = ["Weekends are sparse; generating all simulation days from a pooled profile is an explicit modeling assumption."]
        self.write_source()
        audit = self.load()["audit"]
        self.assertEqual(audit["source_preparation"]["definitions"], self.source["definitions"])
        self.assertEqual(audit["source_preparation"]["limitations"], self.source["limitations"])
        self.assertIn("Weekday-conditioned", audit["definitions"]["generation"])
        self.assertFalse(any("generating all simulation days from a pooled profile" in item for item in audit["limitations"]))

    def test_extreme_random_tail_is_rejected_before_allocating_event_list(self):
        model = self.load()["model"]
        with patch("demo.transit_dashboard.annual_demand.random.Random.lognormvariate", return_value=200001):
            with self.assertRaisesRegex(ValueError, "exceeds 200,000"):
                generate_annual_demand(model, service_date="2023-06-05", start_time="00:00:00",
                                       duration_seconds=86400, mean_requests_per_day=100, daily_cv=1)


if __name__ == "__main__":
    unittest.main()
