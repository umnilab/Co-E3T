"""Record measured METS-R map snapshots without making additional native queries.

The experiment runner attaches a recorder to the existing snapshot boundary.
Frames contain returned positions, never routes reconstructed from endpoints.
Use ``python -m demo.transit_dashboard.visualization_recording --baseline ...
--connecting ... --output paired_replay.json`` to assemble a browser replay.
"""
from __future__ import annotations

import argparse
import bisect
import gzip
import hashlib
import json
import math
from pathlib import Path
from statistics import median

FOCUS_MOTION_REQUIREMENTS = {"minimum_distinct_positions_per_ride": 2,
                             "minimum_displacement_from_first_m": 100,
                             "definition": "Actual measured onboard coordinates; no interpolation. Displacement is between the first and farthest measured coordinate in each ride."}


def _write_json(path, value):
    Path(path).write_text(json.dumps(value, separators=(",", ":"), allow_nan=False), encoding="utf-8")


class NativeReplayRecorder:
    """Small streaming sink for snapshots already queried by TransitService.

    ``write_scene(service)`` is called after inputs are finalized. ``capture``
    is called after native positions and original-passenger metrics are ready;
    it has no dependency on the mutable service or on HTTP response pruning.
    A frame can be forced at the final boundary. Actual recorded clocks, rather
    than an assumed cadence, determine the replay timeline.
    """

    def __init__(self, output_dir, interval_seconds=30):
        if not math.isfinite(interval_seconds) or interval_seconds <= 0:
            raise ValueError("Recording interval must be positive")
        self.output = Path(output_dir)
        self.output.mkdir(parents=True, exist_ok=True)
        self.interval_seconds = float(interval_seconds)
        self._last_seconds = None
        self._frames = 0
        self._stream = gzip.open(self.output / "replay_frames.jsonl.gz", "xt", encoding="utf-8")
        self._closed = False

    def write_scene(self, service):
        if service.mode != "live":
            raise ValueError("Recorded experiment replay requires live native METS-R positions")
        # Keep geometry and identity, exclude the large observed stop-clock and
        # trajectory arrays which are unnecessary for drawing the map.
        lines = [{key: value for key, value in line.items() if key != "schedule"}
                 for line in service.lines]
        roads = [{key: road[key] for key in ("id", "shape") if key in road}
                 for road in service.roads]
        scene = {"schema_version": 1, "kind": "metsr_native_replay_scene",
                 "position_source": "METS-R query_vehicle(transform_coords=True)",
                 "coordinates": "SUMO projected meters with netOffset removed",
                 "interpolation": "none; hold the last measured frame",
                 "requested_interval_seconds": self.interval_seconds,
                 "city": service.city, "roads": roads, "stops": service.stops,
                 "lines": lines, "demand": service.demand,
                 "baseline": service.baseline_metadata,
                 "simulation_seed": service.simulation_seed,
                 "initial_taxi_count": service.default_taxi_count,
                 "microtransit_capacity": service.microtransit_capacity,
                 "step_size": service.step_size, "start_tick": service.start_tick,
                 "patience_policy": getattr(service, "patience_policy", {"family": "disabled"}),
                 "service_strategy": service.service_strategy,
                 "horizon_seconds": service.simulation_horizon_seconds}
        _write_json(self.output / "replay_scene.json", scene)

    def capture(self, *, tick, seconds, buses, taxis, metrics, registrations=(), force=False):
        if self._closed:
            raise RuntimeError("Recorder is closed")
        seconds = float(seconds)
        if not math.isfinite(seconds) or seconds < 0:
            raise ValueError("Replay clock must be a finite nonnegative value")
        if self._last_seconds is not None:
            if seconds < self._last_seconds:
                raise ValueError("Replay snapshots must be ordered by simulation time")
            if seconds == self._last_seconds or (not force and seconds - self._last_seconds < self.interval_seconds - 1e-6):
                return False
        cohorts = {row["taxi_id"]: row.get("cohort", "initial_pool") for row in registrations}
        taxi_rows = taxis.get("taxis", []) if isinstance(taxis, dict) else taxis

        def position(row, kind):
            if not all(isinstance(row.get(axis), (int, float)) and math.isfinite(row[axis]) for axis in ("x", "y")):
                raise ValueError("Native replay position is missing or non-finite")
            identity = row.get("taxiId" if kind == "taxi" else "busId", row.get("vehicleId"))
            result = {"id": identity, "x": round(row["x"], 4), "y": round(row["y"], 4)}
            for key in ("speed", "state", "bearing", "routeId", "lineId"):
                if key in row:
                    result[key] = row[key]
            if kind == "taxi":
                result["cohort"] = cohorts.get(identity, "initial_pool")
            return result

        frame = {"tick": tick, "seconds": seconds,
                 "taxis": [position(row, "taxi") for row in (taxi_rows or [])],
                 "buses": [position(row, "bus") for row in (buses or [])
                           if (row.get("observedService") or {}).get("positionAvailable") is not False],
                 "metrics": metrics}
        self._stream.write(json.dumps(frame, separators=(",", ":"), allow_nan=False) + "\n")
        self._frames += 1
        self._last_seconds = seconds
        return True

    def close(self):
        if not self._closed:
            self._stream.close()
            self._closed = True
            _write_json(self.output / "replay_recording.json", {
                "schema_version": 1, "kind": "metsr_native_position_recording",
                "frame_count": self._frames, "last_seconds": self._last_seconds,
                "requested_interval_seconds": self.interval_seconds,
                "scene": "replay_scene.json", "frames": "replay_frames.jsonl.gz",
                "interpolation": "none; hold the last measured frame"})

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()


