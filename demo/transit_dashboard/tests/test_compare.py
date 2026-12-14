"""Paired native comparison rejects fake scores and unequal inputs."""
import copy
import io
import json
from pathlib import Path
from types import SimpleNamespace
import tempfile
import unittest
from unittest.mock import patch

from demo.transit_dashboard.compare import build_comparison, run_comparison, SOURCE_FIELDS, main, configuration_with_supply
from demo.transit_dashboard.helpers.transit_journeys import validate_strategy


def native_result(mode="door_to_door"):
    strategy = validate_strategy({"mode": mode})
    settings = {"taxi_count": 20, "max_wait_seconds": 1800., "simulation_seed": 42, "demand_seed": 42,
                "dispatch_interval_seconds": 30, "demand_multiplier": 1, "duration_seconds": 3600,
                "service_date": "2023-06-05", "start_time": "06:00:00", "step_size": .2,
                "microtransit_capacity": 6, "fleet_placement_policy": "annual_origin_weighted",
                "dispatch_policy": "oldest_request_nearest_available", "reservation_lookahead_seconds": 0,
                "service_strategy": strategy}
    records = [{"requested_seconds": 100, "origin": "a", "destination": "b", "passengers": 2, "stage": "completed"},
               {"requested_seconds": 200, "origin": "c", "destination": "d", "passengers": 1, "stage": "direct"}]
    journeys = {"available": True, "strategy": mode, "generated_requests": 2, "generated_passengers": 3,
                "served_passengers": 2, "completed_requests": 1, "service_rate_percent": 200 / 3,
                "average_waiting_time_seconds": 180, "average_journey_time_seconds": 900,
                "planned_intermodal_requests": 1 if mode == "intermodal" else 0,
                "completed_intermodal_requests": 1 if mode == "intermodal" else 0,
                "direct_fallback_requests": 1 if mode == "intermodal" else 0,
                "recovery_requests": 0, "abandoned_requests": 0, "incomplete_requests": 1,
                "stage_counts": {"completed": 1, "direct": 1}, "journeys": records}
    micro = {"available": True, "total_vehicle_mileage_miles": 20., "total_deadhead_mileage_miles": 5.,
             "total_vacant_time_seconds": 7200., "total_energy_kwh": 10.,
             # An intermodal passenger can complete multiple taxi legs. This
             # intentionally differs from end-to-end served passengers.
             "served_passengers": 4 if mode == "intermodal" else 2,
             "average_waiting_time_seconds": 10.}
    return {"mode": "live", "native_version": 1, "configuration": settings,
            "source_hashes": {key: "same-" + key for key in SOURCE_FIELDS}, "service_strategy": strategy,
            "at_horizon": True, "elapsed_seconds": 3600, "microtransit": micro, "journeys": journeys,
            "wall_seconds": 120.}


