import copy
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from demo.transit_dashboard.experiment import source_fingerprints, prepare_context, bus_supply_settings, file_sha256


class FingerprintTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def inputs(self, name):
        folder = self.root / name
        folder.mkdir()
        for filename, contents in {"network.xml": "network", "annual.json": "demand", "gtfs.zip": "schedule",
                                   "Data.properties.A": "native properties"}.items():
            (folder / filename).write_text(contents)
        for prefix in ("chargers", "zones"):
            for suffix in (".csv", ".shp", ".shx", ".dbf", ".prj"):
                (folder / (prefix + suffix)).write_text(prefix + suffix)
        config = SimpleNamespace(template="A", thin_run_data_source=folder, charging_station_file=folder / "chargers",
            zone_file=folder / "zones", sim_dir=f"/{name}/sim", repast_plugin_dir=f"/{name}/plugins",
            sim_step_size=.2, random_seeds=[42], simulation_stop_time=1441, name=name)
        bundle = {"metadata": {"sources": [
            {"kind": "demand_model", "path": str(folder / "annual.json")},
            {"kind": "fixed_transit", "path": str(folder / "gtfs.zip")}]}}
        return config, bundle, folder / "network.xml"

    def test_relocated_identical_inputs_and_transient_controls_keep_fingerprint(self):
        first, second = self.inputs("first"), self.inputs("second")
        second[0].random_seeds = [99]
        second[0].simulation_stop_time = 10081
        self.assertEqual(source_fingerprints(*first), source_fingerprints(*second))

    def test_contents_behavior_and_native_image_changes_are_detected(self):
        values = self.inputs("inputs")
        original = source_fingerprints(*values, native={"image": "image@sha256:one"})
        changed = copy.deepcopy(values[0]); changed.sim_step_size = .1
        self.assertNotEqual(original["runtime_config"], source_fingerprints(changed, *values[1:])["runtime_config"])
        Path(values[0].zone_file).with_suffix(".csv").write_text("changed capacity")
        self.assertNotEqual(original["zone_data"], source_fingerprints(*values)["zone_data"])
        self.assertNotEqual(original["native_image"], source_fingerprints(*values, native={"image": "image@sha256:two"})["native_image"])

    def test_demo_adapters_selector_and_native_bounds_are_part_of_behavior_fingerprint(self):
        values = self.inputs("reactive")
        original = source_fingerprints(*values)
        for filename in ("client.py", "launch.py", "transit_reactive_fleet.py", "matching_bounds.py"):
            def changed_hash(path):
                return "changed-selector-or-bound" if Path(path).name == filename else file_sha256(path)
            with self.subTest(filename=filename), \
                 patch("demo.transit_dashboard.experiment.file_sha256", side_effect=changed_hash):
                changed = source_fingerprints(*values)
            self.assertNotEqual(original["orchestration"], changed["orchestration"])
            self.assertEqual(original["network"], changed["network"])

    def test_observed_source_analysis_gap_policy_and_composite_native_patch_are_bound(self):
        config, bundle, network = self.inputs("observed")
        gps = network.with_name("observed.json.gz")
        gps.write_bytes(b"observed supply")
        bundle["metadata"]["sources"].append({"kind": "observed_bus", "path": str(gps)})
        bundle["metadata"]["bus_supply"] = {"mode": "observed_replay", "gap_policy": "timetable", "timezone": "America/Chicago"}
        with patch("demo.transit_dashboard.microtransit_runtime.native_patch_sha256", return_value="composite-java-and-patcher") as native:
            first = source_fingerprints(config, bundle, network)
        native.assert_called_once_with()
        self.assertEqual(first["native_patch"], "composite-java-and-patcher")
        self.assertIn("observed_bus_analysis", first)
        gps.write_bytes(b"different supply")
        second = source_fingerprints(config, bundle, network)
        self.assertNotEqual(first["observed_bus"], second["observed_bus"])
        bundle["metadata"]["bus_supply"]["gap_policy"] = "unavailable"
        third = source_fingerprints(config, bundle, network)
        self.assertNotEqual(second["bus_supply"], third["bus_supply"])

    def test_prepare_context_passes_auto_date_and_explicit_supply_options(self):
        config, bundle, network = self.inputs("context")
        config.network_file = str(network)
        template = SimpleNamespace(road_index={}, step_size=.2)
        with patch("demo.transit_dashboard.experiment.read_run_config", return_value=config), \
             patch("demo.transit_dashboard.experiment.prepare_bundled_network", return_value=network), \
             patch("demo.transit_dashboard.experiment.prepare_bundled_charging"), \
             patch("demo.transit_dashboard.experiment.TransitService", return_value=template), \
             patch("demo.transit_dashboard.experiment.load_baseline", return_value=bundle) as load, \
             patch("demo.transit_dashboard.experiment.source_fingerprints", return_value={}):
            prepare_context(preview=True, bus_supply="observed", gps_gap_policy="unavailable", bus_gps_path="gps.json.gz")
        self.assertIsNone(load.call_args.kwargs["service_date"])
        self.assertEqual(load.call_args.kwargs["bus_supply"], "observed")
        self.assertEqual(load.call_args.kwargs["gps_gap_policy"], "unavailable")
        self.assertEqual(load.call_args.kwargs["bus_gps_path"], "gps.json.gz")
        self.assertEqual(bus_supply_settings({})["bus_supply_mode"], "gtfs_native")


if __name__ == "__main__":
    unittest.main()