def _read_run(path):
    path = Path(path)
    scene = json.loads((path / "replay_scene.json").read_text(encoding="utf-8"))
    with gzip.open(path / "replay_frames.jsonl.gz", "rt", encoding="utf-8") as stream:
        frames = [json.loads(line) for line in stream if line.strip()]
    if not frames:
        raise ValueError(f"No native position frames in {path}")
    if any(a["seconds"] >= b["seconds"] for a, b in zip(frames, frames[1:])):
        raise ValueError(f"Unordered position frames in {path}")
    metrics_path = path / "metrics.json"
    results = json.loads(metrics_path.read_text(encoding="utf-8")) if metrics_path.is_file() else None
    journeys_path = path / "journeys.json"
    report = (json.loads(journeys_path.read_text(encoding="utf-8")) if journeys_path.is_file()
              else (results or {}).get("journeys"))
    summary = None if results is None else {key: results.get(key) for key in
        ("mode", "elapsed_seconds", "at_horizon", "simulation_seed", "configuration", "wall_seconds")}
    if summary is not None:
        for key in ("microtransit", "journeys"):
            summary[key] = {field: value for field, value in (results.get(key) or {}).items()
                            if isinstance(value, (str, int, float, bool)) or value is None}
    return {"scene": scene, "frames": frames, "results": summary,
            "recording_timing": recording_timing(frames, scene.get("requested_interval_seconds")),
            "journeys": compact_journeys(report, results, scene)}


def recording_timing(frames, nominal_seconds):
    """Describe actual stored timestamps; nominal interval is not a fixed grid."""
    gaps = [after["seconds"] - before["seconds"] for before, after in zip(frames, frames[1:])]
    if any(gap <= 0 for gap in gaps):
        raise ValueError("Recorded frame timestamps must increase")
    return {"frame_count": len(frames), "first_seconds": frames[0]["seconds"] if frames else None,
            "last_seconds": frames[-1]["seconds"] if frames else None,
            "nominal_interval_seconds": nominal_seconds,
            "gaps_seconds": {"count": len(gaps), "min": min(gaps) if gaps else None,
                "median": median(gaps) if gaps else None, "max": max(gaps) if gaps else None,
                "mean": sum(gaps) / len(gaps) if gaps else None,
                "nominal_matches": sum(abs(gap - nominal_seconds) < 1e-6 for gap in gaps) if nominal_seconds is not None else None},
            "playback": "Hold actual timestamped frames; no resampling or position interpolation"}


