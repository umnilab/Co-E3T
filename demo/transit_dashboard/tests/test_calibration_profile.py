import copy
import csv
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from demo.transit_dashboard import calibration_profile as profile
from demo.transit_dashboard import calibrate


def targets():
    return {"schema_version": 1, "status": "ready", "source": {"filename": "observed.xlsx"},
            "network": {"sha256": "a" * 64}, "demand_model": {"sha256": "b" * 64},
            "waiting_reference": {"metric": "nonnegative_pickup_lateness_seconds", "weighting": "request",
                                  "values_seconds": [0, 10], "counts": [1, 1]},
            "service_reference": {"weighting": "request", "denominator": "completed_plus_explicit_denial", "rate": .5},
            "recommended_tolerances": {"waiting_wasserstein_seconds": 5, "service_rate_absolute_gap": .05}}


def trial(seed=42, shift=0, fleet=10, wait=3600):
    return {"mode": "live", "at_horizon": True, "native_version": 1, "elapsed_seconds": 86400,
            "source_hashes": {"network": "a" * 64, "demand_model": "b" * 64, "gtfs": "c" * 64},
            "configuration": {"taxi_count": fleet, "max_wait_seconds": wait, "simulation_seed": seed,
                              "demand_seed": 42, "dispatch_interval_seconds": 30, "demand_multiplier": 1,
                              "fleet_placement_policy": "annual_origin_weighted",
                              "dispatch_policy": "oldest_request_nearest_available",
                              "reservation_lookahead_seconds": 0,
                              "duration_seconds": 86400, "service_date": "2023-06-05", "start_time": "00:00:00"},
            "microtransit": {"available": True, "native_metrics_version": 1, "generated_requests": 4,
                             "completed_requests": 2, "average_waiting_time_seconds": 9999,
                             "waiting_time_samples": [
                                 {"taxi_id": 1, "request_id": 1, "passengers": 6, "waiting_seconds": shift,
                                  "completion_tick": 100, "status": "completed"},
                                 {"taxi_id": 1, "request_id": 2, "passengers": 1, "waiting_seconds": 10 + shift,
                                  "completion_tick": 120, "status": "completed"},
                                 {"taxi_id": 1, "request_id": 3, "passengers": 2, "waiting_seconds": 900,
                                  "completion_tick": None, "status": "on_board"}]}}


class DistributionTests(unittest.TestCase):
    def test_exact_unequal_weight_cdfs_and_wasserstein(self):
        result = profile.empirical_distances([0, 10], [3, 1], [0, 0, 10, 10])
        self.assertEqual(result["cdf_max_gap"], .25)
        self.assertEqual(result["wasserstein_seconds"], 2.5)
        self.assertEqual(result["reference_requests"], 4)
        shifted = profile.empirical_distances([0, 10], [1, 1], [1, 11])
        self.assertEqual(shifted["wasserstein_seconds"], 1)
        self.assertEqual(shifted["cdf_max_gap"], .5)

    def test_comparison_uses_completed_requests_not_passenger_or_pending_wait(self):
        result = profile.evaluate_trial(trial(shift=1), targets(), profile.tolerances_from_targets(targets()))
        self.assertTrue(result["passed"])
        self.assertEqual(result["wasserstein_seconds"], 1)
        self.assertEqual(result["cdf_max_gap"], .5)  # Diagnostic, not silently smoothed or gated.
        self.assertEqual(result["simulated_completed_requests"], 2)
        self.assertEqual(result["simulated_request_service_rate"], .5)

    def test_bad_or_incomplete_native_evidence_cannot_pass(self):
        cases = []
        value = trial(); value["mode"] = "preview"; cases.append(value)
        value = trial(); value["at_horizon"] = False; cases.append(value)
        value = trial(); value["microtransit"]["available"] = False; cases.append(value)
        value = trial(); value["microtransit"]["completed_requests"] = 3; cases.append(value)
        value = trial(); value["microtransit"]["waiting_time_samples"][1]["request_id"] = 1; cases.append(value)
        value = trial(); value["microtransit"]["waiting_time_samples"][0]["waiting_seconds"] = float("nan"); cases.append(value)
        for value in cases:
            with self.subTest(value=value):
                result = profile.evaluate_trial(value, targets(), profile.tolerances_from_targets(targets()))
                self.assertFalse(result["passed"])
                self.assertIsNone(result["objective"])
                self.assertTrue(result["reasons"])

    def test_empty_and_invalid_distribution_data_rejected(self):
        for values, counts, simulated in [([], [], [0]), ([0], [0], [0]), ([0], [1.5], [0]),
                                          ([0], [1], []), ([0], [1], [-1])]:
            with self.assertRaises(ValueError):
                profile.empirical_distances(values, counts, simulated)


class ProfileTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "profile.json"
        self.hashes = {"network": "a" * 64, "demand_model": "b" * 64, "gtfs": "c" * 64}
        self.parameters = {key: value for key, value in trial()["configuration"].items()
                           if key not in {"simulation_seed", "duration_seconds", "service_date", "start_time"}}
        self.value = profile.make_profile(targets=targets(), source_hashes=self.hashes, native_version=1,
            parameters=self.parameters, tolerances=profile.tolerances_from_targets(targets()),
            calibration_trials=[trial()], validation_trials=[trial(43), trial(44)])

    def test_loader_requires_source_native_and_complete_independent_proof(self):
        self.path.write_text(json.dumps(self.value), encoding="utf-8")
        self.assertEqual(profile.load_calibrated_profile(self.path, source_hashes=self.hashes)["status"], "calibrated")
        self.assertEqual(profile.load_calibrated_profile(self.path, source_hashes={"network": "c" * 64})["status"], "unvalidated")
        self.assertEqual(profile.load_calibrated_profile(self.path, native_version=2)["status"], "unvalidated")
        for change in (lambda value: value["proof"].pop(),
                       lambda value: value["validation_seeds"].append(42),
                       lambda value: value["proof"][0]["results"]["microtransit"].update(completed_requests=0),
                       lambda value: value["parameters"].update(taxi_count=0)):
            value = copy.deepcopy(self.value)
            change(value)
            self.path.write_text(json.dumps(value), encoding="utf-8")
            self.assertEqual(profile.load_calibrated_profile(self.path)["status"], "unvalidated")

    def test_even_rehashed_failed_validation_cannot_be_promoted(self):
        value = copy.deepcopy(self.value)
        proof = value["proof"][-1]
        proof["results"]["microtransit"]["waiting_time_samples"][0]["waiting_seconds"] = 1000
        proof["results_sha256"] = profile.canonical_hash(proof["results"])
        with self.assertRaisesRegex(ValueError, "did not pass"):
            profile.validate_profile(value)

    def test_missing_profile_is_pending(self):
        self.assertEqual(profile.load_calibrated_profile(self.path)["status"], "pending_targets")

    def test_obsolete_dispatch_policy_cannot_reuse_calibration_proof(self):
        value = copy.deepcopy(self.value)
        value["parameters"]["dispatch_policy"] = "first_available"
        with self.assertRaisesRegex(ValueError, "dispatch policy"):
            profile.validate_profile(value)

    def test_legacy_missing_or_invalid_reservation_horizon_cannot_reuse_proof(self):
        for value in (None, -1, 3601, float("inf")):
            candidate = copy.deepcopy(self.value)
            if value is None:
                del candidate["parameters"]["reservation_lookahead_seconds"]
            else:
                candidate["parameters"]["reservation_lookahead_seconds"] = value
            with self.assertRaisesRegex(ValueError, "reservation_lookahead_seconds"):
                profile.validate_profile(candidate)

    def test_malformed_profile_data_returns_unvalidated_instead_of_crashing_startup(self):
        for value in ([], {"schema_version": 1, "status": "calibrated", "native_version": True},
                      {**self.value, "period": {"start_time": []}}, {**self.value, "proof": [None]}):
            self.path.write_text(json.dumps(value), encoding="utf-8")
            self.assertEqual(profile.load_calibrated_profile(self.path)["status"], "unvalidated")


