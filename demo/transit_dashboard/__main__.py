"""Run from the repository root: python -m demo.transit_dashboard."""
import argparse
import copy
import json
import math
import os
import sys
from pathlib import Path
from demo import host_input

from demo.transit_dashboard.server import make_server, serve
from demo.transit_dashboard.default_plan import load_first_route
from demo.transit_dashboard.network_data import prepare_bundled_network
from demo.transit_dashboard.charging_data import prepare_bundled_charging, DEFAULT_CHARGING_PATH
from demo.transit_dashboard.calibration_profile import file_hash, load_calibrated_profile
from demo import read_run_config
from utils.simulation_launch import ensure_launch_port_available
from demo.transit_dashboard.helpers.transit import TransitService, mounted_network_path, validate_demand_seed
from demo.transit_dashboard.helpers.transit_journeys import parse_feeder_reuse_radius

ROOT = Path(__file__).resolve().parents[2]
BASELINE_DATA = Path(__file__).with_name("baseline_data")


def main():
    parser = argparse.ArgumentParser(description="Plan Birmingham transit service and measure it in METS-R SIM", allow_abbrev=False)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--preview", action="store_true", help="Plan and preview demand without service simulation")
    modes.add_argument("--attach", action="store_true", help="Connect to a fresh SIM using the supplied demo config")
    modes.add_argument("--launch", action="store_true", help="Launch a fresh owned simulator without stopping existing instances (default)")
    parser.add_argument("--config", default=str(Path(__file__).with_name("config.json")))
    parser.add_argument("--host", default="localhost", help="METS-R websocket host")
    parser.add_argument("--sim-port", type=int, default=4000)
    parser.add_argument("--port", type=int, default=8090, help="Local dashboard HTTP port")
    parser.add_argument("--network-file", help="Override SUMO network path; must match attached SIM")
    parser.add_argument("--scenario", help="Load a saved stops/lines JSON before applying it")
    parser.add_argument("--demand", help="Load a demand JSON before running")
    parser.add_argument("--transit-data", type=Path,
                        help="Override bundled baseline_data with a source directory (or set TRANSIT_DATA_DIR)")
    parser.add_argument("--annual-model", type=Path,
                        help="Explicit annual demand model JSON; overrides ordinary/profile model selection")
    parser.add_argument("--service-date", help="First local service date (default: observed GPS window; explicit 2023 dates retain historical GTFS)")
    parser.add_argument("--bus-supply", choices=("auto", "observed", "recovered", "gtfs"), default="auto",
                        help="Bus mode: observed GPS trajectory replay (default when available), recovered GPS stop timetables with native bus motion, or physical GTFS buses")
    parser.add_argument("--gps-gap-policy", choices=("timetable", "unavailable"), default="timetable",
                        help="Use labeled published-timetable fallback or leave missing GPS collection periods unavailable")
    parser.add_argument("--bus-gps-path", type=Path, help="Override the prepared observed_service.json.gz bundle")
    parser.add_argument("--start-time", default="00:00:00", help="Window start in local service time (default: midnight)")
    duration = parser.add_mutually_exclusive_group()
    duration.add_argument("--days", type=int, help="Consecutive service days (weekday reference: 5; ordinary model: 7)")
    duration.add_argument("--duration-hours", type=float, help="Custom window in hours, e.g. 4 or 168")
    parser.add_argument("--route-id", default="all", help="GTFS route ID, or all for the complete scheduled network (default)")
    parser.add_argument("--synthetic", action="store_true", help="Use the editable illustrative route and uniform demand")
    parser.add_argument("--demand-seed", type=validate_demand_seed,
                        help="Seed for the annual demand sample (default: 42)")
    parser.add_argument("--mean-daily-requests", type=float,
                        help="Mean requests/day across active weekdays (Monday-Friday in the weekday reference)")
    parser.add_argument("--daily-demand-cv", type=float,
                        help="Within-weekday variability: RMS active-weekday standard deviation / active-day mean (0-3)")
    parser.add_argument("--demand-multiplier", type=float,
                        help="Scale the baseline daily demand (0-3; default 1)")
    parser.add_argument("--simulation-seed", type=TransitService._validate_simulation_seed,
                        help="Native simulator random seed, separate from demand sampling")
    parser.add_argument("--taxi-count", type=int, help="Initial shared microtransit fleet size; reactive connecting service uses it for direct trips and direct fallbacks")
    parser.add_argument("--max-wait-seconds", type=float, help="Override the maximum microtransit request wait")
    parser.add_argument("--dispatch-interval-seconds", type=float, help="Override the dispatch/refresh interval")
    parser.add_argument("--service-strategy", choices=("door_to_door", "intermodal"), default="door_to_door")
    parser.add_argument("--feeder-fleet-policy", choices=("shared", "reactive_bus_stop"), default="reactive_bus_stop",
                        help="Connecting feeders: reuse a separate feeder pool, creating a six-seat taxi at the closest bus stop when none qualifies (default), or use the shared fleet")
    parser.add_argument("--feeder-reuse-radius-miles", type=parse_feeder_reuse_radius, default=5.0,
                        help="Reuse available feeder taxis within this projected map-distance radius (0–100 miles; default 5). Use unlimited only to reproduce the prior policy")
    parser.add_argument("--detour-ratio", type=float, default=1.5, help="Maximum planned connecting distance / direct road distance")
    parser.add_argument("--feeder-distance-ratio", type=float, default=0.5,
                        help="Alpha: first-mile + last-mile < alpha * direct distance (0-1; weekday reference 0.75, ordinary default 0.5)")
    parser.add_argument("--transfer-buffer-seconds", type=float, default=60)
    parser.add_argument("--max-bus-wait-seconds", type=float, default=None,
                        help="Optional finite bus-wait cap; default waits for the next qualifying departure without a time cap")
    parser.add_argument("--connection-selection", choices=("distance_only", "timetable_feasible"), default="distance_only",
                        help="Initial stop-pair policy; timetable_feasible preserves the historical departure filter")
    parser.add_argument("--reservation-lookahead-seconds", type=float,
                        help="Override known-reservation horizon for empty-vehicle repositioning (0–3600 seconds)")
    parser.add_argument("--calibrated-profile", type=Path, default=BASELINE_DATA / "calibrated_scenario.json")
    parser.add_argument("--weekday-profile", type=Path, default=BASELINE_DATA / "weekday_scenario.json",
                        help="Portable Monday-Friday effective-patience reference with recorded fit quality")
    parser.add_argument("--ignore-calibration-profile", action="store_true", help="Ignore fitted settings; use the ordinary annual model unless --annual-model is set")
    args = parser.parse_args()
    weekday_profile = None
    explicit_arguments = {part.split("=")[0] for part in sys.argv[1:]}
    if not (args.ignore_calibration_profile or args.scenario or args.synthetic or args.demand
            or ("--calibrated-profile" in explicit_arguments and "--weekday-profile" not in explicit_arguments)):
        from demo.transit_dashboard.weekday_profile import load_weekday_profile, apply_default_arguments
        try:
            weekday_profile = load_weekday_profile(args.weekday_profile)
            if weekday_profile is None and "--weekday-profile" in explicit_arguments:
                parser.error(f"Weekday reference does not exist: {args.weekday_profile}")
            if weekday_profile:
                apply_default_arguments(args, weekday_profile, explicit_arguments)
        except (OSError, ValueError, KeyError) as exc:
            parser.error(f"Cannot load weekday reference: {exc}")
    duration_seconds = (args.duration_hours * 3600 if args.duration_hours is not None
                        else (args.days if args.days is not None else 7) * 86400)
    if not math.isfinite(duration_seconds) or not 0 < duration_seconds <= 31 * 86400:
        parser.error("Choose a positive duration of at most 31 days")
    if args.mean_daily_requests is not None and (not math.isfinite(args.mean_daily_requests) or not 0 <= args.mean_daily_requests <= 5000):
        parser.error("--mean-daily-requests must be between 0 and 5,000")
    if args.daily_demand_cv is not None and (not math.isfinite(args.daily_demand_cv) or not 0 <= args.daily_demand_cv <= 3):
        parser.error("--daily-demand-cv must be between 0 and 3")
    if args.demand_multiplier is not None and (not math.isfinite(args.demand_multiplier) or not 0 <= args.demand_multiplier <= 3):
        parser.error("--demand-multiplier must be between 0 and 3")
    if args.taxi_count is not None and not 0 <= args.taxi_count <= 1000:
        parser.error("--taxi-count must be between 0 and 1000")
    if args.max_wait_seconds is not None and (not math.isfinite(args.max_wait_seconds) or not 0 < args.max_wait_seconds <= 86400):
        parser.error("--max-wait-seconds must be positive and no more than 86400")
    if args.dispatch_interval_seconds is not None and (not math.isfinite(args.dispatch_interval_seconds) or not .1 <= args.dispatch_interval_seconds <= 3600):
        parser.error("--dispatch-interval-seconds must be between 0.1 and 3600")
    if args.reservation_lookahead_seconds is not None and (not math.isfinite(args.reservation_lookahead_seconds) or not 0 <= args.reservation_lookahead_seconds <= 3600):
        parser.error("--reservation-lookahead-seconds must be between 0 and 3600")
    if not math.isfinite(args.feeder_distance_ratio) or not 0 <= args.feeder_distance_ratio <= 1:
        parser.error("--feeder-distance-ratio must be between 0 and 1")
    if (args.scenario or args.synthetic or args.demand) and (args.mean_daily_requests is not None or args.daily_demand_cv is not None or args.annual_model is not None):
        parser.error("Annual demand controls require the baseline; omit --scenario, --synthetic and --demand")
    args.launch = not (args.preview or args.attach)
    os.chdir(ROOT)
    handles, client, service, server = None, None, None, None
    try:
        # Hold the actual listening socket throughout startup, avoiding a race
        # between checking a port and binding it after simulator initialization.
        # In particular, a duplicate launch must not clear the running SIM.
        try:
            server = make_server(None, port=args.port)
        except OSError as exc:
            parser.error(
                f"Cannot bind dashboard http://127.0.0.1:{args.port}: {exc}. "
                "Stop the dashboard already using that port, or choose another "
                "HTTP port with --port. No simulator was changed."
            )
        config = read_run_config(args.config)
        profile = {"status": "pending_targets", "message": "No calibration profile is applied to this scenario."}
        if not (weekday_profile or args.ignore_calibration_profile or args.scenario or args.synthetic or args.demand):
            profile = load_calibrated_profile(args.calibrated_profile)
        fitted = profile.get("parameters", {}) if profile.get("status") == "calibrated" else {}
        if args.simulation_seed is not None:
            config.random_seeds = [args.simulation_seed]
        simulation_seed = getattr(config, "random_seeds", [42])[0]
        if args.network_file:
            config.network_file = args.network_file
        try:
            network = prepare_bundled_network(host_input(config, config.network_file))
            charging_file = getattr(config, "charging_station_file", None)
            if charging_file:
                prepare_bundled_charging(host_input(config, charging_file))
        except (OSError, ValueError) as exc:
            parser.error(f"Cannot prepare the bundled Birmingham network: {exc}")
        # SIMULATION_STOP_TIME uses minutes and sizes time-indexed native data.
        # The dashboard also enforces its own horizon in synchronized mode.
        config.simulation_stop_time = max(getattr(config, "simulation_stop_time", 0) or 0,
                                          math.ceil(duration_seconds / 60) + 1)
        # Read and validate the selected experiment before changing any simulator.
        service = TransitService(city="Birmingham", step_size=config.sim_step_size,
                                 network_file=network, default_taxi_count=300,
                                 demand_seed=args.demand_seed if args.demand_seed is not None else 42)
        service.simulation_seed = simulation_seed
        if args.scenario:
            service.set_scenario(json.loads(Path(args.scenario).read_text(encoding="utf-8")))
        elif args.synthetic:
            scenario = load_first_route(network, service.road_index)
            if scenario is not None:
                service.set_scenario(scenario)
        else:
            from demo.transit_dashboard.baseline import load_baseline
            try:
                baseline_options = dict(data_root=args.transit_data, service_date=args.service_date,
                    start_time=args.start_time, duration_seconds=duration_seconds, route_id=args.route_id,
                    bus_supply=args.bus_supply, gps_gap_policy=args.gps_gap_policy, bus_gps_path=args.bus_gps_path)
                if args.annual_model is not None:
                    baseline_options["annual_model_path"] = args.annual_model
                bundle = None
                if fitted:
                    from demo.transit_dashboard.experiment import source_fingerprints
                    model_root = args.transit_data or Path(os.environ.get("TRANSIT_DATA_DIR") or BASELINE_DATA)
                    model_file = args.annual_model or model_root / "paratransit_process" / Path(profile["targets"]["demand_model"]["filename"]).name
                    try:
                        candidate = load_baseline(network, service.road_index,
                            **{**baseline_options, "annual_model_path": model_file})
                        current_hashes = source_fingerprints(config, candidate, network)
                        current_hashes["targets"] = file_hash(model_root / "calibration" / "targets.json")
                        profile = load_calibrated_profile(args.calibrated_profile,
                            source_hashes=current_hashes)
                        if profile.get("status") == "calibrated":
                            bundle = candidate
                    except (OSError, ValueError) as exc:
                        profile = {"status": "unvalidated", "message": f"Calibration inputs no longer match: {exc}"}
                    fitted = profile.get("parameters", {}) if profile.get("status") == "calibrated" else {}
                if bundle is None:
                    bundle = load_baseline(network, service.road_index, **baseline_options)
                service.set_baseline(bundle)
                if weekday_profile:
                    from demo.transit_dashboard.experiment import source_fingerprints
                    current_hashes = source_fingerprints(config, bundle, network)
                    expected_hashes = weekday_profile.get("source_hashes", {})
                    mismatches = [key for key in ("network", "demand_model", "observed_bus", "gtfs", "native_patch", "orchestration")
                                  if key in expected_hashes and current_hashes.get(key) != expected_hashes[key]]
                    if mismatches:
                        weekday_profile["overrides"] = sorted(set(weekday_profile.get("overrides", [])) | set(mismatches))
                if bundle.get("annual_model") is not None:
                    parameters = {"seed": args.demand_seed if args.demand_seed is not None else fitted.get("demand_seed", 42),
                                  "multiplier": args.demand_multiplier if args.demand_multiplier is not None else fitted.get("demand_multiplier", 1)}
                    if args.mean_daily_requests is not None:
                        parameters["mean_requests_per_day"] = args.mean_daily_requests
                    if args.daily_demand_cv is not None:
                        parameters["daily_cv"] = args.daily_demand_cv
                    service.set_demand_model(parameters)
                if charging_file and host_input(config, charging_file).resolve() == DEFAULT_CHARGING_PATH.resolve():
                    observed_buses = bundle.get("bus_supply", {}).get("mode") == "observed_replay"
                    service.baseline_metadata["energy_assumptions"] = {
                        "charging_layout": "Supplied modeled charger-at-bus-stop scenario; not an observed charging inventory",
                        "station_count": 1224,
                        "ports_per_station": "1 L2, 1 DCFC, 1 bus port",
                        "automatic_taxi_charging": not bool(getattr(config, "charging_controlled_by_control_apis", True)),
                        "battery_model": ("Finite native taxi batteries; observed bus replay has no bus energy/charging model"
                                          if observed_buses else "Finite native bus and taxi batteries; charging can affect service outcomes"),
                    }
                    service.baseline_metadata["limitations"].append(
                        "Taxi energy operation uses the supplied modeled charger-at-bus-stop layout, not measured charging infrastructure. "
                        + ("Bus positions are exogenous replay; bus energy and charging are not modeled."
                           if observed_buses else "Native bus fleet assignments, travel/dwell behavior and charging are not calibrated by the GPS replay reference."))
                service.default_taxi_count = bundle["metadata"].get("suggested_taxi_count", 300)
                if fitted:
                    service.default_taxi_count = fitted["taxi_count"]
                    service.demand["max_wait_seconds"] = fitted["max_wait_seconds"]
                    service.refresh_interval_seconds = fitted["dispatch_interval_seconds"]
                    service.set_reservation_lookahead(fitted["reservation_lookahead_seconds"])
                    if args.simulation_seed is None:
                        simulation_seed = profile["calibration_seeds"][0]
                        config.random_seeds = [simulation_seed]
                        service.simulation_seed = simulation_seed
                print(f"Loaded transit baseline and annual demand model: {bundle['metadata'].get('service_date', args.service_date or 'automatic')}, {args.start_time}, "
                      f"{duration_seconds / 86400:g} days, route selection {args.route_id}")
            except (OSError, ValueError, ImportError) as exc:
                message = f"Real-data baseline unavailable: {exc}. Supply --transit-data and the Birmingham network, or use --synthetic."
                if not args.preview:
                    parser.error(message)
                print(message)
                service.set_demand({"mode": "events", "events": [], "max_wait_seconds": 600})
                service.baseline_metadata = {"status": "unavailable", "message": message}
        if args.demand:
            service.set_demand(json.loads(Path(args.demand).read_text(encoding="utf-8")))
        if args.taxi_count is not None:
            service.default_taxi_count = args.taxi_count
        if args.max_wait_seconds is not None:
            service.demand["max_wait_seconds"] = args.max_wait_seconds
        if args.dispatch_interval_seconds is not None:
            service.refresh_interval_seconds = args.dispatch_interval_seconds
        if args.reservation_lookahead_seconds is not None:
            service.set_reservation_lookahead(args.reservation_lookahead_seconds)
        if weekday_profile:
            service.patience_policy = {**weekday_profile["patience_policy"], "seed": simulation_seed}
        try:
            service.set_service_strategy({"mode": args.service_strategy, "detour_ratio_limit": args.detour_ratio,
                "feeder_fleet_policy": args.feeder_fleet_policy,
                "feeder_reuse_radius_miles": args.feeder_reuse_radius_miles,
                "connection_selection": args.connection_selection,
                "feeder_distance_ratio_limit": args.feeder_distance_ratio,
                "transfer_buffer_seconds": args.transfer_buffer_seconds, "max_bus_wait_seconds": args.max_bus_wait_seconds})
        except ValueError as exc:
            parser.error(str(exc))
        if not args.preview:
            if not network.is_file():
                parser.error(f"Birmingham SUMO network is unavailable: {network}. Supply --network-file or install the ignored Birmingham data.")
            if args.launch:
                try:
                    launch_network = mounted_network_path(network, config)
                    from demo.transit_dashboard.microtransit_runtime import prepare_microtransit_runtime
                    service.microtransit_runtime = prepare_microtransit_runtime(config)
                    if weekday_profile:
                        current_hashes = source_fingerprints(config, bundle, network, native=service.microtransit_runtime)
                        expected_native = weekday_profile.get("source_hashes", {}).get("native_image")
                        if expected_native and current_hashes.get("native_image") != expected_native:
                            weekday_profile["overrides"] = sorted(set(weekday_profile.get("overrides", [])) | {"native image"})
                    if profile.get("status") == "calibrated":
                        current_hashes = source_fingerprints(config, bundle, network, native=service.microtransit_runtime)
                        current_hashes["targets"] = file_hash(model_root / "calibration" / "targets.json")
                        profile = load_calibrated_profile(args.calibrated_profile,
                            source_hashes=current_hashes)
                except (OSError, ValueError, RuntimeError) as exc:
                    parser.error(str(exc))
            if args.launch:
                try:
                    ensure_launch_port_available(args.host, args.sim_port, wait_seconds=10)
                except RuntimeError as exc:
                    parser.error(str(exc))
            from demo.transit_dashboard.helpers.client import TransitDemoClient
            if args.launch:
                from utils.simulation_setup import prepare_sim_dirs
                from demo.transit_dashboard.helpers.launch import run_simulation_in_docker
                config.network_file = launch_network
                config.metsr_port = [args.sim_port]
                prepare_sim_dirs(config)
                handles = run_simulation_in_docker(config)
            client = TransitDemoClient(args.host, args.sim_port, config=config,
                                 sim_folder=config.sim_dirs[0] if handles else None,
                                 max_connection_attempts=120, max_connection_wait=120)
            service.client, service.mode = client, "live"
            service.tick = service.start_tick = int(getattr(client, "current_tick", 0) or 0)
            if handles:
                def restart_for_seed(seed):
                    # Only this pristine, dashboard-owned container is replaced.
                    # Prepare all replacement inputs before stopping it.
                    nonlocal config, client, handles
                    replacement = copy.deepcopy(config)
                    replacement.random_seeds = [seed]
                    prepare_sim_dirs(replacement)
                    if client:
                        client.close()
                    if handles:
                        handles.cleanup()
                    client = handles = None
                    service.client = None
                    handles = run_simulation_in_docker(replacement)
                    client = TransitDemoClient(args.host, args.sim_port, config=replacement,
                                         sim_folder=replacement.sim_dirs[0],
                                         max_connection_attempts=120, max_connection_wait=120)
                    config = replacement
                    service.client = client
                service.simulation_seed_setter = restart_for_seed
        if args.attach and profile.get("status") == "calibrated":
            profile = {"status": "unvalidated", "message": "Recorded settings were loaded, but the attached simulator's native image fingerprint has not been verified."}
        if args.attach and weekday_profile:
            weekday_profile["overrides"] = sorted(set(weekday_profile.get("overrides", [])) | {"attached native image unverified"})
        if weekday_profile:
            service.calibration_run = {"status": "effective_patience_reference",
                "message": weekday_profile["message"], "fit_status": weekday_profile["fit_status"],
                "patience_policy": service.patience_policy, "evaluation": weekday_profile.get("evaluation"),
                "qualification": weekday_profile["qualification"],
                "changed_settings": weekday_profile.get("overrides", [])}
            if weekday_profile.get("overrides"):
                service.calibration_run["message"] += " Explicit scenario overrides are active. Recorded fit checks describe the reference inputs."
        elif profile.get("status") == "calibrated":
            service.set_calibration_profile(profile)
        else:
            service.calibration_run = profile
        serve(service, server=server)
    finally:
        if server:
            server.server_close()
        if service:
            service.close()
        if client:
            client.close()
        if handles:
            handles.cleanup()


if __name__ == "__main__":
    main()