def compact_journeys(report, results, scene):
    """Join native taxi samples to original journeys; retain only replay evidence.

    Taxi sample vehicle IDs prove the carrying vehicle at pickup, not its earlier
    assignment time. An earlier assignment is shown only for a reactive leg that
    explicitly recorded it. These records do not contain invented route points.
    """
    samples = ((results or {}).get("microtransit") or {}).get("waiting_time_samples", [])
    taxis = {row["request_id"]: row.get("taxi_id") for row in samples}
    step, start = scene.get("step_size", .2), scene.get("start_tick", 0)
    clock = lambda tick: None if tick is None else (tick - start) * step
    compact = []
    for journey in (report or {}).get("journeys", []):
        item = {key: journey.get(key) for key in ("journey_id", "origin", "destination", "passengers", "stage", "requested_seconds", "fallback_after_access")}
        for label, field in (("generated_seconds", "generation_tick"), ("completed_seconds", "completion_tick"), ("abandoned_seconds", "abandoned_tick")):
            item[label] = clock(journey.get(field))
        item["patience_budget_seconds"] = (journey.get("patience") or {}).get("budget_seconds")
        plan = journey.get("plan") or {}
        item["plan"] = {key: plan.get(key) for key in ("mode", "line_id", "line_name", "board_stop_id", "alight_stop_id", "direct_distance_m", "access_distance_m", "egress_distance_m", "planned_feeder_distance_ratio", "feeder_distance_ratio_limit", "detour_ratio", "planned_microtransit_saved_m")}
        item["legs"] = []
        for leg in journey.get("legs", []):
            phase = {key: leg.get(key) for key in ("kind", "mode", "origin", "destination", "request_id", "line_id", "bus_id", "observed_run_id")}
            reactive = leg.get("reactive_vehicle") or {}
            phase["taxi_id"] = taxis.get(leg.get("request_id"), reactive.get("taxi_id"))
            phase["vehicle_id_source"] = ("native_pickup_sample" if leg.get("request_id") in taxis
                                          else "recorded_reactive_assignment" if reactive.get("taxi_id") is not None else None)
            phase["assigned_seconds"] = clock(reactive.get("assigned_tick"))
            for label, field in (("ready_seconds", "ready_tick"), ("generated_seconds", "generation_tick"), ("pickup_seconds", "pickup_tick"), ("completed_seconds", "completion_tick")):
                phase[label] = clock(leg.get(field))
            item["legs"].append(phase)
        compact.append(item)
    return compact


def focus_examples(runs):
    """Match the same original demand ordinal, verifying OD, party and clock."""
    baseline = {journey["journey_id"]: journey for journey in runs["baseline"]["journeys"]}
    clocks = {key: [frame["seconds"] for frame in run.get("frames", [])] for key, run in runs.items()}
    def ride_motion(key, journey):
        evidence = []
        for leg in journey["legs"]:
            pickup, completion = leg.get("pickup_seconds"), leg.get("completed_seconds")
            identity = leg.get("bus_id") if leg["mode"] == "bus" else leg.get("taxi_id")
            samples = []
            if pickup is not None and completion is not None and identity is not None:
                begin, end = bisect.bisect_left(clocks[key], pickup), bisect.bisect_right(clocks[key], completion)
                field = "buses" if leg["mode"] == "bus" else "taxis"
                for index in range(begin, end):
                    frame = runs[key]["frames"][index]
                    vehicle = next((row for row in frame[field] if row["id"] == identity), None)
                    if vehicle and all(isinstance(vehicle.get(axis), (int, float)) and math.isfinite(vehicle[axis]) for axis in ("x", "y")):
                        samples.append({"frame_index": index, "seconds": frame["seconds"], "tick": frame.get("tick"),
                                        "vehicle_id": identity, "x": vehicle["x"], "y": vehicle["y"]})
            distinct = len({(sample["x"], sample["y"]) for sample in samples})
            first = samples[0] if samples else None
            farthest = (max(samples, key=lambda row: math.hypot(row["x"] - first["x"], row["y"] - first["y"]))
                        if samples else None)
            displacement = math.hypot(farthest["x"] - first["x"], farthest["y"] - first["y"]) if samples else 0
            evidence.append({"kind": leg["kind"], "mode": leg["mode"], "vehicle_id": identity,
                             "sample_count": len(samples), "distinct_positions": distinct,
                             "max_displacement_from_first_m": displacement,
                             "motion_verified": distinct >= FOCUS_MOTION_REQUIREMENTS["minimum_distinct_positions_per_ride"]
                                 and displacement >= FOCUS_MOTION_REQUIREMENTS["minimum_displacement_from_first_m"],
                             "first_measured_position": first, "farthest_measured_position": farthest})
        return evidence
    examples = []
    for connecting in runs["connecting"]["journeys"]:
        direct = baseline.get(connecting["journey_id"])
        if not direct:
            continue
        if any(direct.get(key) != connecting.get(key) for key in ("origin", "destination", "passengers", "requested_seconds")):
            raise ValueError("Original journey identity differs between paired recordings")
        bus = next((leg for leg in connecting["legs"] if leg["kind"] == "bus"), None)
        if connecting["plan"].get("mode") != "intermodal":
            continue
        successful = (direct["stage"] == connecting["stage"] == "completed" and bus is not None
                      and [leg["kind"] for leg in connecting["legs"]] == ["access", "bus", "egress"])
        duration = ((connecting.get("completed_seconds") or connecting.get("abandoned_seconds") or connecting["generated_seconds"])
                    - connecting["generated_seconds"])
        motion = {"baseline": ride_motion("baseline", direct), "connecting": ride_motion("connecting", connecting)}
        counts = {key: [row["sample_count"] for row in group] for key, group in motion.items()}
        examples.append({"journey_id": connecting["journey_id"], "baseline_outcome": direct["stage"],
                         "connecting_outcome": connecting["stage"], "completed_bus_connection": bool(successful),
                         "requested_seconds": connecting["requested_seconds"], "duration_seconds": duration,
                         "line_name": connecting["plan"].get("line_name"),
                         "measured_onboard_position_samples": counts,
                         "measured_onboard_motion": motion,
                         "motion_evidence_complete": all(row["motion_verified"] for group in motion.values() for row in group),
                         "position_evidence_complete": all(count > 0 for group in counts.values() for count in group)})
    eligible = [row["duration_seconds"] for row in examples if row["completed_bus_connection"] and row["motion_evidence_complete"]]
    middle = median(eligible) if eligible else 1800
    for row in examples:
        row["completed_connection_median_duration_seconds"] = middle if eligible else None
        row["selection_note"] = "Illustrative completed connection nearest the median duration among matched completed journeys with at least two distinct measured onboard positions and at least 100 m displacement from the first measurement in every ride leg; not an average passenger outcome."
    examples.sort(key=lambda row: (not row["completed_bus_connection"], not row["motion_evidence_complete"], not row["position_evidence_complete"],
                                  abs(row["duration_seconds"] - middle), row["journey_id"]))
    return examples


