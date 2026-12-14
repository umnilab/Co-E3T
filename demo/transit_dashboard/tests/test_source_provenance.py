"""Completed analyses may verify exact archived sources, never changed evidence."""
import hashlib
import tempfile
from pathlib import Path
import unittest

from demo.transit_dashboard.helpers.source_provenance import verify_recorded_source
from demo.transit_dashboard.verify_matching_evidence import _audit_output, verify_matching_evidence


class RecordedSourceTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name) / "repo"
        self.archive = self.root / "output/original_sources"
        self.relative = Path("utils/transit_intermodal.py")
        self.current = self.root / self.relative
        self.original = self.archive / self.relative
        self.current.parent.mkdir(parents=True)
        self.original.parent.mkdir(parents=True)
        self.current.write_bytes(b"changed runtime\n")
        self.original.write_bytes(b"original source\r\n")
        self.expected = hashlib.sha256(self.original.read_bytes()).hexdigest()

    def verify(self, **kwargs):
        return verify_recorded_source(self.root, self.relative, self.expected, **kwargs)

    def test_archive_is_explicit_and_returns_original_identity(self):
        with self.assertRaisesRegex(ValueError, "Recorded source bytes"):
            self.verify()
        proof = self.verify(source_archive=self.archive)
        self.assertEqual(proof["source_location"], "archive")
        self.assertEqual(proof["sha256"], self.expected)
        self.assertEqual(Path(proof["verified_path"]), self.original.resolve())
        self.assertEqual(proof["original_path"], self.relative.as_posix())
        self.current.unlink()
        self.assertEqual(self.verify(source_archive=self.archive), proof)

    def test_current_matching_bytes_are_identified_as_current(self):
        self.current.write_bytes(self.original.read_bytes())
        proof = self.verify(source_archive=self.archive)
        self.assertEqual(proof["source_location"], "current")
        self.assertEqual(Path(proof["verified_path"]), self.current.resolve())

    def test_changed_archive_cannot_be_substituted_or_normalized(self):
        self.original.write_bytes(b"original source\n")
        with self.assertRaisesRegex(ValueError, "Recorded source bytes"):
            self.verify(source_archive=self.archive)

    def test_data_and_escaping_paths_are_not_archive_candidates(self):
        for relative in ("demo/transit_dashboard/baseline_data/metrics.json", "utils/../metrics.py",
                         "output/native_routes/manifest.json", "output/data.py", str(self.current.resolve())):
            with self.subTest(relative=relative), self.assertRaisesRegex(ValueError, "Python source path"):
                verify_recorded_source(self.root, relative, self.expected, source_archive=self.archive)

    def test_missing_archive_and_invalid_digest_fail_explicitly(self):
        with self.assertRaisesRegex(ValueError, "unavailable"):
            self.verify(source_archive=self.archive / "missing")
        with self.assertRaisesRegex(ValueError, "SHA-256"):
            verify_recorded_source(self.root, self.relative, "wrong", source_archive=self.archive)


class HistoricalAuditOutputTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name).resolve()
        self.data = self.root / "matching_week"
        self.archive = self.root / "original_sources"
        self.data.mkdir()
        self.archive.mkdir()
        self.original = self.data / "matching_evidence_audit.json"
        self.original.write_bytes(b"preserved audit\n")

    def test_archive_requires_new_separate_output_before_evidence_is_read(self):
        for output in (None, self.original, self.data / "new.json", self.archive / "new.json"):
            with self.subTest(output=output), self.assertRaises(ValueError):
                verify_matching_evidence(self.data, output, source_archive=self.archive)
        self.assertEqual(self.original.read_bytes(), b"preserved audit\n")

    def test_existing_external_output_is_not_replaced(self):
        output = self.root / "prior_review.json"
        output.write_bytes(b"earlier review\n")
        with self.assertRaisesRegex(ValueError, "already exists"):
            _audit_output(self.data, output, self.archive)
        self.assertEqual(output.read_bytes(), b"earlier review\n")

    def test_new_output_allowed_and_strict_default_unchanged(self):
        output = self.root / "new_review.json"
        self.assertEqual(_audit_output(self.data, output, self.archive), output)
        self.assertFalse(output.exists())
        self.assertEqual(_audit_output(self.data, None, None), self.original)


if __name__ == "__main__":
    unittest.main()
