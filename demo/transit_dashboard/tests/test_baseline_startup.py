"""Baseline startup validates inputs and preserves existing simulators."""
import io
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from demo.transit_dashboard import __main__ as dashboard
from demo.transit_dashboard.helpers.transit import TransitService


class BaselineStartupTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.network = Path(self.temp.name) / "network.xml"
        self.network.write_text("<net/>")
        self.config = SimpleNamespace(network_file=str(self.network), sim_step_size=0.2)
        profile_patch = patch.object(dashboard, "load_calibrated_profile", return_value={"status": "pending_targets"})
        self.profile_loader = profile_patch.start()
        self.addCleanup(profile_patch.stop)
        # These fixtures exercise the ordinary/legacy calibrated baseline. A
        # published weekday reference must not replace their mocked profiles.
        # Weekday reference loading and defaults have their own tests.
        weekday_patch = patch("demo.transit_dashboard.weekday_profile.load_weekday_profile", return_value=None)
        weekday_patch.start()
        self.addCleanup(weekday_patch.stop)

    def test_missing_live_baseline_fails_before_simulator_cleanup(self):
        service, server = Mock(), Mock()
        with patch.object(sys, "argv", ["transit_dashboard"]), \
             patch.object(dashboard, "make_server", return_value=server), \
             patch.object(dashboard, "read_run_config", return_value=self.config), \
             patch.object(dashboard, "TransitService", return_value=service), \
             patch("demo.transit_dashboard.baseline.load_baseline", side_effect=ValueError("missing source")), \
             patch("utils.simulation_launch.clear_all") as clear, \
             patch.object(dashboard, "serve") as serve, \
             patch("sys.stderr", new_callable=io.StringIO):
            with self.assertRaises(SystemExit) as caught:
                dashboard.main()
        self.assertEqual(caught.exception.code, 2)
        clear.assert_not_called()
        serve.assert_not_called()
        server.server_close.assert_called_once()

    def test_missing_preview_baseline_is_explicit_and_has_empty_demand(self):
        service = Mock()
        with patch.object(sys, "argv", ["transit_dashboard", "--preview"]), \
             patch.object(dashboard, "make_server"), \
             patch.object(dashboard, "read_run_config", return_value=self.config), \
             patch.object(dashboard, "TransitService", return_value=service), \
             patch("demo.transit_dashboard.baseline.load_baseline", side_effect=ValueError("missing source")), \
             patch.object(dashboard, "serve") as serve, \
             patch("sys.stdout", new_callable=io.StringIO):
            dashboard.main()
        service.set_demand.assert_called_once_with({"mode": "events", "events": [], "max_wait_seconds": 600})
        self.assertEqual(service.baseline_metadata["status"], "unavailable")
        self.assertIn("missing source", service.baseline_metadata["message"])
        serve.assert_called_once()

    def test_baseline_cli_selection_and_fleet_are_used(self):
        bundle = {"metadata": {"suggested_taxi_count": 14}}
        service = Mock()
        with patch.object(sys, "argv", ["transit_dashboard", "--preview", "--transit-data", self.temp.name,
                                      "--service-date", "2023-06-02", "--start-time", "07:00", "--duration-hours", "2", "--route-id", "5"]), \
             patch.object(dashboard, "make_server"), \
             patch.object(dashboard, "read_run_config", return_value=self.config), \
             patch.object(dashboard, "TransitService", return_value=service), \
             patch("demo.transit_dashboard.baseline.load_baseline", return_value=bundle) as load, \
             patch.object(dashboard, "serve"), patch("sys.stdout", new_callable=io.StringIO):
            dashboard.main()
        load.assert_called_once_with(self.network, service.road_index, data_root=Path(self.temp.name),
                                     service_date="2023-06-02", start_time="07:00", duration_seconds=7200, route_id="5",
                                     bus_supply="auto", gps_gap_policy="timetable", bus_gps_path=None)
        service.set_baseline.assert_called_once_with(bundle)
        self.assertEqual(service.default_taxi_count, 14)

    def profile(self):
        return {"status": "calibrated", "targets": {"demand_model": {"filename": "calibration_demand_model.json"}},
                "parameters": {"taxi_count": 20, "max_wait_seconds": 5400, "dispatch_interval_seconds": 15,
                               "demand_seed": 17, "demand_multiplier": 1.25, "fleet_placement_policy": "annual_origin_weighted",
                               "dispatch_policy": "oldest_request_nearest_available", "reservation_lookahead_seconds": 0},
                "calibration_seeds": [123], "period": {"duration_seconds": 86400}}

    def run_profile_preview(self, extra=(), loader=None, service=None, profile_value=None, fingerprints=None):
        if service is None:
            service = Mock()
            service.demand = {}
        bundle = {"annual_model": {}, "metadata": {"suggested_taxi_count": 300}}
        selected = profile_value or self.profile()
        self.profile_loader.return_value = selected
        self.profile_loader.side_effect = loader
        with patch.object(sys, "argv", ["transit_dashboard", "--preview", *extra]), \
             patch.object(dashboard, "make_server"), \
             patch.object(dashboard, "read_run_config", return_value=self.config), \
             patch.object(dashboard, "TransitService", return_value=service) as service_type, \
             patch("demo.transit_dashboard.baseline.load_baseline", return_value=bundle) as load, \
             patch("demo.transit_dashboard.experiment.source_fingerprints", return_value=fingerprints or {"network": "hash"}), \
             patch.object(dashboard, "serve"), patch("sys.stdout", new_callable=io.StringIO):
            service_type._validate_simulation_seed = TransitService._validate_simulation_seed
            dashboard.main()
        return service, load, selected

    def test_valid_profile_uses_calibration_model_and_fitted_controls(self):
        service, load, selected = self.run_profile_preview()
        self.assertEqual(load.call_args.kwargs["annual_model_path"],
                         dashboard.BASELINE_DATA / "paratransit_process/calibration_demand_model.json")
        service.set_demand_model.assert_called_once_with({"seed": 17, "multiplier": 1.25})
        self.assertEqual(service.default_taxi_count, 20)
        self.assertEqual(service.demand["max_wait_seconds"], 5400)
        self.assertEqual(service.refresh_interval_seconds, 15)
        service.set_reservation_lookahead.assert_called_once_with(0)
        self.assertEqual(service.simulation_seed, 123)
        self.assertEqual(self.config.random_seeds, [123])
        service.set_calibration_profile.assert_called_once_with(selected)
        # The historical fit covers one day; default dashboard remains seven.
        self.assertEqual(load.call_args.kwargs["duration_seconds"], 7 * 86400)

    def test_feeder_ratio_cli_default_override_and_validation(self):
        service, _, _ = self.run_profile_preview()
        self.assertEqual(service.set_service_strategy.call_args.args[0]["feeder_distance_ratio_limit"], .5)
        service, _, _ = self.run_profile_preview(extra=("--service-strategy", "intermodal", "--feeder-distance-ratio", "1"))
        self.assertEqual(service.set_service_strategy.call_args.args[0]["feeder_distance_ratio_limit"], 1)
        for value in ("-0.1", "1.01", "nan", "inf"):
            with self.subTest(value=value), patch.object(sys, "argv", ["transit_dashboard", "--preview", "--feeder-distance-ratio", value]), \
                 patch.object(dashboard, "make_server") as make_server, patch("sys.stderr", new_callable=io.StringIO):
                with self.assertRaises(SystemExit):
                    dashboard.main()
                make_server.assert_not_called()

    def test_dashboard_feeder_fleet_default_override_and_invalid_choice(self):
        service, _, _ = self.run_profile_preview(extra=("--service-strategy", "intermodal"))
        self.assertEqual(service.set_service_strategy.call_args.args[0]["feeder_fleet_policy"], "reactive_bus_stop")
        service, _, _ = self.run_profile_preview(extra=("--feeder-fleet-policy", "shared"))
        self.assertEqual(service.set_service_strategy.call_args.args[0]["feeder_fleet_policy"], "shared")
        with patch.object(sys, "argv", ["transit_dashboard", "--preview", "--feeder-fleet-policy", "teleport"]), \
             patch.object(dashboard, "make_server") as make_server, patch("sys.stderr", new_callable=io.StringIO):
            with self.assertRaises(SystemExit) as caught:
                dashboard.main()
            self.assertEqual(caught.exception.code, 2)
            make_server.assert_not_called()

    def test_dashboard_reuse_radius_default_override_unlimited_and_validation(self):
        service, _, _ = self.run_profile_preview()
        self.assertEqual(service.set_service_strategy.call_args.args[0]["feeder_reuse_radius_miles"], 5)
        for value, expected in (("0", 0), ("100", 100), ("2.5", 2.5), ("unlimited", None), ("none", None)):
            with self.subTest(value=value):
                service, _, _ = self.run_profile_preview(extra=("--feeder-reuse-radius-miles", value))
                self.assertEqual(service.set_service_strategy.call_args.args[0]["feeder_reuse_radius_miles"], expected)
        for value in ("-1", "100.01", "nan", "inf", "invalid"):
            with self.subTest(value=value), patch.object(sys, "argv", ["transit_dashboard", "--preview", "--feeder-reuse-radius-miles", value]), \
                 patch.object(dashboard, "make_server") as make_server, patch("sys.stderr", new_callable=io.StringIO):
                with self.assertRaises(SystemExit):
                    dashboard.main()
                make_server.assert_not_called()

    def test_default_date_is_selected_by_supply_and_explicit_gps_options_pass_through(self):
        _, default_load, _ = self.run_profile_preview(extra=("--ignore-calibration-profile",))
        self.assertIsNone(default_load.call_args.kwargs["service_date"])
        self.assertEqual(default_load.call_args.kwargs["bus_supply"], "auto")
        _, selected_load, _ = self.run_profile_preview(extra=("--ignore-calibration-profile",
            "--bus-supply", "observed", "--gps-gap-policy", "unavailable", "--bus-gps-path", "custom.json.gz"))
        self.assertEqual(selected_load.call_args.kwargs["bus_supply"], "observed")
        self.assertEqual(selected_load.call_args.kwargs["gps_gap_policy"], "unavailable")
        self.assertEqual(selected_load.call_args.kwargs["bus_gps_path"], Path("custom.json.gz"))

    def test_explicit_cli_controls_override_recorded_profile_values(self):
        service, _, selected = self.run_profile_preview(["--taxi-count", "7", "--max-wait-seconds", "1200",
            "--dispatch-interval-seconds", "60", "--demand-seed", "0", "--demand-multiplier", "0.5",
            "--simulation-seed", "9", "--reservation-lookahead-seconds", "1200"])
        service.set_demand_model.assert_called_once_with({"seed": 0, "multiplier": .5})
        self.assertEqual(service.default_taxi_count, 7)
        self.assertEqual(service.demand["max_wait_seconds"], 1200)
        self.assertEqual(service.refresh_interval_seconds, 60)
        self.assertEqual([call.args[0] for call in service.set_reservation_lookahead.call_args_list], [0, 1200])
        self.assertEqual(service.simulation_seed, 9)
        # The service compares these current values with the unchanged proof.
        service.set_calibration_profile.assert_called_once_with(selected)

    def test_positive_profile_and_cli_horizons_initialize_the_actual_reservation_helper(self):
        for extra, expected in (([], 600), (["--reservation-lookahead-seconds", "1200"], 1200)):
            with self.subTest(extra=extra):
                service = TransitService(step_size=.2)
                events = [{"time_seconds": 1800, "mode": "taxi", "passengers": 1,
                           "origin": "a", "destination": "b"}]
                # Install a minimal event baseline; this test exercises startup
                # wiring and the real setter, without loading the road network.
                service.set_baseline = Mock(side_effect=lambda bundle: setattr(service, "demand",
                    {"mode": "events", "events": events, "max_wait_seconds": 3600}))
                service.set_demand_model = Mock()
                service.set_calibration_profile = Mock()
                selected = self.profile()
                selected["parameters"]["reservation_lookahead_seconds"] = 600
                self.run_profile_preview(extra, service=service, profile_value=selected)
                self.assertEqual(service.reservation_lookahead_seconds, expected)
                self.assertEqual(service._reservations.seconds, expected)
                self.assertIs(service._reservations.events, events)
                self.assertEqual(service._reservations.upcoming(1800 - expected), [(0, events[0])])

    def test_stale_profile_falls_back_to_ordinary_annual_model_without_fitted_parameters(self):
        service, load, _ = self.run_profile_preview(loader=[self.profile(), {"status": "unvalidated", "message": "Source changed"}])
        self.assertEqual(load.call_count, 2)
        self.assertIn("annual_model_path", load.call_args_list[0].kwargs)
        self.assertNotIn("annual_model_path", load.call_args_list[1].kwargs)
        service.set_demand_model.assert_called_once_with({"seed": 42, "multiplier": 1})
        self.assertEqual(service.default_taxi_count, 300)
        self.assertEqual(service.calibration_run["status"], "unvalidated")
        service.set_calibration_profile.assert_not_called()

    def test_profile_opt_out_uses_ordinary_baseline(self):
        service, load, _ = self.run_profile_preview(["--ignore-calibration-profile"])
        self.profile_loader.assert_not_called()
        self.assertNotIn("annual_model_path", load.call_args.kwargs)
        service.set_demand_model.assert_called_once_with({"seed": 42, "multiplier": 1})

    def test_explicit_annual_model_is_used_without_a_promoted_profile(self):
        path = Path(self.temp.name) / "explicit-model.json"
        service, load, _ = self.run_profile_preview(["--annual-model", str(path)],
            profile_value={"status": "pending_targets", "message": "No recorded fit"})
        load.assert_called_once()
        self.assertEqual(load.call_args.kwargs["annual_model_path"], path)
        service.set_demand_model.assert_called_once_with({"seed": 42, "multiplier": 1})
        service.set_calibration_profile.assert_not_called()
        self.assertEqual(service.calibration_run["status"], "pending_targets")

    def test_explicit_annual_model_takes_precedence_and_stale_proof_does_not_restore_fitted_controls(self):
        path = Path(self.temp.name) / "different-model.json"
        def loader(profile_path, **kwargs):
            if not kwargs:
                return self.profile()
            self.assertEqual(kwargs["source_hashes"]["demand_model"], "different-model-hash")
            return {"status": "unvalidated", "message": "Calibrated demand_model source hash is stale"}
        service, load, _ = self.run_profile_preview(["--annual-model", str(path)], loader=loader,
            fingerprints={"network": "hash", "demand_model": "different-model-hash"})
        self.assertEqual(load.call_count, 2)
        self.assertTrue(all(call.kwargs["annual_model_path"] == path for call in load.call_args_list))
        service.set_demand_model.assert_called_once_with({"seed": 42, "multiplier": 1})
        self.assertEqual(service.default_taxi_count, 300)
        self.assertNotIn("max_wait_seconds", service.demand)
        service.set_reservation_lookahead.assert_not_called()
        service.set_calibration_profile.assert_not_called()
        self.assertEqual(service.calibration_run["status"], "unvalidated")
        self.assertIn("demand_model", service.calibration_run["message"])

    def test_explicit_model_with_matching_fingerprint_can_retain_validated_settings(self):
        path = Path(self.temp.name) / "matching-model-in-other-location.json"
        service, load, selected = self.run_profile_preview(["--annual-model", str(path)])
        load.assert_called_once()
        self.assertEqual(load.call_args.kwargs["annual_model_path"], path)
        service.set_calibration_profile.assert_called_once_with(selected)
        self.assertEqual(service.default_taxi_count, selected["parameters"]["taxi_count"])

    def test_explicit_model_with_profile_opt_out_stays_selected(self):
        path = Path(self.temp.name) / "explicit-unvalidated-model.json"
        service, load, _ = self.run_profile_preview(["--annual-model", str(path), "--ignore-calibration-profile"])
        self.profile_loader.assert_not_called()
        self.assertEqual(load.call_args.kwargs["annual_model_path"], path)
        service.set_calibration_profile.assert_not_called()

    def test_explicit_annual_model_cannot_be_silently_ignored_by_synthetic_mode(self):
        with patch.object(sys, "argv", ["transit_dashboard", "--preview", "--synthetic",
                                      "--annual-model", "model.json"]), \
             patch.object(dashboard, "make_server") as server, \
             patch("sys.stderr", new_callable=io.StringIO) as errors:
            with self.assertRaises(SystemExit) as caught:
                dashboard.main()
        self.assertEqual(caught.exception.code, 2)
        self.assertIn("Annual demand controls require the baseline", errors.getvalue())
        server.assert_not_called()

    def test_busy_simulator_port_never_stops_existing_containers(self):
        from demo.transit_dashboard import microtransit_runtime
        service = Mock()
        with patch.object(sys, "argv", ["transit_dashboard", "--synthetic"]), \
             patch.object(dashboard, "make_server"), \
             patch.object(dashboard, "read_run_config", return_value=self.config), \
             patch.object(dashboard, "TransitService", return_value=service), \
             patch.object(dashboard, "load_first_route", return_value=None), \
             patch.object(dashboard, "mounted_network_path", return_value="/network.xml"), \
             patch.object(microtransit_runtime, "prepare_microtransit_runtime", return_value={"verified": True}), \
             patch.object(dashboard, "ensure_launch_port_available", side_effect=RuntimeError("Port occupied")), \
             patch("utils.simulation_launch.clear_all") as clear, \
             patch("demo.transit_dashboard.helpers.launch.run_simulation_in_docker") as launch, \
             patch("sys.stderr", new_callable=io.StringIO):
            with self.assertRaises(SystemExit):
                dashboard.main()
        clear.assert_not_called()
        launch.assert_not_called()


if __name__ == "__main__":
    unittest.main()