def build_paired_replay(baseline, connecting, output):
    runs = {"baseline": _read_run(baseline), "connecting": _read_run(connecting)}
    first, second = (runs[key]["scene"] for key in ("baseline", "connecting"))
    def demand_hash(scene):
        return hashlib.sha256(json.dumps(scene["demand"].get("events", []), sort_keys=True,
                                        separators=(",", ":")).encode()).hexdigest()
    if demand_hash(first) != demand_hash(second):
        raise ValueError("Comparison replay requires identical original demand events")
    if first["horizon_seconds"] != second["horizon_seconds"]:
        raise ValueError("Comparison replay requires identical horizons")
    for field in ("simulation_seed", "patience_policy"):
        if first.get(field) != second.get(field):
            raise ValueError(f"Comparison replay requires identical {field}")
    for field in ("roads", "stops"):
        if first[field] != second[field]:
            # Waiting counters and simulator-assigned zone ids can differ while
            # static coordinate identity remains equal.
            if field == "stops" and [(s["id"], s["x"], s["y"]) for s in first[field]] == [(s["id"], s["x"], s["y"]) for s in second[field]]:
                continue
            raise ValueError(f"Comparison replay requires identical {field}")
    scene = {key: value for key, value in first.items() if key != "service_strategy"}
    artifact = {"schema_version": 1, "kind": "metsr_paired_native_replay", "scene": scene,
                "original_demand_sha256": demand_hash(first),
                "focus_examples": focus_examples(runs),
                "focus_motion_requirements": FOCUS_MOTION_REQUIREMENTS,
                "scenarios": {key: {"label": "Door to door" if key == "baseline" else "Connecting service",
                    "strategy": run["scene"]["service_strategy"], "frames": run["frames"],
                    "recording_timing": run["recording_timing"],
                    "journeys": run["journeys"],
                    "results": run["results"], "source_directory": str(Path(baseline if key == "baseline" else connecting).resolve())}
                    for key, run in runs.items()},
                "limitations": ["Positions are measured native METS-R snapshots. Playback holds the last frame; no movement is interpolated.",
                    "Grid percentages describe original requested passengers, including unserved demand; transfer legs are not counted again."]}
    _write_json(output, artifact)
    return artifact


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", required=True, type=Path)
    parser.add_argument("--connecting", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    build_paired_replay(args.baseline, args.connecting, args.output)
    print(args.output.resolve())


if __name__ == "__main__":
    main()