class ComparisonTests(unittest.TestCase):
    def reactive(self):
        result = native_result("intermodal")
        result["service_strategy"]["feeder_fleet_policy"] = "reactive_bus_stop"
        result["journeys"]["feeder_fleet_policy"] = "reactive_bus_stop"
        result["microtransit"].update(initial_pool_size=20, created_vehicle_count=7,
            total_registered_vehicle_count=27, active_vehicle_count=27,
            retired_vehicle_count=0, peak_active_vehicle_count=27)
        return result

    def test_reactive_fleet_growth_is_measured_and_labeled_as_different_supply(self):
        result = build_comparison(native_result(), self.reactive())
        self.assertFalse(result["fleet_supply"]["same_supply_policy"])
        self.assertTrue(result["connection_policy"]["unlimited_additional_feeders"])
        self.assertEqual(result["connection_policy"]["feeder_fleet_policy"], "reactive_bus_stop")
        self.assertEqual(result["connection_policy"]["feeder_lifecycle"], "park_and_reuse")
        outcomes = result["outcomes"]["intermodal"]
        self.assertEqual(outcomes["initial_pool_size"], 20)
        self.assertEqual(outcomes["created_vehicle_count"], 7)
        self.assertEqual(outcomes["peak_active_vehicle_count"], 27)
        self.assertFalse(outcomes["fleet_counts_inferred"])
        rows = {row["metric"]: row for row in result["metrics"]}
        self.assertEqual(rows["initial_pool_size"]["difference"], 0)
        self.assertEqual(rows["created_vehicle_count"]["difference"], 7)
        self.assertIsNone(rows["created_vehicle_count"]["percent_change"])
        self.assertEqual(rows["peak_active_vehicle_count"]["unit"], "vehicles")
        self.assertIn("equal-fleet", " ".join(result["limitations"]))
        self.assertEqual(rows["served_passengers"]["intermodal"], 2)

    def test_missing_historical_policy_stays_shared_with_explicit_count_inference(self):
        before, after = native_result(), native_result("intermodal")
        for trial in (before, after):
            trial["service_strategy"].pop("feeder_fleet_policy")
        result = build_comparison(before, after)
        self.assertTrue(result["fleet_supply"]["same_supply_policy"])
        self.assertEqual(result["connection_policy"]["feeder_fleet_policy"], "shared")
        self.assertTrue(result["connection_policy"]["feeder_fleet_policy_inferred"])
        self.assertFalse(result["connection_policy"]["unlimited_additional_feeders"])
        self.assertTrue(result["outcomes"]["intermodal"]["fleet_counts_inferred"])
        self.assertEqual(result["outcomes"]["intermodal"]["created_vehicle_count"], 0)
        self.assertNotIn("feeder_fleet_policy", after["service_strategy"])
        self.assertEqual(configuration_with_supply(after["configuration"])["service_strategy"],
                         after["configuration"]["service_strategy"])

    def test_reactive_missing_inconsistent_or_different_fleet_evidence_is_rejected(self):
        for mutate in (lambda r: r["microtransit"].pop("created_vehicle_count"),
                       lambda r: r["microtransit"].update(created_vehicle_count=8),
                       lambda r: r["microtransit"].update(active_vehicle_count=28),
                       lambda r: r["microtransit"].update(peak_active_vehicle_count=26),
                       lambda r: r["microtransit"].update(initial_pool_size=21),
                       lambda r: r["journeys"].update(feeder_fleet_policy="shared")):
            after = self.reactive()
            mutate(after)
            with self.assertRaises(ValueError):
                build_comparison(native_result(), after)
        after = native_result("intermodal")
        after["service_strategy"]["feeder_fleet_policy"] = "reactive_bus_stop"
        with self.assertRaisesRegex(ValueError, "requires measured fleet"):
            build_comparison(native_result(), after)
        after = self.reactive()
        after["service_strategy"]["feeder_fleet_policy"] = "shared"
        after["journeys"]["feeder_fleet_policy"] = "shared"
        with self.assertRaisesRegex(ValueError, "Shared-pool"):
            build_comparison(native_result(), after)

    def test_cli_defaults_to_reactive_and_can_reproduce_shared_pool(self):
        for arguments, expected in (([], "reactive_bus_stop"),
                                    (["--feeder-fleet-policy", "shared"], "shared")):
            with self.subTest(arguments=arguments), \
                 patch("demo.transit_dashboard.experiment.prepare_context", return_value={}), \
                 patch("demo.transit_dashboard.compare.run_comparison") as run:
                main(arguments)
                self.assertEqual(run.call_args.kwargs["intermodal_settings"]["feeder_fleet_policy"], expected)

    def test_reuse_radius_reporting_preserves_historical_unlimited_reactive_policy(self):
        after = self.reactive()
        result = build_comparison(native_result(), after)
        self.assertEqual(result["connection_policy"]["feeder_reuse_radius_miles"], 5)
        self.assertFalse(result["connection_policy"]["feeder_reuse_radius_inferred"])
        self.assertEqual(result["outcomes"]["intermodal"]["feeder_reuse_radius_miles"], 5)
        self.assertIsNone(result["outcomes"]["baseline"]["feeder_reuse_radius_miles"])
        self.assertIn("straight-line", result["connection_policy"]["feeder_reuse_distance_definition"])
        self.assertIn("within 5 miles", result["fleet_supply"]["description"])
        after["service_strategy"].pop("feeder_reuse_radius_miles")
        old = copy.deepcopy(after)
        result = build_comparison(native_result(), after)
        self.assertIsNone(result["connection_policy"]["feeder_reuse_radius_miles"])
        self.assertTrue(result["connection_policy"]["feeder_reuse_radius_inferred"])
        self.assertIn("without a distance limit", result["fleet_supply"]["description"])
        self.assertEqual(after, old)

    def test_reactive_radius_disagreement_is_rejected_but_shared_radius_is_inactive(self):
        after = self.reactive()
        after["journeys"]["feeder_reuse_radius_miles"] = 7
        with self.assertRaisesRegex(ValueError, "feeder_reuse_radius_miles differ"):
            build_comparison(native_result(), after)
        after = self.reactive()
        after["configuration"]["service_strategy"] = dict(after["service_strategy"])
        del after["configuration"]["service_strategy"]["feeder_reuse_radius_miles"]
        with self.assertRaisesRegex(ValueError, "strategies differ"):
            build_comparison(native_result(), after)
        shared = native_result("intermodal")
        shared["configuration"]["service_strategy"] = dict(shared["service_strategy"])
        del shared["configuration"]["service_strategy"]["feeder_reuse_radius_miles"]
        shared["journeys"]["feeder_reuse_radius_miles"] = 25
        result = build_comparison(native_result(), shared)
        self.assertIsNone(result["connection_policy"]["feeder_reuse_radius_miles"])
        self.assertEqual(result["connection_policy"]["feeder_reuse_distance_definition"], "not_applicable")

    def test_cli_reuse_radius_default_overrides_legacy_and_invalid_values(self):
        for arguments, expected in (([], 5), (["0"], 0), (["100"], 100),
                                    (["2.5"], 2.5), (["unlimited"], None), (["none"], None)):
            args = ["--feeder-reuse-radius-miles", *arguments] if arguments else []
            with self.subTest(arguments=args), \
                 patch("demo.transit_dashboard.experiment.prepare_context", return_value={}), \
                 patch("demo.transit_dashboard.compare.run_comparison") as run:
                main(args)
                self.assertEqual(run.call_args.kwargs["intermodal_settings"]["feeder_reuse_radius_miles"], expected)
        for value in ("-.1", "100.1", "nan", "inf", "invalid"):
            with self.subTest(value=value), patch("sys.stderr", new_callable=io.StringIO), \
                 patch("demo.transit_dashboard.experiment.prepare_context") as prepare:
                with self.assertRaises(SystemExit):
                    main(["--feeder-reuse-radius-miles", value])
                prepare.assert_not_called()

    def test_resume_legacy_unlimited_reactive_run_requires_explicit_matching_radius(self):
        base, after = native_result(), self.reactive()
        for trial in (base, after):
            trial["service_strategy"].pop("feeder_reuse_radius_miles")
        context = {"preview": False, "bundle": {"metadata": base["configuration"]},
                   "template_service": SimpleNamespace(step_size=.2), "source_hashes": base["source_hashes"]}
        with tempfile.TemporaryDirectory() as directory:
            saved = {}
            for name, trial in (("baseline", base), ("intermodal", after)):
                destination = Path(directory) / name
                destination.mkdir()
                path = destination / "metrics.json"
                path.write_text(json.dumps(trial), encoding="utf-8")
                saved[path] = path.read_bytes()
            with patch("demo.transit_dashboard.experiment.run_trial") as runner:
                with self.assertRaisesRegex(ValueError, "requested settings differ"):
                    run_comparison(context, output_dir=directory, resume=True,
                        intermodal_settings={"feeder_fleet_policy": "reactive_bus_stop"})
                result = run_comparison(context, output_dir=directory, resume=True,
                    intermodal_settings={"feeder_fleet_policy": "reactive_bus_stop", "feeder_reuse_radius_miles": None})
                runner.assert_not_called()
            self.assertIsNone(result["connection_policy"]["feeder_reuse_radius_miles"])
            for path, contents in saved.items():
                self.assertEqual(path.read_bytes(), contents)

    def test_selection_and_wait_cap_keep_historical_meaning(self):
        before, after = native_result(), native_result("intermodal")
        policy = build_comparison(before, after)["connection_policy"]
        self.assertEqual(policy["connection_selection"], "distance_only")
        self.assertIsNone(policy["max_bus_wait_seconds"])
        for trial in (before, after):
            trial["service_strategy"].pop("connection_selection")
            trial["service_strategy"]["max_bus_wait_seconds"] = 1800
        policy = build_comparison(before, after)["connection_policy"]
        self.assertEqual(policy["connection_selection"], "timetable_feasible")
        self.assertEqual(policy["max_bus_wait_seconds"], 1800)
        after["journeys"]["connection_selection"] = "distance_only"
        with self.assertRaisesRegex(ValueError, "connection_selection differ"):
            build_comparison(before, after)

    def test_cli_can_explicitly_reproduce_legacy_time_screening(self):
        with patch("demo.transit_dashboard.experiment.prepare_context", return_value={}), \
             patch("demo.transit_dashboard.compare.run_comparison") as run:
            main(["--connection-selection", "timetable_feasible", "--max-bus-wait-seconds", "1800"])
            settings = run.call_args.kwargs["intermodal_settings"]
            self.assertEqual(settings["connection_selection"], "timetable_feasible")
            self.assertEqual(settings["max_bus_wait_seconds"], 1800)

    def test_recorded_alpha_and_historical_inference_are_distinct(self):
        before, after = native_result(), native_result("intermodal")
        after["journeys"]["microtransit_mileage_reduction_required"] = True
        after["service_strategy"]["feeder_distance_ratio_limit"] = .25
        after["journeys"]["feeder_distance_ratio_limit"] = .25
        policy = build_comparison(before, after)["connection_policy"]
        self.assertEqual(policy["feeder_distance_ratio_limit"], .25)
        self.assertFalse(policy["feeder_distance_ratio_inferred"])
        self.assertIn("0.25 * direct", policy["inequality"])

        del after["service_strategy"]["feeder_distance_ratio_limit"]
        del after["journeys"]["feeder_distance_ratio_limit"]
        policy = build_comparison(before, after)["connection_policy"]
        self.assertEqual(policy["feeder_distance_ratio_limit"], 1)
        self.assertTrue(policy["feeder_distance_ratio_inferred"])
        del after["journeys"]["microtransit_mileage_reduction_required"]
        policy = build_comparison(before, after)["connection_policy"]
        self.assertIsNone(policy["feeder_distance_ratio_limit"])
        self.assertFalse(policy["feeder_distance_ratio_inferred"])

    def test_disagreeing_recorded_alpha_is_rejected(self):
        after = native_result("intermodal")
        after["journeys"].update(microtransit_mileage_reduction_required=True,
                                  feeder_distance_ratio_limit=.25)
        with self.assertRaisesRegex(ValueError, "ratios differ"):
            build_comparison(native_result(), after)
        after["configuration"]["service_strategy"] = dict(after["service_strategy"])
        del after["configuration"]["service_strategy"]["feeder_distance_ratio_limit"]
        with self.assertRaisesRegex(ValueError, "strategies differ"):
            build_comparison(native_result(), after)

    def test_cli_forwards_alpha_default_and_override_and_rejects_invalid(self):
        for arguments, expected in (([], .5), (["--feeder-distance-ratio", "1"], 1),
                                    (["--feeder-distance-ratio", "0"], 0)):
            with self.subTest(arguments=arguments), \
                 patch("demo.transit_dashboard.experiment.prepare_context", return_value={}), \
                 patch("demo.transit_dashboard.compare.run_comparison") as run:
                main(arguments)
                self.assertEqual(run.call_args.kwargs["intermodal_settings"]["feeder_distance_ratio_limit"], expected)
                self.assertEqual(run.call_args.kwargs["intermodal_settings"]["connection_selection"], "distance_only")
                self.assertIsNone(run.call_args.kwargs["intermodal_settings"]["max_bus_wait_seconds"])
        for value in ("-0.1", "1.01", "nan", "inf"):
            with self.subTest(value=value), patch("sys.stderr", new_callable=io.StringIO), \
                 patch("demo.transit_dashboard.experiment.prepare_context") as prepare:
                with self.assertRaises(SystemExit):
                    main(["--feeder-distance-ratio", value])
                prepare.assert_not_called()

    def test_saving_policy_is_not_retroactively_claimed_for_old_results(self):
        before, after = native_result(), native_result("intermodal")
        self.assertIsNone(build_comparison(before, after)["connection_policy"]["requires_microtransit_mileage_reduction"])
        after["journeys"]["microtransit_mileage_reduction_required"] = True
        current = build_comparison(before, after)
        self.assertTrue(current["connection_policy"]["requires_microtransit_mileage_reduction"])
        self.assertFalse(current["connection_policy"]["bus_mileage_in_savings"])
    def observed(self, mode):
        result = native_result(mode)
        result["configuration"].update(bus_supply_mode="observed_replay", gps_gap_policy="timetable", service_timezone="America/Chicago")
        result["source_hashes"].update(observed_bus="gps-bundle", observed_bus_analysis="gps-analysis")
        return result

    def test_observed_supply_is_paired_and_legacy_results_keep_their_meaning(self):
        old = build_comparison(native_result(), native_result("intermodal"))
        self.assertEqual(old["common_settings"]["bus_supply_mode"], "gtfs_native")
        self.assertTrue(old["legacy_supply_metadata_inferred"])
        self.assertIn("Native bus charging", " ".join(old["limitations"]))
        before, after = self.observed("door_to_door"), self.observed("intermodal")
        replay = build_comparison(before, after)
        self.assertFalse(replay["legacy_supply_metadata_inferred"])
        self.assertIn("not simulated", " ".join(replay["limitations"]))
        self.assertEqual(replay["bus_supply"]["gps_gap_policy"], "timetable")
        after["configuration"]["gps_gap_policy"] = "unavailable"
        with self.assertRaisesRegex(ValueError, "differ"):
            build_comparison(before, after)
        after["configuration"]["gps_gap_policy"] = "timetable"
        del after["source_hashes"]["observed_bus"]
        with self.assertRaisesRegex(ValueError, "GPS source/analysis"):
            build_comparison(before, after)

    def test_cli_defaults_to_automatic_date_and_forwards_supply_options(self):
        with patch("demo.transit_dashboard.experiment.prepare_context", return_value={}) as prepare, \
             patch("demo.transit_dashboard.compare.run_comparison"):
            main(["--bus-supply", "observed", "--gps-gap-policy", "unavailable", "--bus-gps-path", "gps.json.gz"])
        self.assertIsNone(prepare.call_args.kwargs["service_date"])
        self.assertEqual(prepare.call_args.kwargs["bus_supply"], "observed")
        self.assertEqual(prepare.call_args.kwargs["gps_gap_policy"], "unavailable")
        self.assertEqual(prepare.call_args.kwargs["bus_gps_path"], Path("gps.json.gz"))

    def test_original_journeys_not_transfer_legs_define_service_and_wait(self):
        before, after = native_result(), native_result("intermodal")
        after["microtransit"]["total_vehicle_mileage_miles"] = 15.
        result = build_comparison(before, after)
        rows = {row["metric"]: row for row in result["metrics"]}
        self.assertEqual(rows["served_passengers"]["intermodal"], 2)
        self.assertEqual(rows["average_waiting_time_seconds"]["intermodal"], 3)
        self.assertEqual(rows["total_vacant_time_seconds"]["intermodal"], 2)
        self.assertEqual(rows["total_vehicle_mileage_miles"]["difference"], -5.)
        self.assertEqual(rows["total_vehicle_mileage_miles"]["percent_change"], -25.)
        self.assertEqual(result["outcomes"]["intermodal"]["direct_fallback_request_percent"], 50.)
        self.assertEqual(result["outcomes"]["intermodal"]["incomplete_requests"], 1)
        self.assertNotIn("journeys", result["outcomes"]["intermodal"])

    def test_zero_baseline_has_no_infinite_percentage_change(self):
        before, after = native_result(), native_result("intermodal")
        before["microtransit"]["total_deadhead_mileage_miles"] = 0
        row = next(row for row in build_comparison(before, after)["metrics"] if row["metric"] == "total_deadhead_mileage_miles")
        self.assertIsNone(row["percent_change"])
        self.assertEqual(row["difference"], 5)

    def test_bus_abandonment_diagnostic_preserves_original_service_counts(self):
        after = native_result("intermodal")
        after["journeys"]["journeys"][1].update(stage="abandoned", legs=[{"kind": "access"}, {"kind": "bus"}])
        after["journeys"].update(planned_intermodal_requests=2, direct_fallback_requests=0,
                                  abandoned_requests=1, stage_counts={"completed": 1, "abandoned": 1})
        result = build_comparison(native_result(), after)
        self.assertEqual(result["outcomes"]["intermodal"]["abandoned_requests_by_leg"], {"bus": 1})
        self.assertEqual(result["outcomes"]["intermodal"]["served_passengers"], 2)
        self.assertIn("1 bus-wait abandonments", result["findings"][0])

    def test_preview_missing_native_and_unfinished_runs_are_rejected(self):
        for patch in ({"mode": "preview"}, {"native_version": None}, {"at_horizon": False}, {"elapsed_seconds": 1800}):
            after = native_result("intermodal")
            after.update(patch)
            with self.assertRaises(ValueError):
                build_comparison(native_result(), after)
        after = native_result("intermodal")
        after["microtransit"]["available"] = False
        with self.assertRaises(ValueError):
            build_comparison(native_result(), after)

    def test_different_sources_settings_or_od_are_rejected(self):
        for mutate in (lambda r: r["source_hashes"].update(network="changed"),
                       lambda r: r["configuration"].update(taxi_count=21),
                       lambda r: r["journeys"]["journeys"][0].update(origin="different")):
            after = native_result("intermodal")
            mutate(after)
            with self.assertRaises(ValueError):
                build_comparison(native_result(), after)

    def test_leg_inflated_passenger_totals_are_rejected(self):
        after = native_result("intermodal")
        after["journeys"]["served_passengers"] = 4
        with self.assertRaisesRegex(ValueError, "original journeys"):
            build_comparison(native_result(), after)

    def test_runner_pairs_settings_and_requires_explicit_validated_resume(self):
        base = native_result()
        context = {"preview": False, "bundle": {"metadata": {key: base["configuration"][key] for key in ("duration_seconds", "service_date", "start_time")}},
                   "template_service": SimpleNamespace(step_size=.2), "source_hashes": base["source_hashes"]}
        calls = []
        def runner(supplied, **kwargs):
            calls.append(kwargs)
            result = native_result(kwargs["service_strategy"]["mode"])
            destination = kwargs["output_dir"]
            destination.mkdir(parents=True)
            (destination / "metrics.json").write_text(json.dumps(result), encoding="utf-8")
            return result
        with tempfile.TemporaryDirectory() as directory:
            result = run_comparison(context, output_dir=directory, runner=runner)
            self.assertEqual(len(calls), 2)
            left, right = [dict(call) for call in calls]
            left.pop("output_dir"); right.pop("output_dir")
            left.pop("service_strategy"); right.pop("service_strategy")
            self.assertEqual(left, right)
            self.assertTrue((Path(directory) / "comparison.json").is_file())
            self.assertTrue((Path(directory) / "comparison.csv").is_file())
            with self.assertRaisesRegex(ValueError, "not empty"):
                run_comparison(context, output_dir=directory, runner=runner)
            resumed = run_comparison(context, output_dir=directory, runner=runner, resume=True)
            self.assertEqual(len(calls), 2)
            self.assertEqual(result["original_demand_sha256"], resumed["original_demand_sha256"])
            changed = copy.deepcopy(context); changed["source_hashes"]["network"] = "changed"
            with self.assertRaisesRegex(ValueError, "fingerprints changed"):
                run_comparison(changed, output_dir=directory, runner=runner, resume=True)
            with self.assertRaisesRegex(ValueError, "settings differ"):
                run_comparison(context, output_dir=directory, taxi_count=21, runner=runner, resume=True)

    def test_partial_trial_is_not_overwritten_even_with_resume(self):
        base = native_result()
        context = {"preview": False, "bundle": {"metadata": base["configuration"]},
                   "template_service": SimpleNamespace(step_size=.2), "source_hashes": base["source_hashes"]}
        with tempfile.TemporaryDirectory() as directory:
            trial = Path(directory) / "baseline"
            trial.mkdir()
            (trial / "failure.json").write_text("{}")
            with self.assertRaisesRegex(ValueError, "incomplete or unverified"):
                run_comparison(context, output_dir=directory, resume=True)


if __name__ == "__main__":
    unittest.main()
