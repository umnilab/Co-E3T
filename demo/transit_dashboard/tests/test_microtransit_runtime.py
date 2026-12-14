import hashlib
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import zipfile

from demo.transit_dashboard import microtransit_runtime as runtime


class RuntimeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.patch_dir = self.root / "patch"
        self.patch_dir.mkdir()
        script = self.patch_dir / "patch_runtime.py"
        script.write_text("# fixture")
        self.patch_hash = hashlib.sha256(script.read_bytes()).hexdigest()
        self.image_id = "sha256:" + "a" * 64
        self.directory = self.root / ("a" * 16 + "-" + self.patch_hash[:16])
        self.filename = self.directory / "mets_r/mobility/ElectricTaxi.class"
        self.filename.parent.mkdir(parents=True)
        self.filename.write_bytes(b"verified-class-fixture")
        self.manifest = {"image_id": self.image_id, "patch_sha256": self.patch_hash,
                         "verified_capacity": 6, "verified_metrics_version": 1, "verified_endpoint_index_version": 1,
                         "verified_idle_lane_version": 1,
                         "verified_bus_schedule_version": 1,
                         "verified_intermodal_version": 1,
                         "verified_external_demand_fast_path_version": 1,
                         "verified_empty_road_fast_path_version": 1,
                         "verified_zone_field_mask_version": 1,
                         "verified_observed_bus_version": 1,
                         "verified_idle_parking_version": 1,
                         "verified_reactive_fleet_version": 1,
                         "verified_zone_endpoint_version": 1,
                         "verified_taxi_spawn_eligibility_version": 1,
                         "verified_route_error_version": 1,
                         "verified_zone_lazy_field_mask_version": 1,
                         "verified_taxi_pickup_endpoint_version": 1,
                         "classes": {"mets_r/mobility/ElectricTaxi.class":
                             hashlib.sha256(self.filename.read_bytes()).hexdigest()}}
        self.write_manifest()

    def write_manifest(self):
        (self.directory / "manifest.json").write_text(json.dumps(self.manifest))

    def test_corrupt_or_unverified_cache_is_rejected(self):
        self.assertTrue(runtime._verified_classes(self.directory, self.image_id, self.patch_hash))
        self.filename.write_bytes(b"changed")
        self.assertIsNone(runtime._verified_classes(self.directory, self.image_id, self.patch_hash))
        self.manifest["verified_capacity"] = 4
        self.write_manifest()
        self.assertIsNone(runtime._verified_classes(self.directory, self.image_id, self.patch_hash))

    def test_manifest_cannot_escape_cache_or_mount_unrelated_files(self):
        for name in ("../../elsewhere.class", "other/Unexpected.class", "mets_r/config.json"):
            self.manifest["classes"] = {name: "unused"}
            self.write_manifest()
            self.assertIsNone(runtime._verified_classes(self.directory, self.image_id, self.patch_hash))

    def test_cache_without_verified_idle_lane_correction_is_rejected(self):
        self.manifest.pop("verified_idle_lane_version")
        self.write_manifest()
        self.assertIsNone(runtime._verified_classes(self.directory, self.image_id, self.patch_hash))

    def test_cache_without_verified_future_bus_timetables_is_rejected(self):
        self.manifest.pop("verified_bus_schedule_version")
        self.write_manifest()
        self.assertIsNone(runtime._verified_classes(self.directory, self.image_id, self.patch_hash))

    def test_cache_without_intermodal_or_external_demand_proof_is_rejected(self):
        for key in ("verified_intermodal_version", "verified_external_demand_fast_path_version", "verified_empty_road_fast_path_version", "verified_zone_field_mask_version", "verified_observed_bus_version", "verified_idle_parking_version", "verified_reactive_fleet_version", "verified_zone_endpoint_version", "verified_taxi_spawn_eligibility_version", "verified_route_error_version", "verified_zone_lazy_field_mask_version", "verified_taxi_pickup_endpoint_version"):
            version = self.manifest.pop(key)
            self.write_manifest()
            self.assertIsNone(runtime._verified_classes(self.directory, self.image_id, self.patch_hash))
            self.manifest[key] = version

    def test_verified_cache_pins_image_and_preserves_existing_runtime_arguments(self):
        digest = "example/metsr@sha256:" + "b" * 64
        config = SimpleNamespace(sim_dir="/home/METS_R/", repast_plugin_dir="/plugins/",
                                 docker_image="example/metsr:latest", docker_args=["--cpus", "2"],
                                 java_classpath_prepend=["/existing/extension.jar"])
        with patch.object(runtime, "PATCH_DIR", self.patch_dir), patch.object(runtime, "CACHE_ROOT", self.root), \
             patch.object(runtime, "_run", side_effect=["pulled", json.dumps([{"Id": self.image_id, "RepoDigests": [digest]}])]) as run:
            proof = runtime.prepare_microtransit_runtime(config)
        self.assertEqual(run.call_count, 2)
        self.assertTrue(proof["verified"])
        self.assertEqual(proof["patch_sha256"], self.patch_hash)
        self.assertEqual(proof["endpoint_index_version"], 1)
        self.assertEqual(proof["idle_lane_version"], 1)
        self.assertEqual(proof["bus_schedule_version"], 1)
        self.assertEqual(proof["intermodal_version"], 1)
        self.assertEqual(proof["external_demand_fast_path_version"], 1)
        self.assertEqual(proof["empty_road_fast_path_version"], 1)
        self.assertEqual(proof["zone_field_mask_version"], 1)
        self.assertEqual(proof["observed_bus_version"], 1)
        self.assertEqual(proof["idle_parking_version"], 1)
        self.assertEqual(config.docker_image, digest)
        self.assertEqual(config.docker_args[:2], ["--cpus", "2"])
        self.assertEqual(len(config.docker_args), 4)
        self.assertIn("target=/transit-extension/runtime.jar,readonly", config.docker_args[-1])
        self.assertEqual(config.java_classpath_prepend,
                         ["/transit-extension/runtime.jar", "/existing/extension.jar"])
        with zipfile.ZipFile(self.directory / "runtime.jar") as archive:
            self.assertEqual(archive.namelist(), ["mets_r/mobility/ElectricTaxi.class"])
            self.assertEqual(archive.read(archive.namelist()[0]), self.filename.read_bytes())

    def test_archive_reuse_checks_exact_classes_and_preserves_valid_mount(self):
        classes = runtime._verified_classes(self.directory, self.image_id, self.patch_hash)
        archive_path = runtime._runtime_jar(self.directory, classes)
        first_stat = archive_path.stat()
        self.assertEqual(runtime._runtime_jar(self.directory, classes), archive_path)
        self.assertEqual(archive_path.stat().st_mtime_ns, first_stat.st_mtime_ns)
        with zipfile.ZipFile(archive_path, "a") as archive:
            archive.writestr("mets_r/Unexpected.class", b"unverified")
        runtime._runtime_jar(self.directory, classes)
        with zipfile.ZipFile(archive_path) as archive:
            self.assertEqual(archive.namelist(), ["mets_r/mobility/ElectricTaxi.class"])
        archive_path.write_bytes(b"broken zip")
        runtime._runtime_jar(self.directory, classes)
        with zipfile.ZipFile(archive_path) as archive:
            self.assertEqual(archive.read(archive.namelist()[0]), self.filename.read_bytes())

    def test_archive_replaces_stale_class_bytes(self):
        classes = runtime._verified_classes(self.directory, self.image_id, self.patch_hash)
        archive_path = runtime._runtime_jar(self.directory, classes)
        with zipfile.ZipFile(archive_path, "w") as archive:
            archive.writestr("mets_r/mobility/ElectricTaxi.class", b"stale class")
        runtime._runtime_jar(self.directory, classes)
        with zipfile.ZipFile(archive_path) as archive:
            self.assertEqual(archive.read(archive.namelist()[0]), self.filename.read_bytes())

    def test_every_native_helper_changes_the_cache_fingerprint(self):
        first = runtime.native_patch_sha256(self.patch_dir)
        helper = self.patch_dir / "observed_bus_patch.py"
        helper.write_text("# observed version 1", encoding="utf-8")
        second = runtime.native_patch_sha256(self.patch_dir)
        self.assertNotEqual(first, second)
        helper.write_text("# observed version 2", encoding="utf-8")
        third = runtime.native_patch_sha256(self.patch_dir)
        self.assertNotEqual(second, third)
        (self.patch_dir / "__pycache__").mkdir()
        (self.patch_dir / "__pycache__" / "helper.pyc").write_bytes(b"cache")
        self.assertEqual(third, runtime.native_patch_sha256(self.patch_dir))


if __name__ == "__main__":
    unittest.main()
