"""Run an isolated transit trial and write reproducible result artifacts.

This runner never calls clear_all: each trial owns one fresh container and
cleans up only that container. Native outcomes are required for calibration.
"""
from __future__ import annotations

import copy
import csv
import hashlib
import json
import math
from pathlib import Path
from demo import host_input
import socket
import time
import uuid

from demo.transit_dashboard.baseline import load_baseline
from demo.transit_dashboard.charging_data import prepare_bundled_charging
from demo.transit_dashboard.network_data import prepare_bundled_network
from demo import read_run_config
from demo.transit_dashboard.helpers.transit import TransitService, mounted_network_path

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_CONFIG = Path(__file__).with_name("config.json")


def bus_supply_settings(metadata):
    """Record effective supply behavior; old records describe physical GTFS buses."""
    supply = metadata.get("bus_supply") or {}
    return {"bus_supply_mode": supply.get("mode", "gtfs_native"),
            "gps_gap_policy": supply.get("gap_policy", "not_applicable"),
            "service_timezone": supply.get("timezone", "America/Chicago")}


def source_paths(bundle, network):
    paths = {"network": str(Path(network).resolve())}
    names = {"demand_model": "demand_model", "fixed_transit": "gtfs", "observed_bus": "observed_bus"}
    for source in bundle["metadata"]["sources"]:
        if source["kind"] in names:
            paths[names[source["kind"]]] = source["path"]
    return paths


def file_sha256(filename):
    checksum = hashlib.sha256()
    with Path(filename).open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            checksum.update(chunk)
    return checksum.hexdigest()


def source_fingerprints(config, bundle, network, native=None):
    """Bind calibration evidence to inputs and effective inherited configuration."""
    paths = source_paths(bundle, network)
    hashes = {key: file_sha256(filename) for key, filename in paths.items()}
    excluded = {"name", "random_seeds", "num_simulations", "metsr_host", "metsr_port", "ports",
                "sim_dirs", "simulation_stop_time", "network_file", "docker_args", "docker_image",
                "thin_run_data_source", "thin_run_data_target", "preparation_timings",
                # These locations are already bound by content hashes or the
                # pinned native image. Moving unchanged inputs must not alter
                # the behavior fingerprint solely because their paths differ.
                "charging_station_file", "zone_file", "sim_dir", "repast_plugin_dir", "template"}
    effective = {key: value for key, value in vars(config).items() if key not in excluded}
    hashes["runtime_config"] = hashlib.sha256(json.dumps(effective, sort_keys=True,
        separators=(",", ":"), default=str).encode()).hexdigest()
    from demo.transit_dashboard.microtransit_runtime import native_patch_sha256
    hashes["native_patch"] = native_patch_sha256()
    implementation = {name: file_sha256(ROOT / name) for name in (
        "demo/transit_dashboard/helpers/client.py", "demo/transit_dashboard/helpers/launch.py",
        "demo/transit_dashboard/helpers/transit.py", "demo/transit_dashboard/helpers/transit_metrics.py", "demo/transit_dashboard/helpers/transit_routes.py", "demo/transit_dashboard/helpers/transit_reservations.py",
        "demo/transit_dashboard/annual_demand.py", "demo/transit_dashboard/baseline.py",
        "demo/transit_dashboard/experiment.py", "demo/transit_dashboard/compare.py",
        "demo/transit_dashboard/helpers/transit_intermodal.py", "demo/transit_dashboard/helpers/transit_journeys.py", "demo/transit_dashboard/helpers/transit_patience.py", "demo/transit_dashboard/helpers/transit_observed.py",
        "demo/transit_dashboard/helpers/transit_reactive_fleet.py", "demo/transit_dashboard/matching_bounds.py",
        "demo/transit_dashboard/observed_baseline.py", "demo/transit_dashboard/recovered_schedule.py", "demo/transit_dashboard/bus_gps.py")}
    hashes["orchestration"] = hashlib.sha256(json.dumps(implementation, sort_keys=True).encode()).hexdigest()
    hashes["bus_supply"] = hashlib.sha256(json.dumps(bus_supply_settings(bundle["metadata"]), sort_keys=True).encode()).hexdigest()
    if "observed_bus" in paths:
        analysis = {name: file_sha256(Path(__file__).with_name(name)) for name in ("bus_gps.py", "prepare_bus_gps.py")}
        hashes["observed_bus_analysis"] = hashlib.sha256(json.dumps(analysis, sort_keys=True).encode()).hexdigest()
    input_root = Path(getattr(config, "thin_run_data_source", None) or ROOT / "data")
    hashes["properties_template"] = file_sha256(input_root / ("Data.properties." + config.template))
    for key in ("charging_station_file", "zone_file"):
        prefix = getattr(config, key, None)
        if prefix:
            sidecars = {suffix: file_sha256(host_input(config, prefix).with_suffix(suffix))
                        for suffix in (".csv", ".shp", ".shx", ".dbf", ".prj")}
            hashes["charging_data" if key == "charging_station_file" else "zone_data"] = hashlib.sha256(
                json.dumps(sidecars, sort_keys=True).encode()).hexdigest()
    if native:
        hashes["native_image"] = hashlib.sha256(native["image"].encode()).hexdigest()
    return hashes


