import copy
import hashlib
import json
from pathlib import Path
import shutil
import tempfile
from types import SimpleNamespace
import unittest

from demo.transit_dashboard.weekday_profile import load_weekday_profile, apply_default_arguments


class WeekdayProfileTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.package = self.root / "portable"
        self.package.mkdir()
        self.profile = self.package / "weekday_scenario.json"
        inputs = {}
        for name in ("annual_model", "bus_gps"):
            path = self.package / (name + ".json")
            path.write_text(json.dumps({"source": name}), encoding="utf-8")
            inputs[name] = {"path": path.name, "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}
        self.value = {"schema_version": 1, "kind": "weekday_effective_patience",
                      "fit_status": "qualified_fit",
                      "message": "Service fit; waiting remains imperfect.",
                      "qualification": "Effective proxy, not identified behavioral patience.",
                      "evaluation": {"service_rate": .55, "observed_service_rate": .55, "wait_cdf_distance": .2},
                      "period": {"service_date": "2025-02-17", "start_time": "00:00:00", "duration_seconds": 432000},
                      "parameters": {"taxi_count": 20, "dispatch_interval_seconds": 60,
                                     "simulation_seed": 42, "demand_seed": 42},
                      "patience_policy": {"family": "weibull", "scale_seconds": 1800, "shape": 1, "seed": 42},
                      "inputs": inputs}
        self.write()

    def write(self, value=None):
        self.profile.write_text(json.dumps(self.value if value is None else value), encoding="utf-8")

    def test_relative_inputs_portable_with_hash_binding(self):
        moved = self.root / "relocated"
        shutil.copytree(self.package, moved)
        loaded = load_weekday_profile(moved / self.profile.name)
        self.assertEqual(Path(loaded["inputs"]["bus_gps"]["resolved_path"]).parent, moved)
        self.assertEqual(loaded["fit_status"], "qualified_fit")
        (moved / "annual_model.json").write_text("changed source", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "differs from the fitted reference"):
            load_weekday_profile(moved / self.profile.name)

    def test_reference_must_be_monday_five_complete_days(self):
        for field, invalid in (("service_date", "2025-02-18"), ("duration_seconds", 604800), ("start_time", "12:00:00")):
            with self.subTest(field=field):
                changed = copy.deepcopy(self.value)
                changed["period"][field] = invalid
                self.write(changed)
                with self.assertRaisesRegex(ValueError, "Monday through Friday"):
                    load_weekday_profile(self.profile)

    def test_active_model_and_fit_evidence_required(self):
        for changes, match in (({"patience_policy": {"family": "disabled"}}, "active patience"),
                               ({"fit_status": "calibrated"}, "fit_status"),
                               ({"evaluation": {}}, "evaluation"),
                               ({"qualification": ""}, "qualification")):
            with self.subTest(changes=changes):
                self.write({**self.value, **changes})
                with self.assertRaisesRegex(ValueError, match):
                    load_weekday_profile(self.profile)

    def test_invalid_numeric_settings_rejected_before_apply(self):
        for field, invalid in (("taxi_count", True), ("taxi_count", 3.5),
                               ("dispatch_interval_seconds", float("nan")),
                               ("dispatch_interval_seconds", 0),
                               ("simulation_seed", 2147483648), ("demand_seed", -1)):
            with self.subTest(field=field, invalid=invalid):
                changed = copy.deepcopy(self.value)
                changed["parameters"][field] = invalid
                self.write(changed)
                with self.assertRaises(ValueError):
                    load_weekday_profile(self.profile)

    def test_one_explicit_override_preserved_and_marked(self):
        profile = load_weekday_profile(self.profile)
        args = SimpleNamespace(taxi_count=37, days=None, duration_hours=None)
        apply_default_arguments(args, profile, {"--taxi-count", "--port"})
        self.assertEqual(args.taxi_count, 37)
        self.assertEqual(args.days, 5)
        self.assertEqual(args.dispatch_interval_seconds, 60)
        self.assertEqual(args.gps_gap_policy, "unavailable")
        self.assertEqual(profile["overrides"], ["--taxi-count"])
        self.assertEqual(profile["fit_status"], "qualified_fit")

    def test_duration_override_does_not_also_install_days(self):
        profile = load_weekday_profile(self.profile)
        args = SimpleNamespace(days=None, duration_hours=4)
        apply_default_arguments(args, profile, {"--duration-hours"})
        self.assertIsNone(args.days)
        self.assertEqual(args.duration_hours, 4)
        self.assertEqual(profile["overrides"], ["--duration-hours"])

    def test_absent_default_is_optional(self):
        self.assertIsNone(load_weekday_profile(self.root / "not_published.json"))

    def test_explicit_gtfs_does_not_install_incompatible_gps_override(self):
        profile = load_weekday_profile(self.profile)
        args = SimpleNamespace(bus_supply="gtfs", bus_gps_path=None)
        apply_default_arguments(args,profile,{"--bus-supply"})
        self.assertEqual(args.bus_supply,"gtfs")
        self.assertIsNone(args.bus_gps_path)

    def test_other_date_retains_automatic_bus_source_selection(self):
        profile = load_weekday_profile(self.profile)
        args = SimpleNamespace(service_date="2023-06-05",bus_supply="auto",bus_gps_path=None)
        apply_default_arguments(args,profile,{"--service-date"})
        self.assertEqual(args.bus_supply,"auto")
        self.assertIsNone(args.bus_gps_path)

    def test_recovered_mode_keeps_weekday_sources_but_marks_reference_override(self):
        profile = load_weekday_profile(self.profile)
        args = SimpleNamespace(bus_supply="recovered", bus_gps_path=None)
        apply_default_arguments(args, profile, {"--bus-supply"})
        self.assertEqual(args.bus_supply, "recovered")
        self.assertEqual(args.service_date, profile["period"]["service_date"])
        self.assertEqual(args.bus_gps_path, Path(profile["inputs"]["bus_gps"]["resolved_path"]))
        self.assertEqual(args.annual_model, Path(profile["inputs"]["annual_model"]["resolved_path"]))
        self.assertIn("--bus-supply", profile["overrides"])


if __name__ == "__main__":
    unittest.main()
