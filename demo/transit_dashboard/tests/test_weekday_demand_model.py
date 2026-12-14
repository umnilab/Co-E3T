from datetime import date, timedelta
import json
import math
from pathlib import Path
import tempfile
import unittest

from demo.transit_dashboard.annual_demand import load_annual_model, generate_annual_demand


class WeekdayStudyDemandTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "demand.json"
        self.source = {"schema_version": 1, "bin_seconds": 900,
                       "locations": [[0, 0], [1, 1]], "source": {},
                       "atoms": [[wd % 2, 1 - wd % 2, 8 * (wd + 1), 1 + wd % 3, 4 * (wd + 1)] for wd in range(5)],
                       "days": [], "day_atoms": [], "training_day_indices": []}
        for offset in range(14):
            day = date(2022, 7, 4) + timedelta(days=offset)
            wd = day.weekday()
            count = (wd + 1) * (1 if offset < 7 else 3) if wd < 5 else 0
            self.source["days"].append({"date": day.isoformat(), "source_rows": count})
            self.source["day_atoms"].append([[wd, count]] if count else [])
            if count:
                self.source["training_day_indices"].append(offset)

    def load(self, weekday_only):
        self.source["source"]["weekday_only"] = weekday_only
        self.path.write_text(json.dumps(self.source), encoding="utf-8")
        def mapper(lon, lat):
            return {"road_id": str(lon), "x": lon * 100, "y": lat * 100, "snap_distance_m": 0}
        return load_annual_model(self.path, mapper)["model"]

    def generate(self, model, days=7, **kwargs):
        return generate_annual_demand(model, service_date="2025-02-17", start_time="00:00:00",
                                      duration_seconds=days * 86400, **kwargs)

    def test_mean_and_cv_normalize_only_over_five_active_days(self):
        model = self.load(True)
        self.assertEqual(model["default_params"]["mean_requests_per_day"], 6)
        self.assertAlmostEqual(model["default_params"]["daily_cv"], math.sqrt(11) / 6)
        self.assertEqual(model["audit"]["active_calendar_day_count"], 10)
        self.assertEqual(model["audit"]["excluded_calendar_day_count"], 4)
        self.assertEqual(model["audit"]["missing_source_day_count"], 0)
        generated = self.generate(model, mean_requests_per_day=30, multiplier=1.5, daily_cv=.4)
        profiles = generated["demand_model"]["weekday_profiles"]
        means = [p["effective_mean_requests_per_day"] for p in profiles[:5]]
        stds = [p["effective_std_requests_per_day"] for p in profiles[:5]]
        self.assertAlmostEqual(sum(means) / 5, 45)
        self.assertAlmostEqual(math.sqrt(sum(s * s for s in stds) / 5) / 45, .4)
        self.assertEqual([p["effective_mean_requests_per_day"] for p in profiles[5:]], [0, 0])

    def test_weekends_are_intentionally_excluded_not_missing_or_fallback(self):
        model = self.load(True)
        generated = self.generate(model, mean_requests_per_day=100, daily_cv=3, seed=4)
        settings = generated["demand_model"]
        self.assertTrue(settings["weekday_only"])
        self.assertEqual(settings["active_weekdays"], list(range(5)))
        self.assertEqual([d["requests"] for d in settings["daily_counts"][-2:]], [0, 0])
        for profile in settings["weekday_profiles"][-2:]:
            self.assertFalse(profile["active"])
            self.assertEqual(profile["profile_basis"], "excluded_by_study_design")
            self.assertEqual(profile["missing_source_day_count"], 0)
            self.assertEqual(profile["excluded_calendar_day_count"], 2)
            self.assertEqual(profile["warnings"], [])
        self.assertTrue(all(event["time_seconds"] < 5 * 86400 for event in generated["demand"]["events"]))
        self.assertIn("five Monday-Friday", settings["variability_definition"])

    def test_default_weekday_event_streams_equal_previous_pooled_weekend_model(self):
        ordinary = self.load(False)
        weekday = self.load(True)
        for seed in (7, 17, 42, 43):
            with self.subTest(seed=seed):
                self.assertEqual(self.generate(ordinary, days=5, seed=seed)["demand"]["events"],
                                 self.generate(weekday, days=5, seed=seed)["demand"]["events"])

    def test_ordinary_model_retains_weekend_fallback(self):
        model = self.load(False)
        generated = self.generate(model, daily_cv=0)
        self.assertFalse(generated["demand_model"]["weekday_only"])
        self.assertEqual(generated["demand_model"]["active_weekdays"], list(range(7)))
        self.assertEqual([d["requests"] for d in generated["demand_model"]["daily_counts"][-2:]], [6, 6])
        self.assertTrue(all(p["profile_basis"] == "pooled_fallback_no_observed_days" for p in model["weekday_profiles"][-2:]))

    def test_flag_cannot_silently_discard_recorded_weekend_training(self):
        self.source["days"][5]["source_rows"] = 1
        self.source["training_day_indices"].append(5)
        with self.assertRaisesRegex(ValueError, "cannot contain observed weekend"):
            self.load(True)


if __name__ == "__main__":
    unittest.main()
