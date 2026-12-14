"""Integrity and isolation of the portable modeled charging infrastructure."""
import csv
import hashlib
import json
import struct
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from demo.transit_dashboard import charging_data


class ChargingBundleTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.bundle = self.root / "bundle"
        self.bundle.mkdir()
        self.manifest_path = self.bundle / "manifest.json"
        self.target = self.root / "data" / "managed_chargers"
        self.files = {}
        for extension in (".shp", ".dbf", ".shx", ".prj", ".csv"):
            source = self.bundle / ("source" + extension)
            content = ("verified source " + extension).encode()
            source.write_bytes(content)
            self.files[extension] = {"file": source.name, "bytes": len(content),
                                     "sha256": hashlib.sha256(content).hexdigest()}
        self.manifest_path.write_text(json.dumps({"files": self.files}))

    def prepare(self):
        with patch.object(charging_data, "DEFAULT_CHARGING_PATH", self.target), \
             patch.object(charging_data, "MANIFEST_PATH", self.manifest_path):
            return charging_data.prepare_bundled_charging(self.target)

    def test_materialize_reuses_verified_files_and_repairs_a_damaged_sidecar(self):
        self.assertEqual(self.prepare(), self.target)
        for extension in self.files:
            self.assertEqual(self.target.with_suffix(extension).read_bytes(),
                             (self.bundle / ("source" + extension)).read_bytes())
        unchanged = {extension: self.target.with_suffix(extension).stat().st_mtime_ns for extension in self.files}
        with patch.object(charging_data.tempfile, "NamedTemporaryFile", side_effect=AssertionError("Unexpected rewrite")):
            self.prepare()
        self.target.with_suffix(".csv").write_bytes(b"damaged")
        self.prepare()
        self.assertEqual(self.target.with_suffix(".csv").read_bytes(), (self.bundle / "source.csv").read_bytes())
        for extension in set(self.files) - {".csv"}:
            self.assertEqual(self.target.with_suffix(extension).stat().st_mtime_ns, unchanged[extension])
        self.assertFalse(list(self.target.parent.glob("transit-chargers-*.tmp")))

    def test_corrupt_bundle_does_not_partially_replace_existing_targets(self):
        self.target.parent.mkdir()
        for extension in self.files:
            self.target.with_suffix(extension).write_bytes(b"existing copy")
        (self.bundle / "source.dbf").write_bytes(b"corrupt")
        with self.assertRaisesRegex(ValueError, "checksum"):
            self.prepare()
        self.assertTrue(all(self.target.with_suffix(extension).read_bytes() == b"existing copy"
                            for extension in self.files))
        self.assertFalse(list(self.target.parent.glob("transit-chargers-*.tmp")))

    def test_custom_prefix_is_not_modified_and_does_not_require_bundle(self):
        custom = self.root / "custom"
        with patch.object(charging_data, "MANIFEST_PATH", self.root / "absent.json"):
            self.assertEqual(charging_data.prepare_bundled_charging(custom), custom)
        self.assertFalse(custom.with_suffix(".csv").exists())

    def test_manifest_cannot_reference_a_path_outside_its_bundle(self):
        self.files[".csv"]["file"] = "../source.csv"
        self.manifest_path.write_text(json.dumps({"files": self.files}))
        with self.assertRaisesRegex(ValueError, "matching filename"):
            self.prepare()
        self.assertFalse(self.target.parent.exists())

    def test_bundled_charger_counts_match_geometry_and_integrity_manifest(self):
        manifest_path = charging_data.MANIFEST_PATH
        manifest = json.loads(manifest_path.read_text())
        self.assertEqual(manifest["classification"], "modeled_infrastructure_not_observed_inventory")
        for extension, record in manifest["files"].items():
            with self.subTest(extension=extension):
                source = manifest_path.parent / record["file"]
                self.assertEqual(source.stat().st_size, record["bytes"])
                self.assertEqual(hashlib.sha256(source.read_bytes()).hexdigest(), record["sha256"])
        with (manifest_path.parent / manifest["files"][".csv"]["file"]).open() as source:
            rows = list(csv.DictReader(source))
        self.assertEqual(len(rows), manifest["station_count"])
        self.assertEqual(sum(int(row["num_Bus"]) for row in rows), manifest["ports"]["bus"])
        dbf = (manifest_path.parent / manifest["files"][".dbf"]["file"]).read_bytes()
        self.assertEqual(struct.unpack("<I", dbf[4:8])[0], len(rows))
        # An SHX index has one eight-byte entry per geometry after its header.
        self.assertEqual((manifest["files"][".shx"]["bytes"] - 100) // 8, len(rows))


if __name__ == "__main__":
    unittest.main()
