import gzip
import json
from types import SimpleNamespace
from pathlib import Path
import tempfile
import unittest

from demo.transit_dashboard.visualization_recording import NativeReplayRecorder, build_paired_replay, compact_journeys, focus_examples, recording_timing


def service():
    return SimpleNamespace(mode="live", roads=[{"id": 1, "shape": [[0, 0], [10, 0]]}],
        lines=[], stops=[{"id": "a", "x": 0, "y": 0}], city="Test", demand={"events": []},
        baseline_metadata={"service_date": "2025-02-17"}, simulation_seed=42,
        service_strategy={"mode": "door_to_door"}, simulation_horizon_seconds=60,
        step_size=.2, start_tick=0, default_taxi_count=20, microtransit_capacity=6)


def record(path, demand=None):
    current = service()
    if demand is not None:
        current.demand = demand
    with NativeReplayRecorder(path, interval_seconds=30) as recorder:
        recorder.write_scene(current)
        for seconds in [0, 10, 30, 60]:
            recorder.capture(tick=seconds * 5, seconds=seconds,
                buses=[{"busId": 2, "x": 9, "y": 1, "observedService": {"positionAvailable": False}}],
                taxis={"taxis": [{"taxiId": 1, "x": seconds / 3, "y": 1, "speed": 0.5}]},
                metrics={"served_passengers": seconds // 30},
                registrations=[{"taxi_id": 1, "cohort": "reactive_feeder"}])


class VisualizationRecordingTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.path = Path(self.temporary.name)

    def test_native_snapshot_frames_retain_actual_positions_and_cadence(self):
        record(self.path)
        with gzip.open(self.path / "replay_frames.jsonl.gz", "rt") as stream:
            frames = [json.loads(line) for line in stream]
        self.assertEqual([frame["seconds"] for frame in frames], [0, 30, 60])
        self.assertEqual([frame["taxis"][0]["x"] for frame in frames], [0, 10, 20])
        self.assertTrue(all(frame["buses"] == [] for frame in frames))
        self.assertEqual(frames[0]["taxis"][0]["cohort"], "reactive_feeder")
        self.assertEqual(json.loads((self.path / "replay_recording.json").read_text())["frame_count"], 3)

    def test_pair_builder_rejects_different_original_demand(self):
        record(self.path / "baseline")
        record(self.path / "connecting", {"events": [{"origin": "a", "destination": "a", "passengers": 1}]})
        with self.assertRaisesRegex(ValueError, "identical original demand"):
            build_paired_replay(self.path / "baseline", self.path / "connecting", self.path / "replay.json")

    def test_pair_builder_and_nonfinite_position_validation(self):
        record(self.path / "baseline")
        record(self.path / "connecting")
        value = build_paired_replay(self.path / "baseline", self.path / "connecting", self.path / "replay.json")
        self.assertEqual(value["kind"], "metsr_paired_native_replay")
        self.assertEqual(len(value["scenarios"]["connecting"]["frames"]), 3)
        with NativeReplayRecorder(self.path / "invalid") as recorder:
            with self.assertRaisesRegex(ValueError, "non-finite"):
                recorder.capture(tick=0, seconds=0, buses=[],
                    taxis=[{"taxiId": 1, "x": float("nan"), "y": 0}], metrics={})

    def test_journey_focus_joins_actual_native_vehicle_and_preserves_unknown_assignment(self):
        report = {"journeys": [{"journey_id": 1, "origin": "a", "destination": "b", "passengers": 1,
            "generation_tick": 100, "completion_tick": 300, "stage": "completed", "requested_seconds": 20,
            "legs": [{"kind": "direct", "mode": "taxi", "request_id": 7, "origin": "a", "destination": "b",
                "ready_tick": 100, "generation_tick": 100, "pickup_tick": 200, "completion_tick": 300}],
            "plan": {"mode": "direct"}}]}
        result = {"microtransit": {"waiting_time_samples": [{"request_id": 7, "taxi_id": 91}]}}
        value = compact_journeys(report, result, {"step_size": .2, "start_tick": 0})[0]
        self.assertEqual(value["legs"][0]["taxi_id"], 91)
        self.assertEqual(value["legs"][0]["pickup_seconds"], 40)
        self.assertIsNone(value["legs"][0]["assigned_seconds"])
        self.assertEqual(value["legs"][0]["vehicle_id_source"], "native_pickup_sample")

    def test_focus_selection_requires_measured_positions_for_every_ride(self):
        identity = {"journey_id": 1, "origin": "a", "destination": "b", "passengers": 1,
                    "requested_seconds": 0, "generated_seconds": 0, "stage": "completed"}
        direct = {**identity, "completed_seconds": 200, "plan": {"mode": "direct"},
                  "legs": [{"kind": "direct", "mode": "taxi", "taxi_id": 9, "pickup_seconds": 100, "completed_seconds": 200}]}
        connecting = {**identity, "completed_seconds": 210, "plan": {"mode": "intermodal"}, "legs": [
            {"kind": "access", "mode": "taxi", "taxi_id": 11, "pickup_seconds": 100, "completed_seconds": 120},
            {"kind": "bus", "mode": "bus", "bus_id": 10, "pickup_seconds": 140, "completed_seconds": 180},
            {"kind": "egress", "mode": "taxi", "taxi_id": 12, "pickup_seconds": 190, "completed_seconds": 210}]}
        frames = [{"seconds": 110, "taxis": [{"id": 9, "x": 0, "y": 0}, {"id": 11, "x": 0, "y": 0}], "buses": []},
                  {"seconds": 150, "taxis": [{"id": 9, "x": 800, "y": 0}], "buses": [{"id": 10, "x": 100, "y": 0}]},
                  {"seconds": 200, "taxis": [{"id": 9, "x": 1000, "y": 0}, {"id": 12, "x": 200, "y": 0}], "buses": []}]
        runs = {"baseline": {"journeys": [direct], "frames": frames},
                "connecting": {"journeys": [connecting], "frames": frames}}
        example = focus_examples(runs)[0]
        self.assertTrue(example["completed_bus_connection"])
        self.assertTrue(example["position_evidence_complete"])
        self.assertFalse(example["motion_evidence_complete"])
        self.assertEqual(example["measured_onboard_position_samples"]["connecting"], [1, 1, 1])
        frames.extend([
            {"seconds": 115, "taxis": [{"id": 9, "x": 200, "y": 0}, {"id": 11, "x": 200, "y": 0}], "buses": []},
            {"seconds": 160, "taxis": [{"id": 9, "x": 900, "y": 0}], "buses": [{"id": 10, "x": 350, "y": 0}]},
            {"seconds": 205, "taxis": [{"id": 12, "x": 400, "y": 0}], "buses": []}])
        frames.sort(key=lambda row: row["seconds"])
        example = focus_examples(runs)[0]
        self.assertTrue(example["motion_evidence_complete"])
        self.assertEqual(example["measured_onboard_motion"]["connecting"][0]["distinct_positions"], 2)
        self.assertEqual(example["measured_onboard_motion"]["connecting"][0]["max_displacement_from_first_m"], 200)
        self.assertEqual(example["measured_onboard_motion"]["connecting"][0]["first_measured_position"]["seconds"], 110)
        next(frame for frame in frames if frame["seconds"] == 160)["buses"][0]["x"] = 100.001
        self.assertFalse(focus_examples(runs)[0]["motion_evidence_complete"])
        for frame in frames:
            frame["buses"] = []
        self.assertFalse(focus_examples(runs)[0]["position_evidence_complete"])

    def test_nominal_recording_interval_does_not_regularize_actual_timestamps(self):
        frames = [{"seconds": value} for value in (0, 60, 150, 210)]
        timing = recording_timing(frames, 60)
        self.assertEqual(timing["gaps_seconds"], {"count": 3, "min": 60, "median": 60, "max": 90, "mean": 70, "nominal_matches": 2})
        self.assertEqual([frame["seconds"] for frame in frames], [0, 60, 150, 210])
