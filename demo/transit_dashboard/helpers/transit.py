"""Shared transit planning and demand orchestration for the local demos.

METS-R owns movement, boarding and service outcomes. Preview mode only previews
the plan and injected demand; it deliberately never fabricates service scores.
"""
from __future__ import annotations

import copy
import math
import random
import threading
import xml.etree.ElementTree as ET
from pathlib import Path

from demo.transit_dashboard.helpers.transit_routes import fixed_route_paths, road_components
from demo.transit_dashboard.helpers.transit_reservations import ReservationLookahead, validate_lookahead
from demo.transit_dashboard.helpers.transit_performance import TransitPerformance, timed_phase


def mounted_network_path(network, config, repo_root=None):
    """Translate a host SUMO path to the launcher's data mount namespace."""
    root = Path(repo_root) if repo_root else Path(__file__).resolve().parents[3]
    data_source = Path(getattr(config, "thin_run_data_source", None) or root / "data").resolve()
    try:
        relative = Path(network).resolve().relative_to(data_source)
    except ValueError as exc:
        raise ValueError("--launch requires the network inside the configured thin_run_data_source "
                         f"({data_source}); place the inputs there or attach to a prepared SIM") from exc
    return "data/" + relative.as_posix()


def records(response):
    if not isinstance(response, dict) or response.get("status") in {"error", "failed"}:
        raise RuntimeError(f"METS-R query failed: {response}")
    data = response.get("data")
    if not isinstance(data, list) or any(not isinstance(r, dict) or r.get("status") in {"error", "failed"} for r in data):
        raise RuntimeError(f"METS-R returned malformed or failed records: {response}")
    return data


def fleet_ids(response, key):
    if not isinstance(response, dict) or response.get("status") in {"error", "failed", "partial"} or not isinstance(response.get(key), list):
        raise RuntimeError(f"METS-R did not return a valid {key} fleet index: {response}")
    return response[key]


def checked(response):
    """Fail visibly on partial command success; never silently retry mutations."""
    bad = [r for r in records(response) if r.get("status", "ok") != "ok"]
    if response.get("status", "ok") != "ok" or bad:
        raise RuntimeError(f"METS-R command was not fully accepted: {response}")
    return response


def query_zone_counters(client, zone_ids, field_mask_supported=False):
    """Read only cumulative counters when the native optional mask is available."""
    if field_mask_supported:
        return client.query_zone(zone_ids, field_mask=[
            "dropoffBusPassengers", "dropoffTaxiPassengers", "leftBusPassengers", "leftTaxiPassengers"])
    return client.query_zone(zone_ids)


def positive_int(value, name, maximum=100000):
    if isinstance(value, bool) or int(value) != float(value) or not 1 <= int(value) <= maximum:
        raise ValueError(f"{name} must be an integer between 1 and {maximum}")
    return int(value)


def finite(value, name):
    number = float(value)
    if not math.isfinite(number):
        raise ValueError(f"{name} must be finite")
    return number


def validate_demand_seed(value):
    """Use a JSON/browser-safe integer seed, including zero."""
    message = "Demand seed must be an integer between 0 and 4294967295"
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        raise ValueError(message) from None
    if isinstance(value, bool) or not number.is_integer() or not 0 <= number <= 4294967295:
        raise ValueError(message)
    return int(number)


def load_network(filename):
    """Read driveable SUMO edge geometry without loading a large XML tree."""
    roads = []
    offset = (0.0, 0.0)
    connections = {}
    for _, element in ET.iterparse(filename, events=("end",)):
        if element.tag == "location":
            offset = tuple(float(v) for v in element.get("netOffset", "0,0").split(",")[:2])
        if element.tag == "connection":
            connections.setdefault(element.get("from"), set()).add(element.get("to"))
            element.clear()
        if element.tag != "edge":
            continue
        if not element.get("id", "").startswith(":"):
            for lane in element.findall("lane"):
                allowed = lane.get("allow", "").split()
                denied = lane.get("disallow", "").split()
                if (allowed and "bus" not in allowed and "passenger" not in allowed) or "all" in denied:
                    continue
                shape = [[float(v) for v in point.split(",")[:2]] for point in lane.get("shape", "").split()]
                # SIM removes SUMO's normalization offset before transforming.
                # add_zone(transform_coord=True) and query_vehicle(...True) use
                # those de-offset coordinates, not raw normalized lane shapes.
                shape = [[point[0] - offset[0], point[1] - offset[1]] for point in shape]
                if len(shape) >= 2:
                    roads.append({"id": element.get("id"), "shape": shape})
                    break
        element.clear()
    if not roads:
        raise ValueError(f"No driveable roads found in {filename}")
    ids = {r["id"] for r in roads}
    has_incoming = set()
    for road in roads:
        road["next"] = sorted(connections.get(road["id"], set()) & ids)
        has_incoming.update(target for target in road["next"] if target != road["id"])
    # Keep boundary/dead-end roads for drawing and routing, but do not place stops
    # there. Count connections to other driveable roads, excluding self-loops.
    for road in roads:
        road["stop_eligible"] = (road["id"] in has_incoming
                                 and any(target != road["id"] for target in road["next"]))
    return roads


def preview_roads():
    """Schematic fallback, never used to command a live simulator."""
    return [{"id": f"preview-{i}", "shape": [[x, y], [x + 500, y + 40]], "stop_eligible": True}
            for i, (x, y) in enumerate(((0, 0), (500, 40), (1000, 80), (1500, 120)))]


