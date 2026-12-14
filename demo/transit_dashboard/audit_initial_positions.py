"""Verify measured initial taxi placement in a saved native paired experiment.

This audit reads existing recording files and never queries the simulator.
Legacy pairs without any recording declaration remain explicitly unavailable.
python -m demo.transit_dashboard.audit_initial_positions --pair output/<pair>
"""
from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import math
from pathlib import Path


RECORDING_FILES = ("replay_scene.json", "replay_frames.jsonl.gz", "replay_recording.json")


def require(condition, message):
    if not condition:
        raise ValueError(message)


def file_digest(path):
    checksum = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            checksum.update(chunk)
    return checksum.hexdigest()


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"),
                                     allow_nan=False).encode()).hexdigest()


def finite(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def read_initial(folder, configuration):
    folder = Path(folder)
    read = lambda name: json.loads((folder / name).read_text(encoding="utf-8"))
    require(all((folder / name).is_file() for name in RECORDING_FILES),
            f"{folder.name}: declared position recording is incomplete")
    scene, recording, native = read("replay_scene.json"), read("replay_recording.json"), read("native_run.json")
    require(isinstance(native.get("start_tick"), int) and not isinstance(native["start_tick"], bool),
            "Native start tick is not an integer")
    require(isinstance(configuration.get("taxi_count"), int) and not isinstance(configuration["taxi_count"], bool)
            and configuration["taxi_count"] >= 0, "Configured initial taxi count is invalid")
    require(scene.get("schema_version") == recording.get("schema_version") == 1,
            "Unsupported native position recording schema")
    require(scene.get("kind") == "metsr_native_replay_scene"
            and recording.get("kind") == "metsr_native_position_recording",
            "Incorrect native position recording kind")
    require(scene.get("position_source") == "METS-R query_vehicle(transform_coords=True)"
            and scene.get("coordinates") == "SUMO projected meters with netOffset removed",
            "Initial positions do not declare native projected-coordinate evidence")
    require(recording.get("scene") == "replay_scene.json"
            and recording.get("frames") == "replay_frames.jsonl.gz",
            "Recording references unexpected evidence files")
    require(isinstance(recording.get("frame_count"), int) and not isinstance(recording["frame_count"], bool)
            and recording["frame_count"] > 0, "Position recording has no frames")
    require(recording.get("last_seconds") == configuration["duration_seconds"],
            "Position recording did not reach the configured horizon")
    for key, configured_key in (("initial_taxi_count", "taxi_count"), ("simulation_seed", "simulation_seed"),
                                ("microtransit_capacity", "microtransit_capacity"), ("step_size", "step_size"),
                                ("horizon_seconds", "duration_seconds")):
        require(scene.get(key) == configuration[configured_key], f"Recorded scene differs from configuration: {key}")
    require(scene.get("start_tick") == native["start_tick"], "Recorded scene differs from native start tick")
    with gzip.open(folder / "replay_frames.jsonl.gz", "rt", encoding="utf-8") as stream:
        first = stream.readline()
    require(bool(first.strip()), "Position recording has no initial frame")
    frame = json.loads(first)
    require(isinstance(frame.get("tick"), int) and not isinstance(frame["tick"], bool)
            and frame["tick"] == native["start_tick"] and finite(frame.get("seconds")) and frame["seconds"] == 0,
            "First recorded positions are not at the native initial time")
    taxis = frame.get("taxis")
    require(isinstance(taxis, list) and len(taxis) == configuration["taxi_count"],
            "Initial measured taxi count differs from configuration")
    identities, poses = set(), []
    for row in taxis:
        identity = row.get("id")
        require(isinstance(identity, int) and not isinstance(identity, bool) and identity not in identities,
                "Initial vehicle IDs are invalid or duplicated")
        require(row.get("cohort") == "initial_pool", "Reactive taxi appears in initial measured fleet")
        require(all(finite(row.get(axis)) for axis in ("x", "y")), "Initial measured pose is missing or non-finite")
        require(finite(row.get("speed")) and row["speed"] == 0, "Initial measured taxi speed is missing or nonzero")
        require(isinstance(row.get("state"), int) and not isinstance(row["state"], bool),
                "Initial measured native vehicle state is missing")
        identities.add(identity)
        poses.append({key: row[key] for key in ("id", "x", "y", "speed", "state")})
    lifecycle = read("vehicle_lifecycle.json")
    initial = [row for row in lifecycle["vehicles"] if row.get("cohort") == "initial_pool"]
    require(len(initial) == len(identities)
            and {row["taxi_id"] for row in initial} == identities
            and all(row["created_tick"] == native["start_tick"] for row in initial),
            "Initial measured IDs differ from the native fleet registration ledger")
    poses.sort(key=lambda row: row["id"])
    return {"tick": frame["tick"], "seconds": frame["seconds"], "initial_vehicle_count": len(poses),
            "poses": poses, "poses_sha256": digest(poses), "first_frame_sha256": digest(frame),
            "artifacts": [{"path": f"{folder.name}/{name}", "sha256": file_digest(folder / name)}
                          for name in (*RECORDING_FILES, "configuration.json", "native_run.json", "vehicle_lifecycle.json")]}


def audit_initial_positions(directory):
    """Require exact paired initial coordinates when recording evidence exists."""
    directory = Path(directory)
    names = ("baseline", "intermodal")
    configurations = {name: json.loads((directory / name / "configuration.json").read_text(encoding="utf-8"))
                      for name in names}
    declared = {name: configurations[name].get("replay_interval_seconds") is not None
                or any((directory / name / file).exists() for file in RECORDING_FILES) for name in names}
    base = {"schema_version": 1, "kind": "transit_initial_position_audit", "auditor_sha256": file_digest(__file__)}
    if not any(declared.values()):
        return {**base, "status": "unavailable_legacy", "measured_equality_verified": False,
                "reason": "Neither trial recorded initial taxi poses; deterministic placement inputs alone do not verify measured equality.",
                "artifacts": []}
    require(all(declared.values()), "Only one paired trial declares initial position evidence")
    trials = {name: read_initial(directory / name, configurations[name]) for name in names}
    before, after = trials["baseline"], trials["intermodal"]
    require(before["tick"] == after["tick"], "Paired initial native ticks differ")
    require(before["poses"] == after["poses"], "Paired initial measured taxi IDs, positions or states differ")
    return {**base, "status": "passed", "measured_equality_verified": True,
            "initial_vehicle_count": before["initial_vehicle_count"], "native_tick": before["tick"],
            "seconds": 0, "position_precision_m": .0001, "maximum_position_difference_m": 0,
            "comparison": "Exact equality by registered taxi ID of measured x/y, speed and state at native start; no interpolation or inferred placement.",
            "poses_sha256": before["poses_sha256"], "trials": trials,
            "artifacts": [row for trial in trials.values() for row in trial["artifacts"]]}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pair", required=True, type=Path)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args(argv)
    proof = audit_initial_positions(args.pair)
    destination = args.output or args.pair / "initial_position_audit.json"
    destination.write_text(json.dumps(proof, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    print(json.dumps({"status": proof["status"], "output": str(destination),
                      "initial_vehicle_count": proof.get("initial_vehicle_count")}))


if __name__ == "__main__":
    main()
