import copy
from datetime import date, timedelta
import json
import math
from pathlib import Path
import tempfile
import unittest

from demo.transit_dashboard.demand_forecast import build_demand_forecast, main


def history(days=365, *, weekday_only=True, counts=None):
    first = date(2022, 7, 1)
    active = list(range(5 if weekday_only else 7))
    rows = []
    for offset in range(days):
        day = first + timedelta(days=offset)
        if day.weekday() in active:
            count = counts(offset, day.weekday()) if counts else 100 + day.weekday() * 10 + offset // 5
            rows.append({"date": day.isoformat(), "requests": count})
    return {"audit": {"daily_training_counts": rows,
                      "source": {"date_start": first.isoformat(),
                                 "date_end": (first + timedelta(days=days - 1)).isoformat()}},
            "active_weekdays": active}


class DemandForecastTests(unittest.TestCase):
    def test_full_year_forecast_and_strict_chronological_holdout(self):
        report = build_demand_forecast(history())
        self.assertEqual(report["forecast_start"], "2023-07-01")
        self.assertEqual(report["training"]["observed_days"], 261)
        self.assertEqual(report["training"]["missing_active_days"], 0)
        self.assertEqual(report["training"]["excluded_calendar_days"], 104)
        self.assertEqual(report["validation"]["start_date"], "2023-06-03")
        self.assertEqual(report["validation"]["end_date"], "2023-06-30")
        self.assertEqual(report["validation"]["training"]["last_observed_date"], "2023-06-02")
        self.assertEqual(report["validation"]["training"]["observed_days"], 241)
        self.assertEqual(report["validation"]["observed_days"], 20)
        self.assertTrue(any("full requested history" in warning for warning in report["warnings"]))
        metrics = report["validation"]["metrics"]
        self.assertLess(metrics["model"]["mae"], metrics["baseline"]["mae"])
        self.assertEqual(report["model"]["features"], ["weekday", "linear_trend", "annual_seasonality"])
        self.assertEqual(len(report["model"]["coefficients"]), len(report["model"]["coefficient_names"]))
        json.dumps(report, allow_nan=False)

    def test_predictions_never_use_source_rows_after_requested_cutoff(self):
        source = history(420)
        original = build_demand_forecast(source, forecast_start="2023-06-01")
        changed = copy.deepcopy(source)
        for row in changed["audit"]["daily_training_counts"]:
            if row["date"] >= "2023-06-01":
                row["requests"] = 10000000
        result = build_demand_forecast(changed, forecast_start="2023-06-01")
        self.assertEqual(result["forecast"], original["forecast"])
        self.assertEqual(result["model"]["coefficients"], original["model"]["coefficients"])
        self.assertEqual(result["validation"], original["validation"])

    def test_holdout_actual_values_do_not_affect_holdout_predictions(self):
        source = history()
        original = build_demand_forecast(source)
        for row in source["audit"]["daily_training_counts"]:
            if row["date"] >= "2023-06-03":
                row["requests"] *= 10
        result = build_demand_forecast(source)
        for before, after in zip(original["validation"]["predictions"], result["validation"]["predictions"]):
            self.assertEqual(before["predicted_requests"], after["predicted_requests"])
            self.assertEqual(before["baseline_requests"], after["baseline_requests"])
            self.assertEqual(before["baselines"], after["baselines"])
        self.assertNotEqual(original["validation"]["metrics"], result["validation"]["metrics"])

    def test_missing_dates_excluded_observed_zero_preserved_and_weekends_inactive(self):
        source = history()
        rows = source["audit"]["daily_training_counts"]
        rows[0]["requests"] = 0
        del rows[1]
        report = build_demand_forecast(source)
        self.assertEqual(report["training"]["observed_days"], 260)
        self.assertEqual(report["training"]["first_observed_date"], "2022-07-01")
        self.assertEqual(report["training"]["missing_active_days"], 1)
        for row in report["forecast"][:2]:
            self.assertFalse(row["active"])
            self.assertEqual(row["predicted_requests"], 0)
            self.assertEqual(row["baseline_requests"], 0)

    def test_training_window_drops_older_observations(self):
        source = history(700)
        original = build_demand_forecast(source, history_days=90)
        for row in source["audit"]["daily_training_counts"]:
            if row["date"] < original["training"]["window_start"]:
                row["requests"] = 900000
        changed = build_demand_forecast(source, history_days=90)
        self.assertEqual(changed["forecast"], original["forecast"])
        self.assertNotIn("annual_seasonality", changed["model"]["features"])

    def test_all_baselines_use_training_only_and_repeat_through_fixed_horizon(self):
        source = history()
        report = build_demand_forecast(source)
        cutoff = report["validation"]["start_date"]
        training = [row for row in source["audit"]["daily_training_counts"] if row["date"] < cutoff]
        pooled = sum(row["requests"] for row in training) / len(training)
        for prediction in report["validation"]["predictions"]:
            weekday = date.fromisoformat(prediction["date"]).weekday()
            same_weekday = [row["requests"] for row in training if date.fromisoformat(row["date"]).weekday() == weekday]
            expected = {"historical_mean": pooled,
                        "weekday_mean": sum(same_weekday) / len(same_weekday),
                        "last_weekday": same_weekday[-1],
                        "recent_weekday": sum(same_weekday[-4:]) / len(same_weekday[-4:])}
            self.assertEqual(prediction["baselines"], {key: round(value, 4) for key, value in expected.items()})
            self.assertEqual(prediction["baseline_requests"], prediction["baselines"]["weekday_mean"])
        self.assertEqual(report["validation"]["metrics"]["baseline"], report["validation"]["metrics"]["weekday_mean"])

    def test_backtest_has_six_predeclared_nonoverlapping_folds_and_reconciles_metrics(self):
        report = build_demand_forecast(history())
        backtest = report["backtest"]
        self.assertEqual(backtest["fold_count"], 6)
        self.assertEqual(backtest["start_date"], "2023-01-14")
        self.assertEqual(backtest["end_date"], "2023-06-30")
        self.assertEqual(backtest["observed_days"], 120)
        predictions = []
        for fold in backtest["folds"]:
            self.assertLess(fold["training"]["last_observed_date"], fold["start_date"])
            self.assertEqual((date.fromisoformat(fold["end_date"]) - date.fromisoformat(fold["start_date"])).days, 27)
            predictions.extend(fold["predictions"])
        self.assertEqual(len({row["date"] for row in predictions}), len(predictions))
        errors = [row["predicted_requests"] - row["actual_requests"] for row in predictions]
        self.assertEqual(backtest["metrics"]["model"]["mae"], round(sum(abs(error) for error in errors) / len(errors), 4))
        self.assertEqual(backtest["metrics"]["model"]["rmse"], round(math.sqrt(sum(error ** 2 for error in errors) / len(errors)), 4))
        self.assertEqual(backtest["ranking"], sorted(backtest["ranking"], key=lambda row: (row["mae"], row["id"])))
        for comparison in backtest["comparisons"].values():
            self.assertEqual(comparison["fold_wins"] + comparison["fold_losses"] + comparison["fold_ties"], 6)

    def test_short_history_skips_predeclared_folds_without_selecting_on_error(self):
        report = build_demand_forecast(history(80))
        backtest = report["backtest"]
        self.assertEqual(backtest["protocol"]["requested_folds"], 6)
        self.assertEqual(backtest["fold_count"] + len(backtest["skipped_folds"]), 6)
        self.assertGreater(len(backtest["skipped_folds"]), 0)
        self.assertEqual(backtest["folds"][-1], report["validation"])

    def test_each_backtest_origin_excludes_its_own_holdout_from_every_method(self):
        source = history()
        before = build_demand_forecast(source)["backtest"]["folds"][0]
        for row in source["audit"]["daily_training_counts"]:
            if row["date"] >= before["start_date"]:
                row["requests"] += 10000
        after = build_demand_forecast(source)["backtest"]["folds"][0]
        for original, changed in zip(before["predictions"], after["predictions"]):
            self.assertEqual(original["predicted_requests"], changed["predicted_requests"])
            self.assertEqual(original["baselines"], changed["baselines"])
        self.assertNotEqual(before["metrics"], after["metrics"])

    def test_short_history_has_explicit_unavailable_validation(self):
        report = build_demand_forecast(history(28), history_days=28)
        self.assertEqual(report["model"]["features"], ["weekday"])
        self.assertEqual(report["validation"]["status"], "unavailable")
        self.assertIsNone(report["validation"]["metrics"])
        self.assertTrue(report["validation"]["reason"])

    def test_zero_holdout_denominator_does_not_produce_nan(self):
        report = build_demand_forecast(history(counts=lambda *_: 0))
        self.assertEqual(report["validation"]["metrics"]["model"]["mae"], 0)
        self.assertIsNone(report["validation"]["metrics"]["model"]["wape_pct"])
        self.assertTrue(all(row["predicted_requests"] == 0 for row in report["forecast"]))
        json.dumps(report, allow_nan=False)

    def test_unobserved_active_weekday_uses_explicit_pooled_fallback(self):
        source = history(counts=lambda *_: 100)
        source["audit"]["daily_training_counts"] = [row for row in source["audit"]["daily_training_counts"]
                                                    if date.fromisoformat(row["date"]).weekday() != 0]
        report = build_demand_forecast(source)
        monday = report["forecast"][2]
        self.assertEqual(monday["baseline_requests"], 100)
        self.assertAlmostEqual(monday["predicted_requests"], 100)
        self.assertTrue(any("Monday" in warning and "fallback" in warning for warning in report["warnings"]))

    def test_raw_annual_artifact_excludes_oversize_parties_without_inventing_missing_dates(self):
        source = history(80, weekday_only=False)
        rows = source["audit"]["daily_training_counts"]
        raw = {"schema_version": 1, "source": source["audit"]["source"],
               "atoms": [[0, 1, 32, 1, 800], [0, 1, 32, 7, 800]],
               "days": [{"date": row["date"], "source_rows": 20} for row in rows],
               "day_atoms": [[[0, 10], [1, 10]] for _ in rows],
               "training_day_indices": list(range(80))}
        raw["days"][0]["source_rows"] = 0
        raw["training_day_indices"].remove(0)
        raw["day_atoms"][1] = [[1, 10]]  # Observed but no eligible requests.
        report = build_demand_forecast(raw, history_days=80)
        self.assertEqual(report["training"]["observed_days"], 79)
        self.assertEqual(report["training"]["missing_active_days"], 1)
        self.assertIn("before road mapping", report["model"]["target_scope"])
        self.assertLess(report["forecast"][0]["baseline_requests"], 11)

    def test_published_audit_preserves_source_present_zero_mapped_dates_and_hashes(self):
        base = history(80)
        rows = base["audit"]["daily_training_counts"]
        source = base["audit"]["source"]
        audit = {"source": {"start": source["date_start"], "end": source["date_end"],
                            "weekday_only": True, "sha256": "source-workbook-hash"},
                 "audit": {"unrelated": True},
                 "full_source": {"daily": [{"date": row["date"], "request_counts": {"completed": 10}} for row in rows]},
                 "mapped_six_seat": {"daily": [{"date": row["date"], "request_counts": {"completed": 5, "cancel": 3, "no_show": 2}}
                                                for row in rows[1:]]}}
        with tempfile.TemporaryDirectory() as folder:
            path, output = Path(folder) / "audit.json", Path(folder) / "forecast.json"
            path.write_text(json.dumps(audit), encoding="utf-8")
            report = main(["--source", str(path), "--output", str(output), "--history-days", "80"])
            self.assertEqual(json.loads(output.read_text()), report)
            self.assertEqual(report["source"]["provenance"]["sha256"], "source-workbook-hash")
            self.assertEqual(len(report["source"]["provenance"]["artifact_sha256"]), 64)
        self.assertEqual(report["training"]["observed_days"], len(rows))
        self.assertEqual(report["active_weekdays"], list(range(5)))
        self.assertIn("all statuses", report["model"]["target_scope"])

    def test_invalid_inputs_fail_with_value_error(self):
        for options in ({"history_days": 27}, {"history_days": 3661}, {"horizon_days": 0},
                        {"horizon_days": 91}, {"horizon_days": True}, {"horizon_days": 1.5},
                        {"validation_days": 6}, {"validation_days": 91},
                        {"forecast_start": "2023-02-30"}, {"forecast_start": "0001-01-01"},
                        {"forecast_start": "9999-12-31"}, {"forecast_start": "20230701"}):
            with self.subTest(options=options), self.assertRaises(ValueError):
                build_demand_forecast(history(), **options)
        with self.assertRaisesRegex(ValueError, "at least 14"):
            build_demand_forecast(history(7))
        for bad_count in (True, -1, float("nan"), 1.5):
            source = history()
            source["audit"]["daily_training_counts"][0]["requests"] = bad_count
            with self.subTest(count=bad_count), self.assertRaises(ValueError):
                build_demand_forecast(source)
        source = history()
        source["audit"]["daily_training_counts"].append(source["audit"]["daily_training_counts"][0])
        with self.assertRaisesRegex(ValueError, "unique"):
            build_demand_forecast(source)


if __name__ == "__main__":
    unittest.main()