class TransitService:
    dispatch_policy = "oldest_request_nearest_available"

    def __init__(self, client=None, city="Birmingham", step_size=0.2,
                 visualizer=None, network_file=None, default_taxi_count=8, demand_seed=42,
                 refresh_interval_seconds=30, fixed_routes=False, simulation_seed=42,
                 reservation_lookahead_seconds=0):
        self.client, self.city, self.visualizer = client, city, visualizer
        self.default_demand_seed = validate_demand_seed(demand_seed)
        self.simulation_seed = self._validate_simulation_seed(simulation_seed)
        self.simulation_seed_setter = None
        self.simulation_ready = True
        self.reservation_lookahead_seconds = validate_lookahead(reservation_lookahead_seconds)
        self._reservations = ReservationLookahead(self.reservation_lookahead_seconds)
        self._reservation_next_control_tick = None
        self.calibration_run = {"status": "pending_targets", "message": "Calibration has not been completed for this scenario."}
        # A private generator keeps demand independent of Scenic/SIM randomness,
        # UI refreshes, and the size or number of simulation steps requested.
        self._demand_rng = random.Random(self.default_demand_seed)
        self.default_taxi_count = (0 if default_taxi_count == 0 else
                                   positive_int(default_taxi_count, "default_taxi_count", 1000))
        self.step_size = finite(step_size, "step_size")
        if self.step_size <= 0:
            raise ValueError("step_size must be positive")
        self.refresh_interval_seconds = finite(refresh_interval_seconds, "refresh_interval_seconds")
        if self.refresh_interval_seconds < self.step_size:
            raise ValueError("Refresh interval must be at least one simulator tick")
        self.lock = threading.RLock()
        self.performance = TransitPerformance()
        self.mode = "live" if client is not None else "preview"
        if network_file and Path(network_file).is_file():
            self.roads = load_network(network_file)
            self.network_label = str(network_file)
        elif client is not None:
            raise FileNotFoundError(f"SUMO network required for live stop planning: {network_file}")
        else:
            self.roads = preview_roads()
            self.network_label = f"Schematic preview: {city} network files unavailable"
        self.road_index = {r["id"]: r for r in self.roads}
        self._road_components = None
        # Schematic previews have no directed topology to compile into paths.
        self.fixed_routes = bool(fixed_routes and all("next" in r for r in self.roads))
        stop_roads = [road for road in self.roads if road["stop_eligible"]]
        if not stop_roads:
            raise ValueError("No roads have both incoming and outgoing connections for transit stops.")
        self.tick = int(getattr(client, "current_tick", 0) or 0)
        self.start_tick = self.tick
        self.deployed = False
        self.deployment_started = False
        self.selected_vehicle = None
        self.generated_passengers = 0
        self.generated_requests = 0
        self.generated_by_mode = {"bus": 0, "taxi": 0}
        self.generated_requests_by_mode = {"bus": 0, "taxi": 0}
        from demo.transit_dashboard.helpers.transit_metrics import MicrotransitMetricsCollector
        self.microtransit_metrics = MicrotransitMetricsCollector()
        self._microtransit_report = None
        from demo.transit_dashboard.helpers.transit_journeys import DEFAULT_STRATEGY
        self.service_strategy = dict(DEFAULT_STRATEGY)
        self.patience_policy = {"family": "disabled"}
        self.replay_recorder = None
        self._journeys = None
        self._journey_report = None
        self.track_journeys = False
        self.baseline_metadata = None
        self._bus_supply = None
        self._recovered_schedule = False
        self.observed_bus_registry = {}
        self._annual_demand_model = None
        self.microtransit_capacity = 6
        self.simulation_horizon_seconds = None
        self._reference_plan = None
        self._reference_demand = None
        self._reference_annual_demand_model = None
        self.stop_candidates = []
        self.history = []
        self._request_modes = {}
        self._reactive_selector = None
        self._reactive_taxi_ids = set()
        self._reactive_request_taxis = {}
        self._reactive_legs_waiting = {}
        self._reactive_fleet_audit = []
        self._warnings = []
        self._uniform_due = 0.0
        self._uniform_batches = 0
        self._event_index = 0
        self._demand_started = False
        self._latest = None
        self._progress = None
        self._progress_revision = 0
        self._baseline = {}
        # A small editable starter route; users choose real stop roads on the map.
        chosen = [stop_roads[round(i * (len(stop_roads) - 1) / 3)] for i in range(4)]
        # Prefer a real connected chain over roads scattered over the whole city.
        for start in stop_roads:
            chain, seen = [start], {start["id"]}
            while len(chain) < 12:
                options = [self.road_index[r] for r in chain[-1].get("next", [])
                           if r not in seen and self.road_index[r]["stop_eligible"]]
                if not options:
                    break
                next_road = max(options, key=lambda r: len(r.get("next", [])))
                chain.append(next_road)
                seen.add(next_road["id"])
            if len(chain) >= 10:
                chosen = [chain[i] for i in (0, 3, 6, 9)]
                break
        self.stops = [{"id": f"stop-{i + 1}", "name": f"Stop {i + 1}",
                       "road_id": r["id"], "x": r["shape"][0][0], "y": r["shape"][0][1],
                       "zone_id": None, "waiting": 0, "bus_waiting": 0} for i, r in enumerate(chosen)]
        self.lines = [{"id": "line-1", "name": "City connector", "stops": [s["id"] for s in self.stops],
                       "buses": 2, "headway_seconds": 600, "runs": 12}]
        self.demand = {"mode": "uniform", "interval_seconds": 60, "bus_passengers_per_od": 1,
                       "taxi_passengers_per_od": 1, "max_wait_seconds": 600,
                       "seed": self.default_demand_seed}

    @property
    def elapsed(self):
        return (self.tick - self.start_tick) * self.step_size

    def set_service_strategy(self, settings):
        """Choose direct or connecting service before native deployment."""
        from demo.transit_dashboard.helpers.transit_journeys import validate_strategy
        with self.lock:
            if self.deployment_started or self._demand_started:
                raise ValueError("Restart with a fresh simulator to change the service strategy")
            validated = validate_strategy(settings)
            if validated["mode"] == "intermodal" and self.demand["mode"] != "events":
                raise ValueError("Connecting service requires explicit event demand")
            if validated["mode"] == "intermodal" and any(event["mode"] != "taxi" for event in self.demand["events"]):
                raise ValueError("Connecting service requires original door-to-door microtransit requests")
            self.service_strategy = validated
            self.track_journeys = True
            return self.state()

    @property
    def reactive_feeders(self):
        return (self.service_strategy["mode"] == "intermodal"
                and self.service_strategy.get("feeder_fleet_policy") == "reactive_bus_stop")

    def set_scenario(self, scenario, *, _observed_bundle=False, _recovered_bundle=False):
        with self.lock:
            if self.deployment_started:
                raise ValueError("This plan is already applied. Restart the demo with a fresh simulator to edit stops or lines.")
            if self._bus_supply is not None:
                raise ValueError("Observed bus replay is tied to its mapped stops and routes. Load a synthetic or GTFS scenario to edit the fixed network.")
            if self._recovered_schedule:
                raise ValueError("Recovered bus timetables are tied to their source stops and routes. Load a synthetic or GTFS scenario to edit the fixed network.")
            stops, lines = copy.deepcopy(scenario.get("stops", [])), copy.deepcopy(scenario.get("lines", []))
            if not 2 <= len(stops) <= 10000:
                raise ValueError("A scenario needs 2–10,000 stops")
            ids = set()
            for stop in stops:
                stop_id = str(stop.get("id", "")).strip()
                if not stop_id or stop_id in ids:
                    raise ValueError("Stop IDs must be unique and nonempty")
                ids.add(stop_id)
                stop["id"] = stop_id
                stop["name"] = str(stop.get("name", stop_id))[:100]
                if stop.get("road_id") not in self.road_index:
                    raise ValueError(f"Unknown road for stop {stop_id}: {stop.get('road_id')}")
                if not self.road_index[stop["road_id"]]["stop_eligible"]:
                    raise ValueError(f"Road {stop['road_id']} for stop {stop_id} must have both "
                                     "incoming and outgoing connections. Choose a connected road.")
                stop["x"], stop["y"] = finite(stop["x"], "x"), finite(stop["y"], "y")
                stop["zone_id"], stop["waiting"], stop["bus_waiting"] = None, 0, 0
            line_ids = set()
            for line in lines:
                if line.get("supply_mode") == "observed_replay" and not _observed_bundle:
                    raise ValueError("Observed routes require their GPS replay bundle. Use --bus-supply observed instead of importing them as an editable scenario.")
                if line.get("supply_mode") == "recovered_schedule" and not _recovered_bundle:
                    raise ValueError("Recovered routes require their source recovery bundle. Use --bus-supply recovered.")
                if not line.get("id") or line["id"] in line_ids:
                    raise ValueError("Line IDs must be unique and nonempty")
                line_ids.add(line["id"])
                if len(line.get("stops", [])) < 2 or any(s not in ids for s in line["stops"]):
                    raise ValueError("Each line needs at least two valid stops")
                if len(set(line["stops"])) != len(line["stops"]):
                    raise ValueError("Use each stop once per directional line; add a return line separately")
                line["name"] = str(line.get("name", line["id"]))[:100]
                line["buses"] = positive_int(line.get("buses", 2), "buses", 100)
                line["runs"] = positive_int(line.get("runs", 12), "runs", 10000)
                line["headway_seconds"] = finite(line.get("headway_seconds", 600), "headway_seconds")
                if line["headway_seconds"] < self.step_size:
                    raise ValueError("Headway must be at least one simulation tick")
                if "schedule" in line:
                    from demo.transit_dashboard.helpers.transit_observed import validate_schedule
                    validate_schedule(line)
            if not lines or len(lines) > 500:
                raise ValueError("Create between 1 and 500 lines")
            if self.fixed_routes:
                for line in lines:
                    if line.get("supply_mode") != "observed_replay":
                        fixed_route_paths(line, stops, self.road_index)
            previous_stops, previous_lines = self.stops, self.lines
            self.stops, self.lines = stops, lines
            if self.demand.get("mode") == "events":
                # Validate event references against the replacement plan atomically.
                try:
                    self.set_demand(self.demand, preserve_model=True)
                except Exception:
                    self.stops, self.lines = previous_stops, previous_lines
                    raise
            self._latest = None
            self._progress = None
            if self.visualizer and self.stop_candidates:
                self.visualizer.select_vehicle(None)
            return self.state()

    @staticmethod
    def _plan_inputs(stops, lines):
        return {"stops": [{k: v for k, v in stop.items()
                           if k not in {"zone_id", "waiting", "bus_waiting"}} for stop in stops],
                "lines": lines}

    def set_baseline(self, bundle):
        """Install a validated source baseline atomically before deployment."""
        with self.lock:
            if self.deployment_started or self._demand_started:
                raise ValueError("Restart the demo to load another baseline")
            metadata = copy.deepcopy(bundle["metadata"])
            if not isinstance(metadata, dict):
                raise ValueError("Baseline metadata must be an object")
            duration = metadata.get("duration_seconds")
            if duration is not None:
                duration = finite(duration, "Baseline duration")
                if not self.step_size <= duration <= 31 * 86400:
                    raise ValueError("Baseline duration must be between one tick and 31 days")
            previous = {key: getattr(self, key) for key in (
                "stops", "lines", "demand", "_latest", "_progress", "_reservations",
                "_reservation_next_control_tick", "_event_index", "_uniform_due",
                "_uniform_batches", "_demand_rng", "_bus_supply", "_recovered_schedule")}
            try:
                self._bus_supply = None
                self._recovered_schedule = False
                self.demand = {"mode": "events", "events": [], "max_wait_seconds": 600}
                recovered = metadata.get("bus_supply", {}).get("mode") == "recovered_schedule"
                self.set_scenario(bundle["scenario"], _observed_bundle=bundle.get("bus_supply") is not None,
                                  _recovered_bundle=recovered)
                self.set_demand(bundle["demand"], preserve_model=True)
                if bundle.get("bus_supply") is not None:
                    from demo.transit_dashboard.helpers.transit_observed import native_records
                    supply = copy.deepcopy(bundle["bus_supply"])
                    # Validate every run before creating any native object. Zone
                    # IDs below are temporary; deployment uses native returned IDs.
                    test_stops = [{**stop, "zone_id": i} for i, stop in enumerate(self.stops)]
                    for _ in native_records(supply, self.lines, test_stops, 0, self.step_size):
                        pass
                    self._bus_supply = supply
                if recovered:
                    if self._bus_supply is not None or any(line.get("supply_mode") != "recovered_schedule" for line in self.lines):
                        raise ValueError("Recovered supply must use native schedules without observed trajectories")
                    for line in self.lines:
                        if any(run.get("stop_ids", line["stops"]) != line["stops"] for run in line["schedule"]):
                            raise ValueError("Every recovered native timetable must cover its complete line")
                    self._recovered_schedule = True
            except Exception:
                for key, value in previous.items():
                    setattr(self, key, value)
                raise
            self.baseline_metadata = metadata
            self._annual_demand_model = copy.deepcopy(bundle.get("annual_model"))
            self.simulation_horizon_seconds = duration
            self._reference_plan = copy.deepcopy(self._plan_inputs(self.stops, self.lines))
            self._reference_demand = copy.deepcopy(self.demand)
            self._reference_annual_demand_model = copy.deepcopy(self._annual_demand_model)
            return self.state()

    def set_demand_model(self, parameters):
        """Resample the annual empirical model before applying the experiment."""
        with self.lock:
            if self.deployment_started or self._demand_started:
                raise ValueError("Restart the demo to change demand after applying the plan")
            if self._annual_demand_model is None:
                raise ValueError("This scenario has no annual empirical demand model")
            allowed = {"mean_requests_per_day", "base_mean_requests_per_day", "daily_cv", "seed", "multiplier"}
            if not isinstance(parameters, dict) or set(parameters) - allowed:
                raise ValueError("Use base_mean_requests_per_day, multiplier, daily_cv and seed")
            if "mean_requests_per_day" in parameters and "base_mean_requests_per_day" in parameters:
                raise ValueError("Specify only one base daily mean")
            from demo.transit_dashboard.annual_demand import generate_annual_demand
            current = self.baseline_metadata.get("demand_model", {})
            choices = {key: parameters.get(key, current.get(key)) for key in ("daily_cv", "seed")}
            choices["mean_requests_per_day"] = parameters.get("base_mean_requests_per_day",
                parameters.get("mean_requests_per_day", current.get("base_mean_requests_per_day", current.get("mean_requests_per_day"))))
            choices["multiplier"] = parameters.get("multiplier", current.get("multiplier", 1))
            generated = generate_annual_demand(
                self._annual_demand_model, service_date=self.baseline_metadata["service_date"],
                start_time=self.baseline_metadata["start_time"],
                duration_seconds=self.simulation_horizon_seconds, **choices)
            generated["demand"]["max_wait_seconds"] = self.demand.get("max_wait_seconds", 1800)
            # Validation precedes replacement; rejected parameters leave the
            # current plan, model metadata and sampled events intact.
            self.set_demand(generated["demand"], preserve_model=True)
            self.baseline_metadata["demand_model"] = copy.deepcopy(generated["demand_model"])
            return self.state()

    def set_calibration_profile(self, profile):
        """Attach already verified baseline evidence without copying its journals into UI state."""
        with self.lock:
            report = {key: copy.deepcopy(profile[key]) for key in
                ("status", "message", "source_label", "checks", "parameters", "period", "limitations",
                 "calibration_seeds", "validation_seeds") if key in profile}
            model = self._reference_annual_demand_model or self._annual_demand_model
            defaults = copy.deepcopy((model or {}).get("default_params", {}))
            reference_demand = self._reference_demand
            if profile.get("status") == "calibrated" and model is not None:
                from demo.transit_dashboard.annual_demand import generate_annual_demand
                parameters = profile.get("parameters", {})
                metadata = self.baseline_metadata
                # Reconstruct fitted settings for this period independently of
                # current CLI/UI overrides. Copying current demand would hide
                # overridden seeds, volumes or waiting limits as the baseline.
                reference_demand = generate_annual_demand(
                    model, service_date=metadata["service_date"], start_time=metadata["start_time"],
                    duration_seconds=self.simulation_horizon_seconds,
                    mean_requests_per_day=defaults["mean_requests_per_day"], daily_cv=defaults["daily_cv"],
                    seed=parameters.get("demand_seed", defaults.get("seed", 42)),
                    multiplier=parameters.get("demand_multiplier", 1))["demand"]
                reference_demand["max_wait_seconds"] = parameters.get(
                    "max_wait_seconds", (self._reference_demand or {}).get("max_wait_seconds", 1800))
            self.calibration_run = report
            self._calibrated_plan = copy.deepcopy(self._reference_plan)
            self._calibrated_model_defaults = defaults
            self._reference_demand = reference_demand

    def _calibration_state(self):
        report = copy.deepcopy(self.calibration_run)
        if report.get("status") != "calibrated":
            return report
        parameters = report.get("parameters", {})
        model = (self.baseline_metadata or {}).get("demand_model") or {}
        defaults = getattr(self, "_calibrated_model_defaults", {})
        changed = []
        if self.service_strategy["mode"] != "door_to_door":
            changed.append("service strategy")
        for label, actual, expected in (
            ("demand multiplier", model.get("multiplier"), parameters.get("demand_multiplier")),
            ("demand seed", model.get("seed"), parameters.get("demand_seed")),
            ("daily mean", model.get("base_mean_requests_per_day", model.get("mean_requests_per_day")), defaults.get("mean_requests_per_day")),
            ("daily variability", model.get("daily_cv"), defaults.get("daily_cv")),
            ("fleet size", getattr(self, "deployed_taxi_count", self.default_taxi_count), parameters.get("taxi_count")),
            ("waiting limit", self.demand.get("max_wait_seconds"), parameters.get("max_wait_seconds")),
            ("dispatch interval", self.refresh_interval_seconds, parameters.get("dispatch_interval_seconds")),
            ("reservation lookahead", self.reservation_lookahead_seconds, parameters.get("reservation_lookahead_seconds", 0)),
        ):
            if actual != expected:
                changed.append(label)
        if getattr(self, "_calibrated_plan", None) != self._plan_inputs(self.stops, self.lines):
            changed.append("stops or routes")
        metadata = self.baseline_metadata or {}
        if metadata.get("route_id", "all") != "all":
            changed.append("route selection")
        period = report.get("period", {})
        if any(metadata.get(key) != period.get(key) for key in ("duration_seconds", "service_date", "start_time")):
            changed.append("simulation period")
        report["reference_status"] = "calibrated"
        if changed:
            report["status"] = "unvalidated"
            report["changed_settings"] = changed
            report["message"] = ("Using a calibrated reference; this scenario changes " + ", ".join(changed)
                                 + ". Recorded checks describe the reference, not this new run.")
        else:
            report["message"] = "Using settings that passed recorded calibration and independent simulator-seed checks. This run collects a new realization."
        return report

    @staticmethod
    def _validate_simulation_seed(seed):
        value = validate_demand_seed(seed)
        if value > 2147483647:
            raise ValueError("Simulation seed must be between 0 and 2147483647")
        return value

    def set_simulation_seed(self, seed):
        """Apply a native RNG seed before deployment, never relabel an existing run."""
        with self.lock:
            seed = self._validate_simulation_seed(seed)
            if self.deployment_started:
                raise ValueError("Restart the demo to change the simulation seed after deployment")
            if seed == self.simulation_seed and self.simulation_ready:
                return self.state()
            if self.mode == "live":
                if self.simulation_seed_setter is None:
                    raise ValueError("The seed of an attached simulation cannot be changed here; start a fresh simulation with the requested seed")
                self.simulation_ready = False
                self.simulation_seed_setter(seed)
                self.tick = self.start_tick = int(self.client.current_tick or 0)
            self.simulation_seed = seed
            if self.patience_policy.get("family", "disabled") != "disabled":
                self.patience_policy["seed"] = seed
            self.simulation_ready = True
            self.history = []
            self._latest = None
            self._progress = None
            return self.state()

    def evaluate_stop_site(self, body):
        with self.lock:
            if self.deployment_started:
                raise ValueError("Compare stop locations before applying the plan; restart for another experiment")
            from demo.transit_dashboard.helpers.transit_sites import assess_stop_site
            result = assess_stop_site(self.roads, self.stops, self.lines,
                                      stop_id=body["stop_id"], x=body["x"], y=body["y"],
                                      road_id=body.get("road_id") or None, closed_routes=self.fixed_routes)
            result["name"] = str(body.get("name") or f"Candidate {len(self.stop_candidates) + 1}")[:80]
            if self.visualizer and hasattr(self.visualizer, "inspect_stop_site"):
                result["visualization"] = self.visualizer.inspect_stop_site(result)
            self.stop_candidates = (self.stop_candidates + [result])[-6:]
            return self.state()

    def set_demand(self, demand, *, preserve_model=False):
        with self.lock:
            if self._demand_started or self._reservations.attempted:
                raise ValueError("Demand has already started. Restart the demo to change the demand experiment.")
            candidate = copy.deepcopy(demand)
            ids = {s["id"] for s in self.stops}
            mode = candidate.get("mode")
            if mode == "uniform":
                if self.reservation_lookahead_seconds:
                    raise ValueError("Reservation lookahead requires explicit event demand, not uniform demand")
                candidate["interval_seconds"] = finite(candidate.get("interval_seconds", 60), "interval_seconds")
                if candidate["interval_seconds"] < self.step_size:
                    raise ValueError("Demand interval must be at least one tick")
                for key in ("bus_passengers_per_od", "taxi_passengers_per_od"):
                    value = candidate.get(key, 1)
                    count = finite(value, key)
                    maximum = self.microtransit_capacity if key == "taxi_passengers_per_od" else 100
                    if isinstance(value, bool) or not 0 <= count <= maximum:
                        raise ValueError(f"{key} must be between 0 and {maximum}")
                    candidate[key] = count
                candidate["seed"] = validate_demand_seed(candidate.get("seed", self.default_demand_seed))
            elif mode == "events":
                events = candidate.get("events", [])
                if not isinstance(events, list) or len(events) > 200000:
                    raise ValueError("events must be a list of at most 200,000 entries")
                valid_bus_pairs = ({(a, b) for a, b, _ in self._bus_pairs()}
                                   if any(event.get("mode") == "bus" for event in events) else set())
                for event in events:
                    event["time_seconds"] = finite(event.get("time_seconds", 0), "time_seconds")
                    if event["time_seconds"] < 0:
                        raise ValueError("Event times must be nonnegative")
                    if event.get("origin") not in ids or event.get("destination") not in ids or event["origin"] == event["destination"]:
                        raise ValueError("Events need distinct, existing origin/destination stop IDs")
                    if event.get("mode") not in {"bus", "taxi"}:
                        raise ValueError("Event mode must be bus or taxi")
                    if event["mode"] == "bus" and (event["origin"], event["destination"]) not in valid_bus_pairs:
                        raise ValueError("Bus demand must follow an existing line's stop order")
                    maximum = self.microtransit_capacity if event["mode"] == "taxi" else 100
                    event["passengers"] = positive_int(event.get("passengers", 1), "passengers", maximum)
                candidate["events"] = sorted(events, key=lambda e: e["time_seconds"])
            else:
                raise ValueError("Demand mode must be uniform or events")
            candidate["max_wait_seconds"] = finite(candidate.get("max_wait_seconds", 600), "max_wait_seconds")
            if candidate["max_wait_seconds"] <= 0:
                raise ValueError("max_wait_seconds must be positive")
            self.demand = candidate
            if not preserve_model:
                self._annual_demand_model = None
                if self.baseline_metadata:
                    self.baseline_metadata.pop("demand_model", None)
            self._uniform_due, self._event_index = 0.0, 0
            self._uniform_batches = 0
            self._reservations = ReservationLookahead(self.reservation_lookahead_seconds, candidate.get("events", []))
            self._reservation_next_control_tick = None
            if mode == "uniform":
                self._demand_rng = random.Random(candidate["seed"])
            return self.state()

    def set_reservation_lookahead(self, seconds):
        """Change the known-appointment horizon before any deployment/movement."""
        with self.lock:
            seconds = validate_lookahead(seconds)
            if self.deployment_started or self._demand_started:
                raise ValueError("Restart the demo to change reservation lookahead after deployment")
            if seconds and self.demand["mode"] != "events":
                raise ValueError("Reservation lookahead requires explicit event demand, not uniform demand")
            self.reservation_lookahead_seconds = seconds
            self._reservations = ReservationLookahead(seconds, self.demand.get("events", []))
            self._reservation_next_control_tick = None
            return self.state()

    def _bus_pairs(self):
        seen = set()
        for line in self.lines:
            for i, origin in enumerate(line["stops"]):
                for destination in line["stops"][i + 1:]:
                    if (origin, destination) not in seen:
                        seen.add((origin, destination))
                        yield origin, destination, line["id"]

    def _validate_new_routes(self):
        """Check for route-name collisions before any creation command is sent."""
        if not self.client:
            return
        response = self.client.query_bus_route()
        names = response.get("routeNames") if isinstance(response, dict) else None
        if (not isinstance(names, list) or any(not isinstance(name, str) for name in names)
                or response.get("status") in {"error", "failed", "partial"}):
            raise RuntimeError(f"METS-R did not return a valid bus route index: {response}")
        planned_names = [line["id"] for line in self.lines]
        planned_names += [self._holding_route_name(line) for line in self.lines
                          if not self._bus_supply and (self.fixed_routes or "schedule" in line)]
        if len(set(planned_names)) != len(planned_names):
            raise ValueError("Line IDs conflict with reserved bus holding-route names")
        conflicts = [name for name in planned_names if name in names]
        if conflicts:
            raise ValueError(
                f"METS-R already contains bus route(s): {', '.join(conflicts)}. "
                "The connected simulator is not fresh. Restart the dashboard with "
                "a fresh simulator before applying this plan; no new zones were created."
            )

    def _validate_route_connectivity(self):
        """Reject disconnected stop sequences while the plan is still editable."""
        # The schematic fallback has no SUMO topology to validate.
        if any("next" not in road for road in self.roads):
            return
        if self._road_components is None:
            self._road_components = road_components(self.road_index)
        by_id = {stop["id"]: stop for stop in self.stops}
        checked_pairs = set()
        for line in self.lines:
            if line.get("supply_mode") == "observed_replay":
                continue
            for origin_id, destination_id in zip(line["stops"], line["stops"][1:]):
                origin, destination = by_id[origin_id], by_id[destination_id]
                source, target = origin["road_id"], destination["road_id"]
                if (source, target) in checked_pairs:
                    continue
                if self._road_components[source] == self._road_components[target]:
                    checked_pairs.add((source, target))
                    continue
                visited, pending = {source}, [source]
                while pending and target not in visited:
                    for road_id in self.road_index[pending.pop()]["next"]:
                        if road_id not in visited:
                            visited.add(road_id)
                            pending.append(road_id)
                if target not in visited:
                    raise ValueError(
                        f"Line {line['name']!r} ({line['id']}) has no directed road path "
                        f"from {origin['name']} ({origin_id}, road {source}) "
                        f"to {destination['name']} ({destination_id}, road {target}). "
                        "Move a stop to a reachable road or change the stop order, "
                        "then apply again. No simulator changes were made."
                    )
                checked_pairs.add((source, target))

    @staticmethod
    def _holding_route_name(line):
        return f"__transit_start__{line['id']}"

    def _taxi_allocation(self, count):
        """Deterministic midpoint quantiles of annual request-origin weights.

        The origin-ID ordering is stable even when the displayed stop list is
        reordered. We weight requests, not passengers or this seed's sampled
        day, so comparisons across fleet sizes and seeds use one source policy.
        """
        count = 0 if count == 0 else positive_int(count, "taxi_count", 1000)
        if not self._annual_demand_model:
            self.taxi_allocation_policy = "stop_round_robin"
            return [count // len(self.stops) + int(i < count % len(self.stops)) for i in range(len(self.stops))]
        from bisect import bisect_right
        weights = {}
        for atom in self._annual_demand_model["atoms"]:
            weights[atom["origin"]] = weights.get(atom["origin"], 0) + atom["weight"]
        stop_indices = {stop["id"]: i for i, stop in enumerate(self.stops)}
        if not weights or set(weights).difference(stop_indices):
            raise ValueError("Annual demand origin zones are missing from the plan")
        cumulative, total = [], 0
        origin_ids = sorted(weights)
        for origin_id in origin_ids:
            weight = weights[origin_id]
            if isinstance(weight, bool) or not isinstance(weight, int) or weight <= 0:
                raise ValueError("Annual origin weights must be positive request counts")
            total += weight
            cumulative.append(total)
        allocation = [0] * len(self.stops)
        for i in range(count):
            # Integer arithmetic preserves exact boundary ties for large source
            # counts: a quantile on a boundary belongs to the following origin.
            quantile = ((2 * i + 1) * total) // (2 * count)
            origin_id = origin_ids[bisect_right(cumulative, quantile)]
            allocation[stop_indices[origin_id]] += 1
        self.taxi_allocation_policy = "annual_origin_weighted"
        return allocation

    def deploy(self, taxi_count=None):
        with self.lock:
            from demo.transit_dashboard.helpers.transit_patience import validate_patience
            self.patience_policy = validate_patience(self.patience_policy)
            if self.reservation_lookahead_seconds and self.patience_policy["family"] != "disabled":
                raise ValueError("Cumulative passenger patience requires reactive dispatch without reservation lookahead")
            if self.reservation_lookahead_seconds and self.demand["mode"] != "events":
                raise ValueError("Reservation lookahead requires explicit event demand, not uniform demand")
            if not self.simulation_ready:
                raise ValueError("The native simulator is unavailable after a seed restart; set the seed again to retry")
            if self.deployment_started:
                raise ValueError("Plan was already applied or partially applied. Restart with a fresh simulator; commands will not be duplicated.")
            if taxi_count is None:
                taxi_count = self.default_taxi_count
            taxi_count = 0 if taxi_count == 0 else positive_int(taxi_count, "taxi_count", 1000)
            capabilities = None
            if self.client and (taxi_count or self.reactive_feeders):
                capabilities = self.client.query_capabilities()
                if not isinstance(capabilities, dict) or capabilities.get("taxiPassengerCapacity") is not True:
                    raise ValueError("Six-seat microtransit requires this demo's native capacity extension. "
                                     "Launch a fresh demo instance instead of attaching to an older simulator. "
                                     "No simulator changes were made.")
                if capabilities.get("taxiLifecycleMetricsVersion") != 1:
                    raise ValueError("Native microtransit metric collection requires the current demo runtime extension. "
                                     "Launch a fresh demo instance. No simulator changes were made.")
                if capabilities.get("taxiExternalIdleLaneVersion") != 1:
                    raise ValueError("Microtransit requires the native idle-lane correction so parked taxis cannot block following vehicles. "
                                     "Launch a fresh demo instance. No simulator changes were made.")
                if capabilities.get("taxiIdleParkingVersion") != 1:
                    raise ValueError("Microtransit requires the explicit native idle-parking safeguard. Launch a fresh demo instance. No simulator changes were made.")
                if capabilities.get("transitTaxiPickupEndpointVersion") != 1:
                    raise ValueError("Microtransit requires pickup roads that vehicles can approach and depart. Launch a fresh demo instance with the current native runtime. No simulator changes were made.")
                if self.reactive_feeders and (capabilities.get("transitReactiveFleetVersion") != 1
                                              or capabilities.get("transitZoneEndpointVersion") != 1
                                              or capabilities.get("transitTaxiSpawnEligibilityVersion") != 1
                                              or capabilities.get("transitRouteErrorVersion") != 1):
                    raise ValueError("Reactive feeder creation requires the current native runtime. Launch a fresh demo instance. No simulator changes were made.")
            if self.client and any(self.fixed_routes or "schedule" in line for line in self.lines):
                if capabilities is None:
                    capabilities = self.client.query_capabilities()
                if self._bus_supply and (not isinstance(capabilities, dict) or capabilities.get("transitObservedBusVersion") != 1):
                    raise ValueError("Observed bus supply requires the current native GPS replay extension. Launch a fresh demo instance. No simulator changes were made.")
                if not self._bus_supply and (not isinstance(capabilities, dict) or capabilities.get("transitBusFutureScheduleVersion") != 1):
                    raise ValueError("Scheduled buses require the native future-run correction so buses waiting overnight resume service. "
                                     "Launch a fresh demo instance. No simulator changes were made.")
            if self.service_strategy["mode"] == "intermodal":
                if self.demand["mode"] != "events":
                    raise ValueError("Connecting service requires explicit event demand")
                if any(event["mode"] != "taxi" for event in self.demand["events"]):
                    raise ValueError("Connecting service requires original door-to-door microtransit requests")
                if self.client and capabilities is None:
                    capabilities = self.client.query_capabilities()
                if self.client and (not isinstance(capabilities, dict) or capabilities.get("transitIntermodalVersion") != 1):
                    raise ValueError("Connecting service requires the native bus journey extension. Launch a fresh demo instance. No simulator changes were made.")
            self._terminal_request_states_supported = bool(
                isinstance(capabilities, dict) and capabilities.get("transitIntermodalVersion") == 1)
            self._zone_field_mask_supported = bool(
                isinstance(capabilities, dict) and capabilities.get("transitZoneFieldMaskVersion") == 1)
            self._validate_new_routes()
            self._validate_route_connectivity()
            taxi_allocation = self._taxi_allocation(taxi_count)
            if self.visualizer and self.stop_candidates:
                self.visualizer.select_vehicle(None)
            paths_by_line = ({line["id"]: fixed_route_paths(line, self.stops, self.road_index)
                              for line in self.lines} if self.fixed_routes and not self._bus_supply else {})
            if self.track_journeys and self.demand["mode"] == "events" and all(event["mode"] == "taxi" for event in self.demand["events"]):
                from demo.transit_dashboard.helpers.transit_journeys import JourneyTracker
                planner = None
                if self.service_strategy["mode"] == "intermodal":
                    from demo.transit_dashboard.helpers.transit_intermodal import IntermodalPlanner
                    planner = IntermodalPlanner(self.stops, self.lines, self.road_index,
                        **{key: value for key, value in self.service_strategy.items()
                           if key not in {"mode", "feeder_fleet_policy", "feeder_reuse_radius_miles"}},
                        horizon_seconds=self.simulation_horizon_seconds)
                self._journeys = JourneyTracker(self.service_strategy, step_size=self.step_size,
                    start_tick=self.start_tick, planner=planner, live=self.client is not None,
                    patience=self.patience_policy)
            self.deployment_started = True
            self.deployed_taxi_count = taxi_count
            # Keep partial application visible; these APIs are not transactional.
            if self.client:
                # The first addZone call replaces the blank network's meta-zone
                # and refreshes road/zone assignment. Create all stops in that
                # same call so every road is assigned against the complete set.
                result = checked(self.client.add_zone(
                    [s["x"] for s in self.stops], [s["y"] for s in self.stops],
                    capacity=[10000] * len(self.stops), zone_type=[0] * len(self.stops),
                    transform_coord=True))
                added = records(result)
                if len(added) != len(self.stops) or any("zoneId" not in r for r in added):
                    raise RuntimeError("METS-R did not return one zone ID per requested stop")
                for stop, zone in zip(self.stops, added):
                    stop["zone_id"] = zone["zoneId"]
                by_id = {s["id"]: s for s in self.stops}
                for line in self.lines:
                    route_stops = [by_id[s] for s in line["stops"]]
                    if self._bus_supply:
                        checked(self.client.add_bus_route(line["id"], [s["zone_id"] for s in route_stops],
                                                          [s["road_id"] for s in route_stops]))
                        continue
                    if self.fixed_routes:
                        # METS-R accepts N-1 explicit paths for N scheduled stops.
                        # Repeat the first stop only in the native timetable so
                        # the displayed return leg also has an explicit path.
                        route_stops = route_stops + route_stops[:1]
                        checked(self.client.add_bus_route(line["id"], [s["zone_id"] for s in route_stops],
                                                          [s["road_id"] for s in route_stops],
                                                          paths=paths_by_line[line["id"]]))
                    else:
                        checked(self.client.add_bus_route(line["id"], [s["zone_id"] for s in route_stops],
                                                          [s["road_id"] for s in route_stops]))
                        if "schedule" not in line:
                            checked(self.client.add_bus(line["id"], line["buses"]))
                    departures = [self.tick + 1 + round(i * line["headway_seconds"] / self.step_size)
                                  for i in range(line["runs"])]
                    # departureTicks is a per-stop timetable for ONE run,
                    # not a list of independent departures. Repeating the
                    # earliest departure at each stop imposes no artificial
                    # dwell; SIM's actual travel/boarding time governs arrival.
                    timetables = [[departure] * len(route_stops) for departure in departures]
                    if "schedule" in line:
                        timetables = [[self.tick + max(1, math.ceil(t / self.step_size - 1e-8))
                                       for t in run["departure_seconds"]] for run in line["schedule"]]
                        if self.fixed_routes:
                            timetables = [times + [times[-1]] for times in timetables]
                    # Bound websocket command size for a week of per-stop times.
                    for offset in range(0, len(timetables), 50):
                        batch = timetables[offset:offset + 50]
                        checked(self.client.add_bus_run([line["id"]] * len(batch), batch))
                    if self.fixed_routes or "schedule" in line:
                        # Native addBus initially drives its constructor route
                        # without the scheduled paths. A one-stop holding route
                        # makes it pick up a queued, pinned run at the origin
                        # before beginning its first service circuit.
                        holding_name = self._holding_route_name(line)
                        first = route_stops[0]
                        checked(self.client.add_bus_route(holding_name, [first["zone_id"]], [first["road_id"]]))
                        checked(self.client.add_bus(holding_name, line["buses"]))
                if self._bus_supply:
                    from demo.transit_dashboard.helpers.transit_observed import native_records
                    for record in native_records(self._bus_supply, self.lines, self.stops, self.tick, self.step_size):
                        result = checked(self.client.add_observed_bus_runs([record]))
                        added = records(result)
                        if len(added) != 1 or "busId" not in added[0] or set(added[0].get("addedRunIds", [])) != {r["sourceRunId"] for r in record["runs"]}:
                            raise RuntimeError("Native observed bus upload did not confirm every requested run")
                        self.observed_bus_registry[record["sourceVehicleId"]] = added[0]["busId"]
                for i, stop in enumerate(self.stops):
                    count = taxi_allocation[i]
                    if count:
                        created = checked(self.client.add_taxi(stop["zone_id"], count,
                                                               passenger_capacity=self.microtransit_capacity))
                        if any(row.get("passengerCapacity") != self.microtransit_capacity for row in records(created)) or not records(created):
                            raise RuntimeError("The simulator did not confirm six-seat microtransit capacity. "
                                               "Launch with this demo's native runtime extension; an older attached simulator uses four-seat taxis.")
                        ids = [identifier for row in records(created) for identifier in row.get("vehicleIds", [])]
                        if len(ids) != count:
                            raise RuntimeError("METS-R did not return the IDs of every created microtransit taxi")
                        self.microtransit_metrics.register_taxis(ids, created_tick=self.tick)
                if self.microtransit_metrics.taxi_ids:
                    self._microtransit_report = self.microtransit_metrics.observe(
                        records(checked(self.client.query_taxi(self.microtransit_metrics.taxi_ids))), baseline=True)
                    if not self._microtransit_report["available"]:
                        raise RuntimeError("Cannot baseline native microtransit counters: " + self._microtransit_report["reason"])
                zones = records(query_zone_counters(self.client, [s["zone_id"] for s in self.stops],
                                                    self._zone_field_mask_supported))
                self._baseline = {z["zoneId"]: z for z in zones if "zoneId" in z}
            else:
                for i, stop in enumerate(self.stops):
                    stop["zone_id"] = i + 1
            self.deployed = True
            return self.snapshot()

    def _inject(self, event):
        if self._journeys is not None and event["mode"] == "taxi":
            self._journeys.begin(event, self.tick, self._inject_journey_leg)
            self.generated_passengers += event["passengers"]
            self.generated_requests += 1
            return
        stops = {s["id"]: s for s in self.stops}
        origin, destination = stops[event["origin"]], stops[event["destination"]]
        passengers = event["passengers"]
        if self.client:
            wait = max(1, round(self.demand["max_wait_seconds"] / self.step_size))
            if event["mode"] == "bus":
                response = checked(self.client.add_bus_requests(origin["zone_id"], destination["zone_id"],
                                                                passengers, max_waiting_time=wait))
            else:
                response = checked(self.client.add_taxi_requests(origin["zone_id"], destination["zone_id"],
                                                                 passengers, max_waiting_time=wait))
            for record in records(response):
                if "requestId" in record:
                    self._request_modes[record["requestId"]] = event["mode"]
        else:
            origin["waiting"] += passengers
            if event["mode"] == "bus":
                origin["bus_waiting"] = origin.get("bus_waiting", 0) + passengers
        self.generated_passengers += passengers
        self.generated_requests += 1
        self.generated_by_mode[event["mode"]] += passengers
        self.generated_requests_by_mode[event["mode"]] += 1

    def _inject_journey_leg(self, leg, passengers):
        """Create one native leg without counting a transfer as new demand."""
        stops = {stop["id"]: stop for stop in self.stops}
        origin, destination = stops[leg["origin"]], stops[leg["destination"]]
        request_id = None
        if self.client:
            limit = self.service_strategy["max_bus_wait_seconds"] if leg["mode"] == "bus" else self.demand["max_wait_seconds"]
            if leg.get("patience_model_active"):
                limit = None  # One original-journey clock replaces per-leg queue caps.
            # The native API requires a finite Java int, not null/Infinity.
            # Its largest positive value keeps uncapped bus requests alive
            # throughout the supported study horizon, including coarse queue
            # age updates. This does not alter taxi queue patience.
            wait = 2_147_483_647 if limit is None else max(1, math.ceil(limit / self.step_size))
            if limit is None and self.simulation_horizon_seconds is not None:
                if math.ceil(self.simulation_horizon_seconds / self.step_size) >= wait - 1:
                    raise ValueError("Study horizon exceeds the native unlimited-wait range")
            if leg["mode"] == "bus":
                binding = {"observed_run_id": leg["observed_run_id"]} if leg.get("observed_run_id") else {}
                response = checked(self.client.add_bus_requests(origin["zone_id"], destination["zone_id"],
                    passengers, max_waiting_time=wait, route_name=leg["line_id"], **binding))
            else:
                response = checked(self.client.add_taxi_requests(origin["zone_id"], destination["zone_id"],
                    passengers, max_waiting_time=wait))
            created = records(response)
            if len(created) != 1 or "requestId" not in created[0]:
                raise RuntimeError("Native journey leg creation did not return exactly one request ID")
            request_id = created[0]["requestId"]
            self._request_modes[request_id] = leg["mode"]
            if self.reactive_feeders and leg["kind"] in {"access", "egress", "recovery"}:
                self._reactive_legs_waiting[request_id] = (leg, origin)
        else:
            origin["waiting"] += passengers
            if leg["mode"] == "bus":
                origin["bus_waiting"] = origin.get("bus_waiting", 0) + passengers
        self.generated_by_mode[leg["mode"]] += passengers
        self.generated_requests_by_mode[leg["mode"]] += 1
        return request_id

    def _create_reactive_feeder(self, leg, pickup, request_id):
        """Reuse an idle feeder within the pickup radius, otherwise spawn at a stop."""
        from demo.transit_dashboard.helpers.transit_metrics import METERS_PER_MILE
        radius_miles = self.service_strategy["feeder_reuse_radius_miles"]
        radius_meters = None if radius_miles is None else radius_miles * METERS_PER_MILE
        available = [row for row in records(checked(self.client.query_available_taxis()))
                     if row.get("taxiId") in self._reactive_taxi_ids
                     and row.get("hasEnoughBattery") is not False
                     and row.get("passengerCount", 0) == 0]
        position = None
        reuse_search = {"radius_miles": radius_miles, "radius_meters": radius_meters,
                        "distance_definition": "Projected straight-line meters from the current native vehicle position to the passenger pickup zone center",
                        "inclusive_boundary_tolerance_m": 1e-6,
                        "available_feeder_count": len(available), "within_radius_feeder_count": 0,
                        "nearest_available_distance_m": None, "candidates": []}
        if available:
            ids = {row["taxiId"] for row in available}
            positions = records(checked(self.client.query_vehicle(sorted(ids), transform_coords=True)))
            if (len(positions) != len(ids) or {row.get("vehicleId") for row in positions} != ids
                    or any(isinstance(row.get(axis), bool) or not isinstance(row.get(axis), (int, float))
                           or not math.isfinite(row[axis])
                           for row in positions for axis in ("x", "y"))):
                raise RuntimeError("Cannot locate available feeder vehicles for reuse")
            candidates = sorted((math.hypot(row["x"] - pickup["x"], row["y"] - pickup["y"]),
                                 row["vehicleId"], row) for row in positions)
            if any(not math.isfinite(distance) for distance, _, _ in candidates):
                raise RuntimeError("Available feeder distance is not finite")
            reuse_search["candidates"] = [{"taxi_id": taxi_id, "distance_m": distance,
                "within_radius": radius_meters is None or distance <= radius_meters + 1e-6,
                "native_position": _,
                "native_availability": next(row for row in available if row["taxiId"] == taxi_id)}
                for distance, taxi_id, _ in candidates]
            reuse_search["nearest_available_distance_m"] = candidates[0][0]
            reuse_search["within_radius_feeder_count"] = sum(
                candidate["within_radius"] for candidate in reuse_search["candidates"])
            if reuse_search["candidates"][0]["within_radius"]:
                position = candidates[0][2]
        if position is not None:
            taxi_id = position["vehicleId"]
            audit = {"request_id": request_id, "kind": leg["kind"], "assigned_tick": self.tick,
                     "created_new": False, "taxi_id": taxi_id, "status": "assigning",
                     "selection_reason": "nearest_available_feeder_projected_distance",
                     "reuse_search": reuse_search,
                     "assignment_position": position}
            self._reactive_fleet_audit.append(audit)
            leg["reactive_vehicle"] = audit
            self._reactive_request_taxis[request_id] = taxi_id
            try:
                checked(self.client.dispatch_taxi(taxi_id, request_id, origin_zone_id=pickup["zone_id"]))
                audit["status"] = "dispatched"
            except Exception as error:
                audit.update(status="failed", error=str(error))
                raise
            return
        from demo.transit_dashboard.helpers.transit_reactive_fleet import ReactiveFeederStopSelector, NativeFeederRouteQueryError
        if self._reactive_selector is None:
            fixed_ids = {identifier for line in self.lines for identifier in line["stops"]}
            stops = [{**stop, **({"kind": "fixed_transit"} if stop["id"] in fixed_ids else {})}
                     for stop in self.stops]
            self._reactive_selector = ReactiveFeederStopSelector(self.client, stops)
        request = records(checked(self.client.query_request([request_id])))
        if len(request) != 1 or request[0].get("requestId") != request_id:
            raise RuntimeError("Cannot verify the new feeder request's native pickup endpoint")
        selected = self._reactive_selector.select(pickup, tick=self.tick,
            pickup_road_id=request[0].get("originRoadId"))
        if not selected.get("selection_certified"):
            raise NativeFeederRouteQueryError(
                "Cannot certify the closest reachable bus-stop spawn: a native route query failed",
                {"request_id": request_id, "pickup": pickup, "native_tick": self.tick,
                 "selection": selected})
        audit = {"request_id": request_id, "kind": leg["kind"], "created_tick": self.tick,
                 "assigned_tick": self.tick, "created_new": True,
                 "reuse_search": reuse_search,
                 "creation_reason": ("no_available_feeder" if not available else "all_available_feeders_outside_reuse_radius"),
                 "selection": selected, "taxi_id": None, "status": "creating"}
        self._reactive_fleet_audit.append(audit)
        leg["reactive_vehicle"] = audit
        response = records(checked(self.client.add_taxi(selected["zone_id"], 1,
            passenger_capacity=self.microtransit_capacity, retire_after_service=False)))
        audit["native_creation_reply"] = copy.deepcopy(response)
        ids = [identifier for row in response for identifier in row.get("vehicleIds", [])]
        if len(ids) != 1 or any(row.get("passengerCapacity") != 6
                              or row.get("retireAfterService") is not False
                              or row.get("departureRoadId") != selected["stop_road_id"] for row in response):
            raise RuntimeError("Native feeder creation did not confirm one reusable six-seat taxi on the selected stop road")
        taxi_id = ids[0]
        audit.update(taxi_id=taxi_id, status="created")
        self._reactive_taxi_ids.add(taxi_id)
        self._reactive_request_taxis[request_id] = taxi_id
        try:
            birth = records(checked(self.client.query_taxi([taxi_id])))
            if len(birth) != 1 or birth[0].get("taxiId") != taxi_id:
                raise RuntimeError("Native feeder birth query omitted or substituted the created taxi ID")
            self.microtransit_metrics.capture_births(birth, created_tick=self.tick, cohort="reactive")
            positions = records(checked(self.client.query_vehicle([taxi_id], transform_coords=True)))
            if (len(positions) != 1 or positions[0].get("vehicleId") != taxi_id
                    or any(isinstance(positions[0].get(axis), bool)
                           or not isinstance(positions[0].get(axis), (int, float))
                           or not math.isfinite(positions[0][axis]) for axis in ("x", "y"))):
                raise RuntimeError("Native feeder creation omitted its actual spawn position")
            audit["spawn_position"] = positions[0]
            checked(self.client.dispatch_taxi(taxi_id, request_id, origin_zone_id=pickup["zone_id"]))
            audit["status"] = "dispatched"
        except Exception as error:
            audit.update(status="failed", error=str(error))
            # Fail closed: retain the native vehicle and audit. Never retry an
            # uncertain mutation or manufacture arrival/retirement to clean up.
            raise

    def _inject_due(self):
        if self._journeys:
            self._journeys.release_due(self.tick, self._inject_journey_leg)
        if self.demand["mode"] == "events":
            events = self.demand["events"]
            while self._event_index < len(events) and events[self._event_index]["time_seconds"] <= self.elapsed + 1e-8:
                event = events[self._event_index]
                # Advance cursor before mutation so an uncertain failure cannot duplicate demand.
                self._event_index += 1
                self._inject(event)
        elif self._uniform_due <= self.elapsed + 1e-8:
            self._uniform_due += self.demand["interval_seconds"]
            self._uniform_batches += 1
            pairs = list(self._bus_pairs())
            for mode in ("bus", "taxi"):
                expected = self.demand[f"{mode}_passengers_per_od"]
                whole = math.floor(expected)
                fraction = expected - whole
                mode_pairs = pairs if mode == "bus" else [(a["id"], b["id"], None) for a in self.stops for b in self.stops if a != b]
                if expected:
                    for origin, destination, _ in mode_pairs:
                        # Stochastic rounding with one uniform draw per pair:
                        # 0.25 -> 0/1 passengers; 1.25 -> 1/2. Integer demand
                        # preserves the existing one-request/party behavior.
                        count = whole + int(fraction > 0 and self._demand_rng.random() < fraction)
                        if count:
                            self._inject({"origin": origin, "destination": destination,
                                          "mode": mode, "passengers": count})

    @timed_phase("dispatch")
    def dispatch(self, return_state=True):
        """Serve present requests first, then physically preposition future holds."""
        with self.lock:
            self._reservations.assert_ready()
            if self._journeys:
                self._journeys.assert_ready()
            if not self.client:
                return self.state() if return_state else None
            self.tick = int(self.client.current_tick)
            native_pending = records(self.client.query_pending_requests())
            pending_by_id = {row["requestId"]: row for row in native_pending}
            for request_id, (leg, pickup) in list(self._reactive_legs_waiting.items()):
                if (request_id not in pending_by_id
                        or pending_by_id[request_id].get("passengerCount", 1) > self.microtransit_capacity):
                    continue
                # Pop before mutation. A lost native response must not create
                # another taxi or duplicate the request on the next dispatch.
                del self._reactive_legs_waiting[request_id]
                try:
                    self._create_reactive_feeder(leg, pickup, request_id)
                except Exception as error:
                    if self._journeys:
                        self._journeys.failure = str(error)
                    raise
            owned_taxi_ids = set(self.microtransit_metrics.taxi_ids)
            available = [taxi for taxi in records(self.client.query_available_taxis())
                         if taxi.get("taxiId") in owned_taxi_ids
                         and taxi.get("taxiId") not in self._reactive_taxi_ids]
            self._reservations.release(self.elapsed, {taxi["taxiId"] for taxi in available})
            available = [taxi for taxi in available if taxi["taxiId"] not in self._reservations.holds]
            pending = [r for r in native_pending
                       if self._request_modes.get(r.get("requestId")) == "taxi"
                       and r.get("requestId") not in self._reactive_request_taxis
                       and r.get("requestId") not in self._reactive_legs_waiting]
            upcoming = self._reservations.upcoming(self.elapsed, self.simulation_horizon_seconds)
            if not available:
                for index, _ in upcoming:
                    self._reservations.no_idle(index)
                return self.state() if return_state else None
            if not pending and not upcoming:
                return self.state() if return_state else None

            def warning(message):
                if message not in self._warnings:
                    self._warnings.append(message)

            def waiting_priority(request):
                waiting = request.get("currentWaitingTime")
                if isinstance(waiting, bool) or not isinstance(waiting, (int, float)) or not math.isfinite(waiting) or waiting < 0:
                    warning("Some native request waiting times were unavailable; those requests are ordered after known waits by request ID.")
                    waiting = -1
                return -waiting, request["requestId"]

            def projected_position(row):
                point = (row.get("x"), row.get("y"))
                return point if all(isinstance(value, (int, float)) and not isinstance(value, bool)
                                    and math.isfinite(value) for value in point) else None

            pending.sort(key=waiting_priority)
            available_ids = {taxi["taxiId"] for taxi in available}
            positions = {}
            # A position cache is valid only at this exact paused native tick.
            # vehicleId proves the row includes the transformed query_vehicle
            # payload; raw ride-hailing x/y use a different coordinate system.
            if self.history and self.history[-1]["tick"] == self.client.current_tick:
                cached = (self._latest or {}).get("taxis", {})
                for row in cached.get("taxis", []) if isinstance(cached, dict) else []:
                    taxi_id = row.get("taxiId")
                    if taxi_id in available_ids and row.get("vehicleId") == taxi_id:
                        point = projected_position(row)
                        if point is not None:
                            positions[taxi_id] = point
            if set(positions) != available_ids:
                # Query all available owned taxis together so one assignment
                # never mixes positions taken at different simulator ticks.
                positions = {}
                for row in records(checked(self.client.query_vehicle(sorted(available_ids), transform_coords=True))):
                    taxi_id = row.get("vehicleId")
                    point = projected_position(row)
                    if taxi_id in available_ids and point is not None:
                        positions[taxi_id] = point
            stops_by_zone = {stop["zone_id"]: stop for stop in self.stops if stop["zone_id"] is not None}
            for request in pending:
                if request.get("passengerCount", 1) > self.microtransit_capacity:
                    continue
                if not available:
                    break
                origin = request.get("originZoneId", request.get("zoneId"))
                point = projected_position(stops_by_zone.get(origin, {}))
                if point is not None and all(taxi["taxiId"] in positions for taxi in available):
                    taxi = min(available, key=lambda candidate: (
                        (positions[candidate["taxiId"]][0] - point[0]) ** 2
                        + (positions[candidate["taxiId"]][1] - point[1]) ** 2,
                        candidate["taxiId"]))
                else:
                    warning("Current projected taxi or origin coordinates were unavailable; dispatch fell back to same-zone then taxi-ID priority.")
                    taxi = min(available, key=lambda candidate: (candidate.get("zoneId") != origin, candidate["taxiId"]))
                available.remove(taxi)
                checked(self.client.dispatch_taxi(taxi["taxiId"], request["requestId"], origin_zone_id=origin))
            stops_by_id = {stop["id"]: stop for stop in self.stops}
            for index, event in upcoming:
                if event["passengers"] > self.microtransit_capacity:
                    continue
                origin = stops_by_id[event["origin"]]
                point = projected_position(origin)
                eligible_idle = [taxi for taxi in available
                                 if taxi.get("hasEnoughBattery") is True
                                 and taxi.get("passengerCount") == 0
                                 and not isinstance(taxi.get("passengerCount"), bool)]
                candidates = [taxi for taxi in eligible_idle if taxi["taxiId"] in positions]
                if point is None or not candidates:
                    missing = point is None or len(candidates) < len(eligible_idle)
                    self._reservations.no_idle(index, missing_positions=missing)
                    if missing:
                        warning("Reservation prepositioning skipped taxis or origins without finite current projected coordinates.")
                    continue
                taxi = min(candidates, key=lambda candidate: (
                    (positions[candidate["taxiId"]][0] - point[0]) ** 2
                    + (positions[candidate["taxiId"]][1] - point[1]) ** 2, candidate["taxiId"]))
                taxi_id = taxi["taxiId"]
                self._reservations.begin(index, taxi_id)
                try:
                    # Native relocation performs real empty movement and keeps
                    # automatic charging active. No passenger exists yet.
                    checked(self.client.reposition_taxi(taxi_id, zoneID=origin["zone_id"]))
                except Exception as exc:
                    self._reservations.failed(exc)
                    raise RuntimeError("Reservation repositioning failed; this run must stop to avoid retrying an uncertain native mutation") from exc
                self._reservations.succeeded(index, taxi_id)
                available.remove(taxi)
            return self.state() if return_state else None

    @timed_phase("advance", advance=True)
    def step(self, seconds=None, auto_dispatch=True, compact=False):
        with self.lock:
            if not self.deployed:
                raise ValueError("Apply the plan before advancing simulation")
            self._reservations.assert_ready()
            seconds = finite(self.refresh_interval_seconds if seconds is None else seconds, "seconds")
            if not self.step_size <= seconds <= 3600:
                raise ValueError("Advance between one tick and 3600 seconds")
            if self.simulation_horizon_seconds is not None and self.elapsed >= self.simulation_horizon_seconds:
                return self.state(compact=compact)
            self._demand_started = True
            target = self.tick + max(1, round(seconds / self.step_size))
            if self.simulation_horizon_seconds is not None:
                target = min(target, self.start_tick + math.ceil(self.simulation_horizon_seconds / self.step_size - 1e-8))
            if self.reservation_lookahead_seconds:
                return self._step_reservations(target, auto_dispatch, compact)
            while self.tick < target:
                self._inject_due()
                self._expire_patience()
                if auto_dispatch:
                    self.dispatch(return_state=False)
                if self.demand["mode"] == "uniform":
                    due = self._uniform_due
                else:
                    events = self.demand["events"]
                    due = events[self._event_index]["time_seconds"] if self._event_index < len(events) else math.inf
                if self._journeys:
                    due = min(due, self._journeys.next_release_seconds())
                    due = min(due, self._journeys.next_patience_seconds())
                # Refresh/dispatch at the demo's cadence, stopping earlier for demand.
                chunk = min(target - self.tick, max(1, round(self.refresh_interval_seconds / self.step_size)))
                if math.isfinite(due):
                    chunk = min(chunk, max(1, math.ceil((due - self.elapsed) / self.step_size - 1e-8)))
                self._advance_native_ticks(chunk)
                self.tick = int(self.client.current_tick) if self.client else self.tick + chunk
                self.snapshot(return_state=False)
            return self.state(compact=compact)

    def _step_reservations(self, target, auto_dispatch, compact):
        """Use absolute control deadlines, independent of external step sizes."""
        cadence = max(1, round(self.refresh_interval_seconds / self.step_size))
        if self._reservation_next_control_tick is None:
            self._reservation_next_control_tick = self.tick
        while True:
            at_horizon = (self.simulation_horizon_seconds is not None
                          and self.elapsed >= self.simulation_horizon_seconds)
            if self.tick >= self._reservation_next_control_tick and not at_horizon:
                self._inject_due()
                if auto_dispatch:
                    self.dispatch(return_state=False)
                else:
                    available = (records(self.client.query_available_taxis()) if self.client else [])
                    self._reservations.release(self.elapsed, {taxi["taxiId"] for taxi in available})
                next_tick = self.start_tick + ((self.tick - self.start_tick) // cadence + 1) * cadence
                events = self.demand["events"]
                due = events[self._event_index]["time_seconds"] if self._event_index < len(events) else math.inf
                boundary = min(due, self._reservations.next_deadline(self.elapsed, self.simulation_horizon_seconds))
                if self._journeys:
                    boundary = min(boundary, self._journeys.next_release_seconds())
                if math.isfinite(boundary):
                    next_tick = min(next_tick, self.start_tick + math.ceil(boundary / self.step_size - 1e-8))
                self._reservation_next_control_tick = max(self.tick + 1, next_tick)
                # Commands do not advance clocks, but do change generated totals
                # and native availability. Keep the returned state current.
                if self.tick == target:
                    self.snapshot(return_state=False)
            if self.tick >= target:
                break
            chunk = min(target, self._reservation_next_control_tick) - self.tick
            self._advance_native_ticks(chunk)
            self.tick = int(self.client.current_tick) if self.client else self.tick + chunk
            self.snapshot(return_state=False)
        return self.state(compact=compact)

    def _expire_patience(self):
        if not self._journeys or self.patience_policy.get("family", "disabled") == "disabled":
            return
        def cancel(leg, journey):
            if not self.client:
                return {"confirmed": True, "mode": "preview"}
            origin = next(stop for stop in self.stops if stop["id"] == leg["origin"])
            receipt = checked(self.client.cancel_requests(leg["request_id"],
                zoneID=origin["zone_id"], rematch=False))
            rows = records(receipt)
            if len(rows) != 1 or rows[0].get("requestId") != leg["request_id"]:
                raise RuntimeError("Patience cancellation receipt does not identify the requested leg")
            self._reactive_legs_waiting.pop(leg["request_id"], None)
            self._reactive_request_taxis.pop(leg["request_id"], None)
            return {"confirmed": True, "native_response": receipt}
        return self._journeys.expire_due(self.tick, cancel)

    def _advance_native_ticks(self, chunk):
        with self.performance.measure("native_step"):
            if self.visualizer and hasattr(self.visualizer, "advance_ticks"):
                self.visualizer.advance_ticks(chunk)
            elif self.client:
                self.client.tick(chunk)

    @timed_phase("snapshot")
    def snapshot(self, return_state=True):
        with self.lock:
            buses, taxis, pending = [], [], []
            metric_rows = (records(checked(self.client.query_taxi(self.microtransit_metrics.active_taxi_ids)))
                           if self.client and self.microtransit_metrics.active_taxi_ids else [])
            retired = [row for row in metric_rows if row.get("retired") is True]
            if retired:
                self.microtransit_metrics.retire_taxis(retired)
                retired_ids = {row["taxiId"] for row in retired}
                metric_rows = [row for row in metric_rows if row["taxiId"] not in retired_ids]
            metrics = {"generated_passengers": self.generated_passengers, "generated_requests": self.generated_requests,
                       "generated_bus_passengers": self.generated_by_mode["bus"],
                       "generated_taxi_passengers": self.generated_by_mode["taxi"],
                       "generated_taxi_requests": self.generated_requests_by_mode["taxi"],
                       "pending_taxi_passengers": sum(s["waiting"] - s.get("bus_waiting", 0) for s in self.stops),
                       "completed_bus_passengers": None, "completed_taxi_passengers": None,
                       "abandoned_bus_passengers": None, "abandoned_taxi_passengers": None,
                       "completed_passengers": None, "abandoned_passengers": None, "service_percent": None,
                       "pending_passengers": sum(s["waiting"] for s in self.stops), "mean_pending_wait_seconds": None}
            if self.client:
                self.tick = int(self.client.current_tick)
                zone_ids = [s["zone_id"] for s in self.stops if s["zone_id"] is not None]
                zones = records(query_zone_counters(self.client, zone_ids,
                                getattr(self, "_zone_field_mask_supported", False))) if zone_ids else []
                pending = [r for r in records(self.client.query_pending_requests())
                           if r.get("originZoneId", r.get("zoneId")) in zone_ids]
                waiting_by_zone, bus_waiting_by_zone = {}, {}
                for request in pending:
                    origin = request.get("originZoneId", request.get("zoneId"))
                    count = request.get("passengerCount", 1)
                    waiting_by_zone[origin] = waiting_by_zone.get(origin, 0) + count
                    if self._request_modes.get(request.get("requestId")) == "bus" or request.get("busRoute", -1) >= 0:
                        bus_waiting_by_zone[origin] = bus_waiting_by_zone.get(origin, 0) + count
                for stop in self.stops:
                    stop["waiting"] = waiting_by_zone.get(stop["zone_id"], 0)
                    stop["bus_waiting"] = bus_waiting_by_zone.get(stop["zone_id"], 0)
                bus_ids = fleet_ids(self.client.query_bus(), "busIds")
                buses = records(self.client.query_bus(bus_ids)) if bus_ids else []
                taxis = self.client.query_ride_hailing_snapshot(field_mask=["state", "currentZoneId"])
                if not isinstance(taxis, dict) or taxis.get("status") in {"error", "failed"} or not isinstance(taxis.get("taxis"), list):
                    raise RuntimeError(f"METS-R did not return a valid ride-hailing snapshot: {taxis}")
                taxi_records = records({"data": taxis["taxis"]})
                retired_ids = set(self.microtransit_metrics.taxi_ids) - set(self.microtransit_metrics.active_taxi_ids)
                taxi_records = [row for row in taxi_records if row["taxiId"] not in retired_ids]
                taxis["taxis"] = taxi_records
                # One batched position query for the entire fleet. Taxi queries
                # use SIM coordinates; the map needs de-offset SUMO coordinates,
                # exactly like buses. Never substitute an invented stop position.
                vehicle_ids = bus_ids + [taxi["taxiId"] for taxi in taxi_records]
                if vehicle_ids:
                    positions = {r.get("vehicleId"): r for r in records(
                        checked(self.client.query_vehicle(vehicle_ids, transform_coords=True)))}
                    if set(positions) != set(vehicle_ids):
                        raise RuntimeError("METS-R vehicle snapshot omitted one or more fleet positions")
                    if any(not isinstance(row.get(axis), (int, float)) or not math.isfinite(row[axis])
                           for row in positions.values() for axis in ("x", "y")):
                        raise RuntimeError("METS-R vehicle snapshot contains an invalid fleet position")
                    buses = [{**bus, **positions.get(bus.get("busId"), {})} for bus in buses]
                    taxis["taxis"] = [{**taxi, **positions.get(taxi["taxiId"], {})}
                                      for taxi in taxi_records]
                if {z.get("zoneId") for z in zones} != set(zone_ids):
                    raise RuntimeError("METS-R zone snapshot omitted one or more demo zones")
                def counter_delta(fields):
                    if not zones or any(field not in z or field not in self._baseline.get(z.get("zoneId"), {}) for z in zones for field in fields):
                        warning = "Simulator did not provide cumulative passenger counters; unsupported scores are unavailable."
                        if warning not in self._warnings:
                            self._warnings.append(warning)
                        return None
                    return sum(z[field] - self._baseline[z["zoneId"]][field] for z in zones for field in fields)
                completed = counter_delta(("dropoffBusPassengers", "dropoffTaxiPassengers"))
                abandoned = counter_delta(("leftBusPassengers", "leftTaxiPassengers"))
                wait_records = [r for r in pending if "currentWaitingTime" in r]
                waiting = sum(r.get("passengerCount", 1) for r in pending)
                metrics.update(completed_passengers=completed, abandoned_passengers=abandoned,
                               completed_bus_passengers=counter_delta(("dropoffBusPassengers",)),
                               completed_taxi_passengers=counter_delta(("dropoffTaxiPassengers",)),
                               abandoned_bus_passengers=counter_delta(("leftBusPassengers",)),
                               abandoned_taxi_passengers=counter_delta(("leftTaxiPassengers",)),
                               pending_passengers=waiting,
                               pending_taxi_passengers=sum(r.get("passengerCount", 1) for r in pending
                                   if self._request_modes.get(r.get("requestId")) == "taxi"),
                               service_percent=100 * completed / self.generated_passengers if self.generated_passengers and completed is not None else None,
                               mean_pending_wait_seconds=(sum(r["currentWaitingTime"] for r in wait_records) * self.step_size / len(wait_records)) if wait_records else None)
            from demo.transit_dashboard.helpers.transit_metrics import METRIC_KEYS
            self._microtransit_report = self.microtransit_metrics.observe(metric_rows,
                generated_requests=self.generated_requests_by_mode["taxi"],
                generated_passengers=self.generated_by_mode["taxi"])
            if self.client and self.deployed and not self.microtransit_metrics.taxi_ids:
                self._microtransit_report.update({key: 0 for key in METRIC_KEYS})
                self._microtransit_report.update(available=True, reason="Empty deployed microtransit fleet",
                    average_waiting_time_seconds=None,
                    service_rate_percent=0 if self.generated_by_mode["taxi"] else None,
                    request_service_rate_percent=0 if self.generated_requests_by_mode["taxi"] else None)
            metrics.update({key: self._microtransit_report[key] for key in METRIC_KEYS})
            metrics.update(self.microtransit_metrics.fleet_summary)
            if isinstance(taxis, dict):
                retired_ids = set(self.microtransit_metrics.taxi_ids) - set(self.microtransit_metrics.active_taxi_ids)
                taxis["taxis"] = [row for row in taxis["taxis"] if row["taxiId"] not in retired_ids]
            if self._journeys:
                if self.client and not self._microtransit_report.get("available"):
                    raise RuntimeError("Native taxi lifecycle measurements are unavailable for journey tracking")
                self._journeys.observe(self._microtransit_report.get("waiting_time_samples", []), buses, self.tick)
                if self.client and getattr(self, "_terminal_request_states_supported", False):
                    unresolved = self._journeys.unresolved_ids({row["requestId"] for row in pending})
                    if unresolved:
                        # A missing queue entry may be assigned, onboard, or
                        # abandoned. Only the explicit native terminal state
                        # can identify abandonment; disappearance is not service.
                        rows = records(checked(self.client.query_request(unresolved)))
                        if {row.get("requestId") for row in rows} != set(unresolved):
                            raise RuntimeError("Native request-state query omitted an unresolved journey leg")
                        self._journeys.observe_request_states(rows)
                        for row in rows:
                            if row.get("requestState") == "abandoned":
                                self._reactive_legs_waiting.pop(row["requestId"], None)
                self._expire_patience()
                self._journey_report = self._journeys.report(self.tick)
                if self._journey_report["available"]:
                    # Headline/history passenger metrics are original journeys.
                    # Raw native taxi-leg counters remain in the microtransit
                    # export for auditing but cannot count transfers as service.
                    for key in ("served_passengers", "service_rate_percent", "average_waiting_time_seconds"):
                        metrics[key] = self._journey_report[key]
                    metrics["completed_passengers"] = self._journey_report["served_passengers"]
                    metrics["service_percent"] = self._journey_report["service_rate_percent"]
                    metrics["pending_passengers"] = self._journey_report["waiting_passengers"]
                    metrics["abandoned_passengers"] = self._journey_report["abandoned_passengers"]
                    metrics["average_journey_time_seconds"] = self._journey_report["average_journey_time_seconds"]
            # Bus lifecycle journals are consumed above and retained in the
            # journey export. Map clients need current vehicles, not a growing
            # copy of every historical boarding on every progress poll.
            buses = [{key: value for key, value in bus.items() if key != "transitMetrics"} for bus in buses]
            if self.replay_recorder is not None:
                self.replay_recorder.capture(tick=self.tick, seconds=self.elapsed,
                    buses=buses, taxis=taxis, metrics=metrics,
                    registrations=self.microtransit_metrics.vehicle_registration_records,
                    force=(self.simulation_horizon_seconds is not None
                           and self.elapsed >= self.simulation_horizon_seconds))
            self._latest = {"buses": buses, "taxis": taxis, "metrics": metrics,
                            "journeys": copy.deepcopy(self._journey_report),
                            "microtransit": {key: value for key, value in self._microtransit_report.items()
                                             if key != "waiting_time_samples"}}
            sample = {"tick": self.tick, "seconds": self.elapsed, **metrics}
            if not self.history or self.history[-1]["tick"] != self.tick:
                self.history.append(sample)
            else:
                self.history[-1] = sample
            # Publish only a fully completed snapshot. The reference is replaced
            # atomically and is never mutated, so HTTP readers need neither the
            # step lock nor another query to the running native simulator.
            self._progress_revision += 1
            # Fresh snapshot dictionaries and historical samples are immutable
            # after publication; same-tick history updates replace a sample.
            # Only stops/warnings are mutated in place, so copy those here.
            # Public progress()/state() still return independent deep copies.
            self._progress = {
                "available": True, "partial_state": True,
                "progress_revision": self._progress_revision,
                "tick": self.tick, "seconds": self.elapsed,
                "deployed": self.deployed, "demand_started": self._demand_started,
                "remaining_seconds": (max(0, self.simulation_horizon_seconds - self.elapsed)
                                      if self.simulation_horizon_seconds is not None else None),
                "at_horizon": (self.simulation_horizon_seconds is not None
                               and self.elapsed >= self.simulation_horizon_seconds),
                "stops": [dict(stop) for stop in self.stops], "history": self.history[-1000:],
                "warnings": list(self._warnings), "reservation_audit": self._reservations.audit(),
                **self._latest,
            }
            if self.visualizer:
                self.visualizer.on_snapshot(self.state())
            return self.state() if return_state else None

    def progress(self):
        """Read the last complete frame even while an advance holds the lock."""
        frame = self._progress
        return copy.deepcopy(frame) if frame is not None else {"available": False}

    def select_vehicle(self, vehicle_id):
        # Selection uses the last completed snapshot and never calls METS-R.
        # It must remain available while the simulation thread holds its lock.
        if vehicle_id is not None:
            vehicle_id = int(vehicle_id)
            valid = {b.get("busId") for b in (self._latest or {}).get("buses", [])}
            if vehicle_id not in valid:
                raise ValueError("Select a bus in the current fleet")
        if self.visualizer:
            self.visualizer.select_vehicle(vehicle_id)
        self.selected_vehicle = vehicle_id
        return {"selected_vehicle": vehicle_id}

    def _bus_supply_mode(self):
        return "observed_replay" if self._bus_supply else "recovered_schedule" if self._recovered_schedule else "gtfs_native"

    def state(self, compact=False, full_inputs=False):
        with self.lock:
            result = {"city": self.city, "mode": self.mode, "tick": self.tick, "seconds": self.elapsed,
                      "bus_supply_mode": self._bus_supply_mode(),
                      "microtransit_idle_policy": "Park while unassigned; move only for service, assigned relocation or charging",
                      "progress_revision": self._progress_revision,
                      "default_taxi_count": self.default_taxi_count,
                      "microtransit_capacity": self.microtransit_capacity,
                      "service_strategy": copy.deepcopy(self.service_strategy),
                      "patience_policy": copy.deepcopy(self.patience_policy),
                      "performance": self.performance.snapshot(),
                      "simulation_seed": self.simulation_seed,
                      "simulation_ready": self.simulation_ready,
                      "simulation_seed_editable": self.mode == "preview" or self.simulation_seed_setter is not None,
                      "calibration_run": self._calibration_state(),
                      "demand_model": copy.deepcopy((self.baseline_metadata or {}).get("demand_model")),
                      "step_size": self.step_size, "deployed": self.deployed,
                      "simulation_horizon_seconds": self.simulation_horizon_seconds,
                      "remaining_seconds": (max(0, self.simulation_horizon_seconds - self.elapsed)
                                            if self.simulation_horizon_seconds is not None else None),
                      "at_horizon": (self.simulation_horizon_seconds is not None
                                     and self.elapsed >= self.simulation_horizon_seconds),
                      "refresh_interval_seconds": self.refresh_interval_seconds,
                      "reservation_lookahead_seconds": self.reservation_lookahead_seconds,
                      "reservation_audit": self._reservations.audit(),
                      "default_step_seconds": (3600 if self.mode == "preview" else 300)
                      if (self.simulation_horizon_seconds or 0) >= 86400 else self.refresh_interval_seconds,
                      "fixed_routes": self.fixed_routes,
                      "deployment_started": self.deployment_started, "demand_started": self._demand_started,
                      "demand_batches": self._uniform_batches,
                      "network_label": self.network_label, "stops": copy.deepcopy(self.stops),
                      "baseline_modified": bool(self._reference_plan is not None and (
                          (not self._bus_supply and self._reference_plan != self._plan_inputs(self.stops, self.lines))
                          or self._reference_demand != self.demand)),
                      "stop_selection": {"candidates": copy.deepcopy(self.stop_candidates)},
                      "selected_vehicle": self.selected_vehicle, "warnings": list(self._warnings),
                      "history": copy.deepcopy(self.history[-1000:]), **copy.deepcopy(self._latest or {})}
            if not compact:
                # A weekly timetable is large. Compact advance replies retain
                # the browser's original plan instead of copying and discarding
                # these immutable inputs on every response.
                lines = self.lines
                if (self._bus_supply or self._recovered_schedule) and not full_inputs:
                    # Replay topology is read-only. The browser needs geometry
                    # and run counts, not hundreds of thousands of stop clocks
                    # and distance samples on each full refresh.
                    lines = [{**{key: value for key, value in line.items() if key != "schedule"},
                              "timetable_available": True, "scheduled_runs": len(line["schedule"])}
                             for line in self.lines]
                result.update(lines=copy.deepcopy(lines), demand=copy.deepcopy(self.demand),
                              baseline=copy.deepcopy(self.baseline_metadata))
            if self.visualizer and hasattr(self.visualizer, "state"):
                result["visualization"] = self.visualizer.state()
            if self.baseline_metadata:
                from demo.transit_dashboard.helpers.transit_calibration import calibration_report
                calibration_metadata = {**self.baseline_metadata, "step_size": self.step_size,
                                        "baseline_modified": result["baseline_modified"]}
                result["calibration"] = calibration_report(calibration_metadata, self.demand,
                    self.elapsed, (self._latest or {}).get("metrics", {}), self.history[-1000:])
            if compact:
                result["partial_state"] = True
            return result

    def export(self):
        with self.lock:
            state = self.state(full_inputs=True)
            if self.baseline_metadata:
                state["calibration"] = self.calibration_export()
            return {"schema_version": 1, "state": state, "history": copy.deepcopy(self.history),
                    "bus_supply_reference": ({"mode": self._bus_supply_mode(),
                        "source_file": (self.baseline_metadata or {}).get("bus_supply", {}).get("source_file"),
                        "gap_policy": (self.baseline_metadata or {}).get("bus_supply", {}).get("gap_policy"),
                        "bundle_sha256": (self.baseline_metadata or {}).get("bus_supply", {}).get("bundle_sha256"),
                        "note": "Reproduce using the prepared GPS bundle and CLI period/supply options. This export is evidence, not an editable scenario file."}
                        if self._bus_supply or self._recovered_schedule else None),
                    "results": self.results(),
                    "score_definition": "Completed passengers / generated passengers × 100. Pending wait is request-weighted, seconds. Preview scores are unavailable."}

    def results(self):
        with self.lock:
            return {"schema_version": 1, "mode": self.mode, "simulation_seed": self.simulation_seed,
                    "bus_supply_mode": self._bus_supply_mode(),
                    "bus_supply": copy.deepcopy((self.baseline_metadata or {}).get("bus_supply")),
                    "microtransit_idle_policy": "park_unassigned",
                    "elapsed_seconds": self.elapsed, "at_horizon": self.simulation_horizon_seconds is not None and self.elapsed >= self.simulation_horizon_seconds,
                    "demand_model": copy.deepcopy((self.baseline_metadata or {}).get("demand_model")),
                    "calibration_run": self._calibration_state(),
                    "fleet_placement_policy": getattr(self, "taxi_allocation_policy", None),
                    "dispatch_policy": self.dispatch_policy,
                    "reservation_lookahead_seconds": self.reservation_lookahead_seconds,
                    "reservation_audit": self._reservations.audit(),
                    "service_strategy": copy.deepcopy(self.service_strategy),
                    "reactive_fleet_audit": copy.deepcopy(self._reactive_fleet_audit),
                    "performance": self.performance.snapshot(),
                    "journeys": self._journeys.report(self.tick, details=True) if self._journeys else None,
                    "microtransit": copy.deepcopy(self._microtransit_report)}

    def demand_forecast(self, **options):
        """Forecast the loaded historical cohort without changing simulation inputs."""
        from demo.transit_dashboard.demand_forecast import build_demand_forecast
        with self.lock:
            model = self._annual_demand_model
            if model is None:
                return {"status": "unavailable", "message": "Load an annual historical demand model to forecast later dates."}
            # Copy only daily observations and provenance, not the OD sampling
            # atoms. Fitting runs outside the simulator's critical section.
            source = {"audit": copy.deepcopy(model["audit"]),
                      "active_weekdays": list(model.get("active_weekdays", range(5 if model.get("weekday_only") else 7))),
                      "weekday_only": model.get("weekday_only", False)}
        return build_demand_forecast(source, **options)

    def calibration_export(self):
        """Export full-period checks while ordinary UI updates stay bounded."""
        with self.lock:
            if not self.baseline_metadata:
                return {"status": "unavailable"}
            from demo.transit_dashboard.helpers.transit_calibration import calibration_report
            modified = bool(self._reference_plan is not None and (
                (not self._bus_supply and self._reference_plan != self._plan_inputs(self.stops, self.lines))
                or self._reference_demand != self.demand))
            metadata = {**self.baseline_metadata, "step_size": self.step_size, "baseline_modified": modified}
            return calibration_report(metadata, self.demand, self.elapsed,
                                      (self._latest or {}).get("metrics", {}), self.history)

    def camera_preview(self, after=None):
        # Camera reads remain responsive during a long advance(), which holds
        # the experiment lock. The visualizer owns its immutable sensor frames.
        if self.visualizer and hasattr(self.visualizer, "camera_preview"):
            return self.visualizer.camera_preview(after)
        return {"available": False, "frame": None,
                "message": "CARLA view requires a live transit_cosim session. Preview shows the service network only."}

    def close(self):
        if self.visualizer:
            self.visualizer.close()