def prepare_context(config_path=DEFAULT_CONFIG, data_root=None, annual_model_path=None,
                    service_date=None, start_time="00:00:00",
                    duration_seconds=86400, preview=False, *, bus_supply="auto",
                    gps_gap_policy="timetable", bus_gps_path=None, route_id="all"):
    config = read_run_config(str(config_path))
    network = prepare_bundled_network(host_input(config, config.network_file))
    if getattr(config, "charging_station_file", None):
        prepare_bundled_charging(host_input(config, config.charging_station_file))
    template = TransitService(network_file=network, step_size=config.sim_step_size)
    bundle = load_baseline(network, template.road_index, data_root=data_root,
                           service_date=service_date, start_time=start_time,
                           route_id=route_id,
                           duration_seconds=duration_seconds, annual_model_path=annual_model_path,
                           bus_supply=bus_supply, gps_gap_policy=gps_gap_policy, bus_gps_path=bus_gps_path)
    paths = source_paths(bundle, network)
    source_hashes = source_fingerprints(config, bundle, network)
    config.simulation_stop_time = max(getattr(config, "simulation_stop_time", 0),
                                      math.ceil(duration_seconds / 60) + 1)
    config.num_simulations = 1
    native = None
    if not preview:
        from demo.transit_dashboard.microtransit_runtime import prepare_microtransit_runtime
        native = prepare_microtransit_runtime(config)
        source_hashes["native_image"] = hashlib.sha256(native["image"].encode()).hexdigest()
        config.network_file = mounted_network_path(network, config)
    return {"config": config, "template_service": template, "bundle": bundle,
            "source_hashes": source_hashes, "source_paths": paths,
            "native_version": 1 if native else None, "native_runtime": native,
            "preview": preview, "fleet_placement_policy": "annual_origin_weighted"}