class DistributionArtifactTests(unittest.TestCase):
    def test_exact_union_retains_zero_mass_and_ignores_onboard_waits_and_party_weights(self):
        rows = calibrate.waiting_distribution_rows(trial(shift=1), targets())
        self.assertEqual([row["waiting_seconds"] for row in rows], [0, 1, 10, 11])
        self.assertEqual([row["observed_nonnegative_pickup_lateness_cdf"] for row in rows], [.5, .5, 1, 1])
        self.assertEqual([row["simulated_completed_request_wait_cdf"] for row in rows], [0, .5, .5, 1])
        self.assertEqual(rows[1]["simulated_completed_request_count"], 1)  # Six-passenger party remains one request.
        self.assertEqual(rows[-1]["simulated_total_completed_requests"], 2)

    def test_csv_survives_missing_optional_matplotlib_with_explicit_note(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(calibrate, "plot_waiting_distribution", side_effect=ImportError("No matplotlib")):
            artifacts = calibrate.write_waiting_distribution(directory, trial(shift=1), targets(), {"available": True})
            with (Path(directory) / artifacts["csv"]).open(newline="") as stream:
                rows = list(csv.DictReader(stream))
            self.assertEqual(len(rows), 4)
            self.assertEqual(rows[0]["observed_request_count"], "1")
            self.assertIsNone(artifacts["png"])
            self.assertIn("matplotlib", artifacts["plot_note"])

    def test_unavailable_native_cdf_is_blank_not_an_observed_zero(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(calibrate, "plot_waiting_distribution"):
            artifacts = calibrate.write_waiting_distribution(directory, trial(), targets(), {"available": False})
            with (Path(directory) / artifacts["csv"]).open(newline="") as stream:
                rows = list(csv.DictReader(stream))
            self.assertTrue(all(row["simulated_completed_request_wait_cdf"] == "" for row in rows))
            self.assertTrue(all(row["simulated_total_completed_requests"] == "" for row in rows))
            self.assertIn("blank, not zero", artifacts["native_note"])


class AtomicJsonTests(unittest.TestCase):
    def test_retries_temporary_permission_failure_without_rewriting_payload(self):
        with tempfile.TemporaryDirectory() as directory:
            destination = Path(directory) / "summary.json"
            destination.write_text("previous", encoding="utf-8")
            original_replace = Path.replace
            attempts = []
            def briefly_locked(source, target):
                attempts.append((source, target))
                if len(attempts) <= 2:
                    self.assertEqual(destination.read_text(), "previous")
                    raise PermissionError("temporary sharing violation")
                return original_replace(source, target)
            with patch.object(Path, "replace", autospec=True, side_effect=briefly_locked), patch.object(calibrate.time, "sleep") as sleep:
                calibrate.write_json(destination, {"status": "calibrated"})
            self.assertEqual(json.loads(destination.read_text()), {"status": "calibrated"})
            self.assertEqual(len(attempts), 3)
            self.assertEqual([call.args[0] for call in sleep.call_args_list], [.025, .05])
            self.assertFalse(destination.with_suffix(".json.tmp").exists())

    def test_persistent_permission_failure_preserves_old_destination_and_new_temp(self):
        with tempfile.TemporaryDirectory() as directory:
            destination = Path(directory) / "summary.json"
            destination.write_text("previous", encoding="utf-8")
            with patch.object(Path, "replace", side_effect=PermissionError("still locked")) as replace, patch.object(calibrate.time, "sleep") as sleep:
                with self.assertRaisesRegex(PermissionError, "still locked"):
                    calibrate.write_json(destination, {"status": "unvalidated"})
            self.assertEqual(destination.read_text(), "previous")
            self.assertEqual(json.loads(destination.with_suffix(".json.tmp").read_text()), {"status": "unvalidated"})
            self.assertEqual(replace.call_count, 8)
            self.assertLess(sum(call.args[0] for call in sleep.call_args_list), 2)


class RunnerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.folder = Path(self.temp.name)
        self.target = self.folder / "targets.json"
        self.target.write_text(json.dumps(targets()), encoding="utf-8")
        self.args = calibrate.parser().parse_args(["--output", str(self.folder / "runs"), "--targets", str(self.target),
            "--fleet-sizes", "10,20", "--wait-limits", "3600", "--profile-output", str(self.folder / "promoted.json"), "--promote"])
        self.calls = []

    def prepare(self, *args, **kwargs):
        return {"source_hashes": {"network": "a" * 64, "demand_model": "b" * 64, "gtfs": "c" * 64},
                "native_version": 1, "template_service": SimpleNamespace(step_size=.2)}

    def reuse_file(self, *, fleet=20, seed=42, name="collected"):
        path = self.folder / name / "metrics.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        value = trial(seed=seed, fleet=fleet, shift=1)
        value["simulation_seed"] = seed
        value["configuration"].update(step_size=.2, microtransit_capacity=6,
            reservation_lookahead_seconds=self.args.reservation_lookahead_seconds)
        value["output_dir"] = str(path.parent)
        path.write_text(json.dumps(value), encoding="utf-8")
        return path

    def run_trial(self, context, **parameters):
        self.calls.append(parameters)
        result = trial(parameters["simulation_seed"], shift=2 if parameters["taxi_count"] == 10 else 1,
                       fleet=parameters["taxi_count"], wait=parameters["max_wait_seconds"])
        result["configuration"]["reservation_lookahead_seconds"] = parameters["reservation_lookahead_seconds"]
        return result

    def test_grid_selection_precedes_independent_validation_and_promotion(self):
        self.args.reservation_lookahead_seconds = 600
        result = calibrate.run_calibration(self.args, prepare_context=self.prepare, run_trial=self.run_trial)
        self.assertEqual([(row["taxi_count"], row["simulation_seed"]) for row in self.calls],
                         [(10, 42), (20, 42), (20, 43), (20, 44)])
        self.assertEqual(result["status"], "calibrated")
        self.assertEqual(result["selected_parameters"]["taxi_count"], 20)
        self.assertEqual(result["selected_parameters"]["reservation_lookahead_seconds"], 600)
        self.assertTrue(all(row["reservation_lookahead_seconds"] == 600 for row in self.calls))
        self.assertEqual(profile.load_calibrated_profile(self.args.profile_output)["status"], "calibrated")

    def test_failed_validation_does_not_replace_an_existing_profile(self):
        self.args.profile_output.write_text("existing profile", encoding="utf-8")
        def fail_validation(context, **parameters):
            value = self.run_trial(context, **parameters)
            if parameters["simulation_seed"] == 44:
                value["microtransit"]["waiting_time_samples"][0]["waiting_seconds"] = 5000
            return value
        result = calibrate.run_calibration(self.args, prepare_context=self.prepare, run_trial=fail_validation)
        self.assertEqual(result["status"], "unvalidated")
        self.assertEqual(self.args.profile_output.read_text(), "existing profile")
        self.assertFalse((self.args.output / "validated_profile.json").exists())

    def test_disjoint_seeds_and_source_hashes_checked_before_trials(self):
        self.args.validation_seeds = [42, 43]
        with self.assertRaisesRegex(ValueError, "disjoint"):
            calibrate.run_calibration(self.args, prepare_context=self.prepare, run_trial=self.run_trial)
        self.args.validation_seeds = [43, 44]
        with self.assertRaisesRegex(ValueError, "target cohort"):
            calibrate.run_calibration(self.args, prepare_context=lambda *a, **k: {
                "source_hashes": {"network": "c" * 64, "demand_model": "b" * 64}, "native_version": 1}, run_trial=self.run_trial)
        self.assertFalse(self.calls)

    def test_selection_prefers_feasible_settings_over_lower_sum_with_one_failed_check(self):
        def boundary(context, **parameters):
            value = self.run_trial(context, **parameters)
            # Fleet10 has score1.1 but fails W1; fleet20 has score~1.54 and passes both.
            shift = 5.5 if parameters["taxi_count"] == 10 else 4
            value["microtransit"].update(completed_requests=50,
                generated_requests=100 if parameters["taxi_count"] == 10 else 108,
                waiting_time_samples=[{"taxi_id": 1, "request_id": i, "completion_tick": 120,
                    "status": "completed", "waiting_seconds": (i % 2) * 10 + shift} for i in range(50)])
            return value
        result = calibrate.run_calibration(self.args, prepare_context=self.prepare, run_trial=boundary)
        self.assertEqual(result["status"], "calibrated")
        self.assertEqual(result["selected_parameters"]["taxi_count"], 20)

    def test_no_fit_keeps_diagnostic_results_without_consuming_validation_seeds(self):
        def no_fit(context, **parameters):
            value = self.run_trial(context, **parameters)
            value["microtransit"]["waiting_time_samples"][0]["waiting_seconds"] = 1000
            return value
        result = calibrate.run_calibration(self.args, prepare_context=self.prepare, run_trial=no_fit)
        self.assertEqual(result["status"], "unvalidated")
        self.assertEqual([row["simulation_seed"] for row in self.calls], [42, 42])
        self.assertFalse(self.args.profile_output.exists())

    def test_reused_training_runs_only_fresh_validation_and_preserves_provenance(self):
        self.args.fleet_sizes = [20]
        self.args.reservation_lookahead_seconds = 600
        source = self.reuse_file()
        (source.parent / "history.csv").write_text("seconds,served\n86400,2\n", encoding="utf-8")
        self.args.reuse_training = [source]
        with patch.object(calibrate, "plot_waiting_distribution"):
            result = calibrate.run_calibration(self.args, prepare_context=self.prepare, run_trial=self.run_trial)
        self.assertEqual([row["simulation_seed"] for row in self.calls], [43, 44])
        self.assertEqual(result["status"], "calibrated")
        record = result["trials"][0]
        self.assertEqual(record["phase"], "calibration")
        self.assertFalse(record["fresh_simulation"])
        self.assertEqual(record["imported_sha256"], profile.file_hash(source))
        self.assertEqual(record["imported_from"], str(source.resolve()))
        destination = Path(record["output_dir"])
        self.assertEqual((destination / "metrics.json").read_bytes(), source.read_bytes())
        self.assertEqual(json.loads((destination / "reuse.json").read_text()), result["reused_training"][0])
        self.assertEqual(record["source_artifacts"]["history.csv"], str(source.parent.resolve() / "history.csv"))
        self.assertFalse((destination / "history.csv").exists())
        self.assertTrue((destination / "waiting_distribution.csv").is_file())
        self.assertTrue(json.loads((destination / "evaluation.json").read_text())["passed"])
        self.assertEqual(profile.load_calibrated_profile(self.args.profile_output)["status"], "calibrated")

    def test_reuse_can_cover_distinct_grid_candidates_but_not_duplicate_records(self):
        first = self.reuse_file(fleet=10, name="first")
        second = self.reuse_file(fleet=20, name="second")
        self.args.reuse_training = [first, first]
        with self.assertRaisesRegex(ValueError, "Duplicate"):
            calibrate.run_calibration(self.args, prepare_context=self.prepare, run_trial=self.run_trial)
        self.assertFalse(self.calls)
        self.args.reuse_training = [first, second]
        with patch.object(calibrate, "plot_waiting_distribution"):
            result = calibrate.run_calibration(self.args, prepare_context=self.prepare, run_trial=self.run_trial)
        self.assertEqual([row["simulation_seed"] for row in self.calls], [43, 44])
        self.assertEqual(len(result["reused_training"]), 2)

    def test_reuse_accepts_current_door_to_door_supply_schema(self):
        from demo.transit_dashboard.helpers.transit_journeys import validate_strategy
        self.args.fleet_sizes = [20]
        source = self.reuse_file()
        value = json.loads(source.read_text())
        value["configuration"].update(bus_supply_mode="gtfs_native", gps_gap_policy="not_applicable",
            service_timezone="America/Chicago", service_strategy=validate_strategy({"mode": "door_to_door"}))
        source.write_text(json.dumps(value), encoding="utf-8")
        self.args.reuse_training = [source]
        with patch.object(calibrate, "plot_waiting_distribution"):
            result = calibrate.run_calibration(self.args, prepare_context=self.prepare, run_trial=self.run_trial)
        self.assertEqual([row["simulation_seed"] for row in self.calls], [43, 44])
        self.assertEqual(len(result["reused_training"]), 1)

    def test_reuse_rejects_supply_or_strategy_changes(self):
        from demo.transit_dashboard.helpers.transit_journeys import validate_strategy
        source = self.reuse_file()
        original = json.loads(source.read_text())
        self.args.reuse_training = [source]
        for extra in ({"bus_supply_mode": "observed_replay", "gps_gap_policy": "timetable"},
                      {"service_strategy": validate_strategy({"mode": "intermodal"})}):
            with self.subTest(extra=extra):
                value = copy.deepcopy(original)
                value["configuration"].update(extra)
                source.write_text(json.dumps(value), encoding="utf-8")
                with self.assertRaisesRegex(ValueError, "configuration or period"):
                    calibrate.run_calibration(self.args, prepare_context=self.prepare, run_trial=self.run_trial)
        self.assertFalse(self.calls)

    def test_invalid_reuse_is_rejected_before_any_trial_or_validation(self):
        source = self.reuse_file()
        original = json.loads(source.read_text())
        mutations = [
            lambda value: value["configuration"].update(reservation_lookahead_seconds=600),
            lambda value: value["configuration"].update(fleet_placement_policy="uniform"),
            lambda value: value["configuration"].update(dispatch_policy="first_available"),
            lambda value: value["configuration"].update(demand_seed=43),
            lambda value: value["configuration"].update(demand_multiplier=2),
            lambda value: value["configuration"].update(dispatch_interval_seconds=60),
            lambda value: value["configuration"].update(microtransit_capacity=4),
            lambda value: value["configuration"].update(step_size=1),
            lambda value: value["configuration"].update(duration_seconds=43200),
            lambda value: value["configuration"].update(service_date="2023-06-06"),
            lambda value: value["configuration"].update(start_time="01:00:00"),
            lambda value: value["configuration"].update(unknown_operating_parameter=1),
            lambda value: value["configuration"].update(simulation_seed=43),
            lambda value: value["source_hashes"].update(orchestration="stale"),
            lambda value: value["source_hashes"].update(gtfs="stale"),
            lambda value: value.update(mode="preview"),
            lambda value: value.update(native_version=True),
            lambda value: value.update(at_horizon=False),
            lambda value: value.update(elapsed_seconds=86399),
            lambda value: value.update(simulation_seed=43),
            lambda value: value.update(phase="validation"),
            lambda value: value.update(microtransit=[]),
            lambda value: value["microtransit"].update(native_metrics_version=True),
            lambda value: value["microtransit"].update(completed_requests=3),
            lambda value: value["microtransit"]["waiting_time_samples"].append(None),
            lambda value: value["microtransit"]["waiting_time_samples"][1].update(request_id=1),
        ]
        self.args.reuse_training = [source]
        for mutation in mutations:
            value = copy.deepcopy(original)
            mutation(value)
            source.write_text(json.dumps(value), encoding="utf-8")
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    calibrate.run_calibration(self.args, prepare_context=self.prepare, run_trial=self.run_trial)
                self.assertFalse(self.calls)
                self.assertFalse((self.args.output / "calibration_summary.json").exists())

    def test_reuse_rejects_unused_ambiguous_or_preview_collection_records(self):
        source = self.reuse_file(fleet=30)
        self.args.reuse_training = [source]
        with self.assertRaisesRegex(ValueError, "outside the declared calibration grid"):
            calibrate.run_calibration(self.args, prepare_context=self.prepare, run_trial=self.run_trial)
        source.write_text(json.dumps([trial(), trial()]), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "one metrics object"):
            calibrate.run_calibration(self.args, prepare_context=self.prepare, run_trial=self.run_trial)
        source.write_text('{"configuration": {}, "configuration": {}}', encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "Invalid reused training JSON"):
            calibrate.run_calibration(self.args, prepare_context=self.prepare, run_trial=self.run_trial)
        self.args.preview = self.args.collect_only = True
        self.args.promote = False
        with self.assertRaisesRegex(ValueError, "Training reuse"):
            calibrate.run_calibration(self.args, prepare_context=self.prepare, run_trial=self.run_trial)
        self.args.preview = False
        with self.assertRaisesRegex(ValueError, "Training reuse"):
            calibrate.run_calibration(self.args, prepare_context=self.prepare, run_trial=self.run_trial)
        self.assertFalse(self.calls)

    def test_reused_failure_is_recomputed_and_does_not_consume_validation_seeds(self):
        self.args.fleet_sizes = [20]
        source = self.reuse_file()
        value = json.loads(source.read_text())
        value["evaluation"] = {"passed": True}  # Imported verdicts are never trusted.
        value["microtransit"]["waiting_time_samples"][0]["waiting_seconds"] = 1000
        source.write_text(json.dumps(value), encoding="utf-8")
        self.args.reuse_training = [source]
        with patch.object(calibrate, "plot_waiting_distribution"):
            result = calibrate.run_calibration(self.args, prepare_context=self.prepare, run_trial=self.run_trial)
        self.assertFalse(self.calls)
        self.assertEqual(result["status"], "unvalidated")
        self.assertFalse(result["trials"][0]["evaluation"]["passed"])
        self.assertFalse(self.args.profile_output.exists())


if __name__ == "__main__":
    unittest.main()
