"""Project an already validated calibration reference onto current controls.

These tests check scenario matching only. Artifact checks, native provenance and
held-out acceptance of a profile are responsibilities of the profile loader.
"""
import copy
import unittest

from demo.transit_dashboard.tests.test_annual_service import annual_service


def profiled_service():
    service = annual_service()
    profile = {
        "status": "calibrated", "source_label": "Validated test reference",
        "message": "Reference results supplied by the profile loader",
        "parameters": {
            "taxi_count": service.default_taxi_count,
            "max_wait_seconds": service.demand["max_wait_seconds"],
            "dispatch_interval_seconds": service.refresh_interval_seconds,
            "demand_multiplier": 1, "demand_seed": 42,
        },
        "period": {key: service.baseline_metadata[key] for key in
                   ("duration_seconds", "service_date", "start_time")},
        "checks": {"reference_check": "preserved"},
        "calibration_seeds": [1, 2], "validation_seeds": [3, 4],
        "limitations": ["Fixture checks are not evidence of actual calibration."],
    }
    service.set_calibration_profile(profile)
    return service, profile


class CalibrationScenarioStateTests(unittest.TestCase):
    def test_matching_settings_and_period_preserve_calibrated_reference(self):
        service, _ = profiled_service()
        report = service.state()["calibration_run"]
        self.assertEqual(report["status"], "calibrated")
        self.assertEqual(report["reference_status"], "calibrated")
        self.assertNotIn("changed_settings", report)
        self.assertEqual(service.results()["calibration_run"], report)
        self.assertEqual(service.export()["results"]["calibration_run"], report)
        service.deploy(service.default_taxi_count)
        self.assertEqual(service.deployed_taxi_count, service.default_taxi_count)
        self.assertEqual(service.state()["calibration_run"]["status"], "calibrated")
        # Waiting queues and native zone IDs are observations, not plan changes.
        service.stops[0]["waiting"] = 7
        service.stops[0]["zone_id"] = 1234
        self.assertEqual(service.state()["calibration_run"]["status"], "calibrated")

    def test_changed_controls_retain_reference_checks_but_mark_new_run_unvalidated(self):
        cases = {
            "daily mean": lambda service: service.set_demand_model({"base_mean_requests_per_day": 20}),
            "demand multiplier": lambda service: service.set_demand_model({"multiplier": 2}),
            "demand seed": lambda service: service.set_demand_model({"seed": 7}),
            "daily variability": lambda service: service.set_demand_model({"daily_cv": 0.5}),
            "fleet size": lambda service: setattr(service, "default_taxi_count", 9),
            "waiting limit": lambda service: service.demand.update(max_wait_seconds=900),
            "dispatch interval": lambda service: setattr(service, "refresh_interval_seconds", 60),
            "simulation period": lambda service: service.baseline_metadata.update(duration_seconds=86400),
        }
        for label, change in cases.items():
            with self.subTest(setting=label):
                service, _ = profiled_service()
                original_reference = copy.deepcopy(service.calibration_run)
                change(service)
                report = service.state()["calibration_run"]
                self.assertEqual(report["status"], "unvalidated")
                self.assertEqual(report["reference_status"], "calibrated")
                self.assertIn(label, report["changed_settings"])
                self.assertEqual(report["checks"], original_reference["checks"])
                self.assertEqual(service.calibration_run, original_reference)

    def test_deployed_fleet_overrides_matching_default_and_period_dates_are_checked(self):
        service, _ = profiled_service()
        service.deploy(0)
        self.assertEqual(service.default_taxi_count, 8)
        self.assertEqual(service.deployed_taxi_count, 0)
        self.assertIn("fleet size", service.state()["calibration_run"]["changed_settings"])
        for key, value in (("service_date", "2023-06-12"), ("start_time", "01:00:00")):
            with self.subTest(key=key):
                service, _ = profiled_service()
                service.baseline_metadata[key] = value
                report = service.state()["calibration_run"]
                self.assertEqual(report["status"], "unvalidated")
                self.assertIn("simulation period", report["changed_settings"])

    def test_reference_captures_original_plan_and_model_defaults_not_edited_controls(self):
        service = annual_service()
        original_plan = copy.deepcopy(service._reference_plan)
        original_defaults = copy.deepcopy(service._annual_demand_model["default_params"])
        _, profile = profiled_service()
        service.set_demand_model({"base_mean_requests_per_day": 25})
        edited = {"stops": copy.deepcopy(service.stops), "lines": copy.deepcopy(service.lines)}
        edited["stops"][0]["x"] += 2
        service.set_scenario(edited)
        service.set_calibration_profile(profile)
        self.assertEqual(service._calibrated_plan, original_plan)
        self.assertEqual(service._calibrated_model_defaults, original_defaults)
        self.assertIsNot(service._calibrated_plan, service._reference_plan)
        self.assertIsNot(service._calibrated_model_defaults, service._annual_demand_model["default_params"])
        report = service.state()["calibration_run"]
        self.assertEqual(report["status"], "unvalidated")
        self.assertIn("daily mean", report["changed_settings"])
        self.assertIn("stops or routes", report["changed_settings"])

    def test_profile_copy_is_independent_and_restoring_controls_restores_match(self):
        service, profile = profiled_service()
        profile["parameters"]["taxi_count"] = 900
        profile["checks"]["reference_check"] = "mutated outside service"
        self.assertEqual(service.calibration_run["parameters"]["taxi_count"], 8)
        self.assertEqual(service.calibration_run["checks"]["reference_check"], "preserved")
        service.set_demand_model({"multiplier": 2})
        self.assertEqual(service.state()["calibration_run"]["status"], "unvalidated")
        service.set_demand_model({"multiplier": 1})
        self.assertEqual(service.state()["calibration_run"]["status"], "calibrated")
        # Independent simulator RNG seeds are new realizations of fitted
        # parameters; they are deliberately distinct from the demand seed.
        service.set_simulation_seed(719)
        self.assertEqual(service.state()["calibration_run"]["status"], "calibrated")

    def test_pending_reference_is_not_promoted_by_matching_controls(self):
        service, profile = profiled_service()
        profile["status"] = "pending_targets"
        service.set_calibration_profile(profile)
        report = service.state()["calibration_run"]
        self.assertEqual(report["status"], "pending_targets")
        self.assertNotIn("reference_status", report)

    def test_fitted_demand_is_reference_but_explicit_overrides_remain_modified(self):
        _, profile = profiled_service()
        profile["parameters"].update(max_wait_seconds=5400, demand_seed=7, demand_multiplier=1.5)
        reference = annual_service()
        reference.set_demand_model({"seed": 7, "multiplier": 1.5})
        reference.demand["max_wait_seconds"] = 5400
        expected_demand = copy.deepcopy(reference.demand)
        reference.set_calibration_profile(profile)
        self.assertFalse(reference.state()["baseline_modified"])
        self.assertFalse(reference.calibration_export()["baseline_modified"])
        self.assertEqual(reference._reference_demand, expected_demand)
        self.assertEqual(reference.state()["calibration_run"]["status"], "calibrated")
        for override in ({"seed": 8}, {"multiplier": 2}, {"mean_requests_per_day": 20}, {"daily_cv": 0.5}):
            with self.subTest(override=override):
                service = annual_service()
                service.set_demand_model({"seed": 7, "multiplier": 1.5, **override})
                service.demand["max_wait_seconds"] = 5400
                service.set_calibration_profile(profile)
                self.assertEqual(service._reference_demand, expected_demand)
                self.assertTrue(service.state()["baseline_modified"])
        reference.demand["max_wait_seconds"] = 3600
        reference.set_calibration_profile(profile)
        self.assertEqual(reference._reference_demand, expected_demand)
        self.assertTrue(reference.state()["baseline_modified"])
        # An explicit demand file clears the active annual model; the source
        # model must still reconstruct the fitted reference independently.
        custom = annual_service()
        custom.set_demand(copy.deepcopy(custom.demand))
        self.assertIsNone(custom._annual_demand_model)
        custom.set_calibration_profile(profile)
        self.assertEqual(custom._reference_demand, expected_demand)
        self.assertTrue(custom.state()["baseline_modified"])


if __name__ == "__main__":
    unittest.main()
