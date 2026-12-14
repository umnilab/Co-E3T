"""Saved native initial positions must support equality, not just common seeds."""
import gzip
import json
from pathlib import Path
import tempfile
import unittest

from demo.transit_dashboard.audit_initial_positions import audit_initial_positions


class InitialPositionAuditTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.pair = Path(self.temporary.name)
        self.config = {"taxi_count": 2, "simulation_seed": 42, "microtransit_capacity": 6,
                       "step_size": .2, "duration_seconds": 432000, "replay_interval_seconds": 60}
        self.frame = {"tick": 5, "seconds": 0, "taxis": [
            {"id": identity, "x": 500000 + identity, "y": 3700000.1234, "speed": 0,
             "state": 0, "cohort": "initial_pool"} for identity in (53, 54)]}
        for name in ("baseline", "intermodal"):
            (self.pair / name).mkdir()
            self.write(name, "configuration.json", self.config)
            self.write(name, "native_run.json", {"start_tick": 5})
            self.write(name, "replay_scene.json", {
                "schema_version": 1, "kind": "metsr_native_replay_scene",
                "position_source": "METS-R query_vehicle(transform_coords=True)",
                "coordinates": "SUMO projected meters with netOffset removed", "initial_taxi_count": 2,
                "simulation_seed": 42, "microtransit_capacity": 6, "step_size": .2,
                "horizon_seconds": 432000, "start_tick": 5})
            self.write(name, "replay_recording.json", {"schema_version": 1, "kind": "metsr_native_position_recording",
                "frame_count": 2, "last_seconds": 432000, "scene": "replay_scene.json", "frames": "replay_frames.jsonl.gz"})
            self.write(name, "vehicle_lifecycle.json", {"vehicles": [
                {"taxi_id": identity, "cohort": "initial_pool", "created_tick": 5} for identity in (53, 54)]})
            self.write_frame(name)

    def write(self, name, file, value):
        (self.pair / name / file).write_text(json.dumps(value), encoding="utf-8")

    def write_frame(self, name):
        with gzip.open(self.pair / name / "replay_frames.jsonl.gz", "wt", encoding="utf-8") as stream:
            stream.write(json.dumps(self.frame) + "\n")

    def test_exact_registered_positions_match_despite_frame_row_order(self):
        self.frame["taxis"].reverse()
        self.write_frame("intermodal")
        result = audit_initial_positions(self.pair)
        self.assertEqual(result["status"], "passed")
        self.assertEqual(result["initial_vehicle_count"], 2)
        self.assertEqual(result["maximum_position_difference_m"], 0)
        self.assertEqual(len(result["artifacts"]), 12)

    def test_one_saved_precision_unit_mismatch_is_rejected(self):
        self.frame["taxis"][0]["x"] += .0001
        self.write_frame("intermodal")
        with self.assertRaisesRegex(ValueError, "positions or states differ"):
            audit_initial_positions(self.pair)

    def test_late_first_snapshot_is_not_initial_evidence(self):
        self.frame.update(tick=6, seconds=.2)
        self.write_frame("intermodal")
        with self.assertRaisesRegex(ValueError, "initial time"):
            audit_initial_positions(self.pair)

    def test_duplicate_vehicle_ids_rejected(self):
        self.frame["taxis"][1]["id"] = 53
        self.write_frame("intermodal")
        with self.assertRaisesRegex(ValueError, "duplicated"):
            audit_initial_positions(self.pair)

    def test_reactive_birth_cannot_replace_initial_vehicle(self):
        self.frame["taxis"][0]["cohort"] = "reactive"
        self.write_frame("intermodal")
        with self.assertRaisesRegex(ValueError, "Reactive"):
            audit_initial_positions(self.pair)

    def test_nonfinite_position_rejected(self):
        self.frame["taxis"][0]["y"] = float("nan")
        self.write_frame("intermodal")
        with self.assertRaisesRegex(ValueError, "non-finite"):
            audit_initial_positions(self.pair)

    def test_initial_ids_must_match_registration(self):
        self.write("intermodal", "vehicle_lifecycle.json", {"vehicles": []})
        with self.assertRaisesRegex(ValueError, "registration"):
            audit_initial_positions(self.pair)

    def test_declared_missing_recording_is_rejected(self):
        (self.pair / "intermodal" / "replay_recording.json").unlink()
        with self.assertRaisesRegex(ValueError, "incomplete"):
            audit_initial_positions(self.pair)

    def remove_recording(self, name):
        for path in (self.pair / name).glob("replay_*"):
            path.unlink()
        self.write(name, "configuration.json", {key: value for key, value in self.config.items()
                                               if key != "replay_interval_seconds"})

    def test_one_recorded_trial_is_rejected(self):
        self.remove_recording("baseline")
        with self.assertRaisesRegex(ValueError, "Only one"):
            audit_initial_positions(self.pair)

    def test_legacy_without_recordings_is_explicitly_unavailable(self):
        for name in ("baseline", "intermodal"):
            self.remove_recording(name)
        result = audit_initial_positions(self.pair)
        self.assertEqual(result["status"], "unavailable_legacy")
        self.assertFalse(result["measured_equality_verified"])

    def test_metadata_cannot_claim_different_seed_or_clock(self):
        changed = {**self.config, "simulation_seed": 43}
        self.write("intermodal", "configuration.json", changed)
        with self.assertRaisesRegex(ValueError, "simulation_seed"):
            audit_initial_positions(self.pair)


if __name__ == "__main__":
    unittest.main()