def _write_json(filename, value):
    filename = Path(filename)
    temporary = filename.with_suffix(filename.suffix + ".tmp")
    temporary.write_text(json.dumps(value, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    # Windows readers/antivirus can briefly hold a destination without sharing
    # delete access. Retain the previous complete artifact while retrying.
    for attempt in range(8):
        try:
            temporary.replace(filename)
            return
        except PermissionError:
            if attempt == 7:
                raise
            time.sleep(min(.025 * (attempt + 1), .2))


def _write_csv(filename, rows, fields):
    with Path(filename).open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def _available_port():
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def passenger_progress(service):
    """Keep original completed passengers distinct from completed taxi legs."""
    micro = service._microtransit_report or {}
    journeys = service._journey_report
    passenger_report = journeys if journeys is not None else micro
    return {"served_passengers": passenger_report.get("served_passengers"),
            "taxi_leg_passengers": micro.get("served_passengers")}


def run_trial(context, *, output_dir, taxi_count, max_wait_seconds, simulation_seed,
              demand_seed=42, dispatch_interval_seconds=30, demand_multiplier=1,
              reservation_lookahead_seconds=0, service_strategy=None,
              patience_policy=None, replay_interval_seconds=None):
    """Collect one fresh native run; partial failures retain an error artifact."""
    output = Path(output_dir).resolve()
    output.mkdir(parents=True, exist_ok=True)
    if (output / "metrics.json").exists() or (output / "configuration.json").exists():
        raise ValueError(f"Trial output already exists: {output}; choose a new directory")
    simulation_seed = TransitService._validate_simulation_seed(simulation_seed)
    if isinstance(taxi_count, bool) or not isinstance(taxi_count, int) or not 0 <= taxi_count <= 1000:
        raise ValueError("taxi_count must be an integer from 0 to 1000")
    if not math.isfinite(max_wait_seconds) or not 0 < max_wait_seconds <= 86400:
        raise ValueError("max_wait_seconds must be positive and no more than a day")
    template = context["template_service"]
    service = TransitService(step_size=template.step_size, default_taxi_count=taxi_count,
                             demand_seed=demand_seed, simulation_seed=simulation_seed,
                             refresh_interval_seconds=dispatch_interval_seconds,
                             reservation_lookahead_seconds=reservation_lookahead_seconds)
    # The parsed immutable road graph is shared across sequential fresh trials.
    service.roads, service.road_index = template.roads, template.road_index
    service.network_label = template.network_label
    service.set_baseline(context["bundle"])
    service.set_demand_model({"seed": demand_seed, "multiplier": demand_multiplier})
    service.demand["max_wait_seconds"] = float(max_wait_seconds)
    service.set_service_strategy(service_strategy or {"mode": "door_to_door"})
    from demo.transit_dashboard.helpers.transit_patience import validate_patience
    service.patience_policy = validate_patience(patience_policy)
    if reservation_lookahead_seconds and service.patience_policy["family"] != "disabled":
        raise ValueError("Cumulative patience currently requires reactive dispatch without reservation lookahead")
    metadata = service.baseline_metadata
    settings = {"taxi_count": taxi_count, "max_wait_seconds": max_wait_seconds,
                "simulation_seed": simulation_seed, "demand_seed": demand_seed,
                "dispatch_interval_seconds": dispatch_interval_seconds, "demand_multiplier": demand_multiplier,
                "duration_seconds": metadata["duration_seconds"], "service_date": metadata["service_date"],
                "start_time": metadata["start_time"], "step_size": service.step_size,
                "microtransit_capacity": 6,
                "fleet_placement_policy": context.get("fleet_placement_policy", "annual_origin_weighted"),
                "dispatch_policy": "oldest_request_nearest_available",
                "reservation_lookahead_seconds": reservation_lookahead_seconds,
                **bus_supply_settings(metadata),
                "service_strategy": copy.deepcopy(service.service_strategy),
                "patience_policy": copy.deepcopy(service.patience_policy),
                "replay_interval_seconds": replay_interval_seconds}
    service.calibration_run = {"status": "running", "message": "Collecting an independent calibration trial."}
    _write_json(output / "configuration.json", {**settings, "source_hashes": context["source_hashes"],
                                                "source_paths": context["source_paths"],
                                                "native_runtime": context["native_runtime"]})
    client = handles = None
    started = time.monotonic()
    def progress(stage):
        _write_json(output / "progress.json", {"stage": stage, "elapsed_seconds": service.elapsed,
            "horizon_seconds": service.simulation_horizon_seconds,
            "generated_requests": service.generated_requests,
            **passenger_progress(service),
            "wall_seconds": time.monotonic() - started})
    try:
        progress("starting")
        if not context["preview"]:
            from demo.transit_dashboard.helpers.client import TransitDemoClient
            from utils.simulation_setup import prepare_sim_dirs
            from demo.transit_dashboard.helpers.launch import run_simulation_in_docker
            config = copy.deepcopy(context["config"])
            config.name = "transit_calibration_" + uuid.uuid4().hex[:10]
            config.random_seeds = [simulation_seed]
            port = _available_port()
            config.metsr_port = [port]
            prepare_sim_dirs(config)
            print(f"{output.name}: starting isolated native simulator", flush=True)
            handles = run_simulation_in_docker(config)
            client = TransitDemoClient("127.0.0.1", port, config=config, sim_folder=config.sim_dirs[0],
                                 max_connection_attempts=180, max_connection_wait=180, timeout=120)
            service.client, service.mode = client, "live"
            service.tick = service.start_tick = int(client.current_tick or 0)
            _write_json(output / "native_run.json", {"simulation_directory": str(Path(config.sim_dirs[0]).resolve()),
                                                    "port": port, "image": config.docker_image,
                                                    "start_tick": service.start_tick})
        print(f"{output.name}: applying {len(service.stops)} stops and {len(service.lines)} routes", flush=True)
        progress("deploying")
        if replay_interval_seconds is not None:
            from .visualization_recording import NativeReplayRecorder
            service.replay_recorder = NativeReplayRecorder(output, interval_seconds=replay_interval_seconds)
            service.replay_recorder.write_scene(service)
        service.deploy(taxi_count)
        if client and service._bus_supply:
            from demo.transit_dashboard.helpers.transit_observed import native_records
            contract = []
            for record in native_records(service._bus_supply, service.lines, service.stops, service.start_tick, service.step_size):
                for run in record["runs"]:
                    contract.append({**{key: value for key, value in run.items() if key != "trajectory"},
                        "sourceVehicleId": record["sourceVehicleId"],
                        "trajectory_sha256": hashlib.sha256(json.dumps(run["trajectory"], separators=(",", ":")).encode()).hexdigest()})
            _write_json(output / "native_run_contract.json", contract)
        feeder_policy = service.service_strategy.get("feeder_fleet_policy", "shared")
        print(f"{output.name}: deployed initial pool of {taxi_count} six-seat taxis; "
              f"feeder policy {feeder_policy}; collecting results", flush=True)
        while service.elapsed < service.simulation_horizon_seconds:
            service.step(min(900, service.simulation_horizon_seconds - service.elapsed), compact=True)
            if client and not service._microtransit_report.get("available"):
                raise RuntimeError("Native metrics became unavailable: " + service._microtransit_report.get("reason", "unknown"))
            progress("simulating")
            print(f"{output.name}: {service.elapsed / 3600:g}h, "
                  f"{service.generated_requests} requests, "
                  f"{passenger_progress(service)['served_passengers']} passengers served", flush=True)
        service.calibration_run = {"status": "unvalidated", "message": "Trial complete; comparison and validation are required."}
        result = {**service.results(), "configuration": settings, "source_hashes": context["source_hashes"],
                  "bus_supply": copy.deepcopy(metadata.get("bus_supply")),
                  "native_version": context["native_version"], "output_dir": str(output),
                  "wall_seconds": time.monotonic() - started}
        _write_json(output / "metrics.json", result)
        _write_json(output / "experiment.json", service.export())
        _write_csv(output / "requests.csv", (result.get("microtransit") or {}).get("waiting_time_samples", []),
                   ["taxi_id", "request_id", "passengers", "waiting_seconds", "generation_tick",
                    "pickup_tick", "completion_tick", "status"])
        fields = list(service.history[0]) if service.history else ["tick", "seconds"]
        _write_csv(output / "history.csv", service.history, fields)
        _write_json(output / "journeys.json", result.get("journeys"))
        _write_json(output / "performance.json", client.get_rpc_profile() if client else {"mode": "preview"})
        if client:
            from demo.transit_dashboard.helpers.transit import records, checked
            if service.observed_bus_registry:
                _write_json(output / "native_bus_journals.json", records(checked(
                    client.query_bus(sorted(service.observed_bus_registry.values())))))
            if service.microtransit_metrics.taxi_ids:
                # Every active row was captured at the final paused boundary.
                # Retired rows remain frozen, so an audit includes all created
                # taxis even when they are no longer in native query results.
                _write_json(output / "native_taxi_metrics.json", service.microtransit_metrics.final_fleet_records)
            _write_json(output / "vehicle_lifecycle.json", {
                **service.microtransit_metrics.fleet_summary,
                "feeder_fleet_policy": feeder_policy,
                "feeder_reuse_radius_miles": (service.service_strategy.get("feeder_reuse_radius_miles")
                                              if service.reactive_feeders else None),
                "feeder_reuse_distance_definition": ("Current vehicle-to-pickup projected straight-line distance"
                                                      if service.reactive_feeders else "not_applicable"),
                "vehicles": service.microtransit_metrics.vehicle_registration_records})
        progress("completed")
        return result
    except Exception as error:
        progress("failed")
        _write_json(output / "failure.json", {"error": str(error), "elapsed_seconds": service.elapsed,
                                              "configuration": settings, "wall_seconds": time.monotonic() - started,
                                              "diagnostic": getattr(error, "diagnostic", None)})
        raise
    finally:
        if service.replay_recorder is not None:
            service.replay_recorder.close()
        service.close()
        if client:
            client.close()
        if handles:
            handles.cleanup()
