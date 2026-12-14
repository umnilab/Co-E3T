"""Passenger journeys across native taxi and bus legs.

Only native pickup/dropoff journals advance travel stages. Timetable predictions
select a connection but never fabricate boarding, completion, or vehicle motion.
"""
from __future__ import annotations

import copy
import math
from collections import Counter

from demo.transit_dashboard.helpers.transit_patience import (
    cumulative_wait_ticks, sample_patience, validate_patience, waiting_deadline_tick,
)


DEFAULT_STRATEGY = {"mode": "door_to_door", "detour_ratio_limit": 1.5,
                    "feeder_fleet_policy": "shared",
                    "feeder_reuse_radius_miles": 5.0,
                    "feeder_distance_ratio_limit": 0.5,
                    "connection_selection": "distance_only",
                    "transfer_buffer_seconds": 60.0, "max_bus_wait_seconds": None,
                    "access_speed_mps": 8.33}


def parse_feeder_reuse_radius(value):
    """Read a spatial reuse radius in miles, or explicit legacy unlimited reuse."""
    if value is None or isinstance(value, str) and value.lower() in {"none", "unlimited"}:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError) as error:
        raise ValueError("feeder_reuse_radius_miles must be between 0 and 100 or unlimited") from error
    if isinstance(value, bool) or not math.isfinite(number) or not 0 <= number <= 100:
        raise ValueError("feeder_reuse_radius_miles must be between 0 and 100 or unlimited")
    return number


def validate_strategy(value):
    settings = {**DEFAULT_STRATEGY, **value}
    if set(settings) - set(DEFAULT_STRATEGY):
        raise ValueError("Unknown service-strategy setting")
    if settings["mode"] not in {"door_to_door", "intermodal"}:
        raise ValueError("Service strategy must be door_to_door or intermodal")
    if settings["feeder_fleet_policy"] not in {"shared", "reactive_bus_stop"}:
        raise ValueError("Feeder fleet policy must be shared or reactive_bus_stop")
    settings["feeder_reuse_radius_miles"] = parse_feeder_reuse_radius(settings["feeder_reuse_radius_miles"])
    if settings["connection_selection"] not in {"distance_only", "timetable_feasible"}:
        raise ValueError("Connection selection must be distance_only or timetable_feasible")
    for key, lower, upper in (("detour_ratio_limit", 1, 10), ("feeder_distance_ratio_limit", 0, 1),
                              ("transfer_buffer_seconds", 0, 600),
                              ("max_bus_wait_seconds", 1, 86400), ("access_speed_mps", .1, 40)):
        try:
            if key == "max_bus_wait_seconds" and settings[key] is None:
                continue
            number = float(settings[key])
        except (TypeError, ValueError) as error:
            raise ValueError(f"{key} must be a finite number between {lower} and {upper}") from error
        if isinstance(settings[key], bool) or not math.isfinite(number) or not lower <= number <= upper:
            raise ValueError(f"{key} must be between {lower} and {upper}")
        settings[key] = number
    return settings


class JourneyTracker:
    def __init__(self, settings, *, step_size, start_tick, planner=None, live=True, patience=None):
        self.settings = validate_strategy(settings)
        self.patience = validate_patience(patience)
        self.step_size, self.start_tick = step_size, start_tick
        self.planner, self.live = planner, live
        self.journeys = []
        self.requests = {}
        self.failure = None
        self._preview_request_id = -1

    def assert_ready(self):
        if self.failure:
            raise RuntimeError("Journey mutation failed; restart with a fresh simulator: " + self.failure)

    def _leg(self, journey, kind, origin, destination, ready_tick, tick, inject, line_id=None, observed_run_id=None):
        self.assert_ready()
        leg = {"kind": kind, "mode": "bus" if kind == "bus" else "taxi",
               "origin": origin, "destination": destination, "ready_tick": ready_tick,
               "generation_tick": tick, "pickup_tick": None, "completion_tick": None,
               "request_id": None, "line_id": line_id, "observed_run_id": observed_run_id}
        budget = journey.get("patience", {}).get("budget_seconds")
        if budget is not None:
            leg["patience_remaining_seconds_at_injection"] = max(
                0.0, budget - cumulative_wait_ticks(journey, tick) * self.step_size)
            leg["patience_model_active"] = True
        # Append before mutation. Never retry an uncertain native command.
        journey["legs"].append(leg)
        journey["stage"] = kind
        try:
            request_id = inject(leg, journey["passengers"])
            if self.live and (not isinstance(request_id, int) or isinstance(request_id, bool)):
                raise RuntimeError("Native leg creation omitted its request ID")
            if not self.live:
                request_id = self._preview_request_id
                self._preview_request_id -= 1
            if request_id in self.requests:
                raise RuntimeError("Native request ID was reused across journey legs")
            leg["request_id"] = request_id
            self.requests[request_id] = (journey, leg)
        except Exception as error:
            self.failure = str(error)
            raise

    def begin(self, event, tick, inject):
        self.assert_ready()
        journey = {"journey_id": len(self.journeys) + 1, "origin": event["origin"],
                   "destination": event["destination"], "passengers": event["passengers"],
                   "generation_tick": tick, "requested_seconds": event.get("time_seconds", (tick - self.start_tick) * self.step_size),
                   "completion_tick": None, "stage": "created", "legs": [],
                   "plan": {"mode": "direct", "reason": "door_to_door_baseline"},
                   "fallback_after_access": False, "abandoned_tick": None}
        if self.patience["family"] != "disabled":
            key = event.get("patience_key", journey["journey_id"])
            journey["patience"] = sample_patience(self.patience, key)
        if self.settings["mode"] == "intermodal":
            journey["plan"] = self.planner.plan(event["origin"], event["destination"],
                                                (tick - self.start_tick) * self.step_size)
        self.journeys.append(journey)
        plan = journey["plan"]
        if plan["mode"] == "intermodal":
            self._leg(journey, "access", event["origin"], plan["board_stop_id"], tick, tick, inject)
        else:
            self._leg(journey, "direct", event["origin"], event["destination"], tick, tick, inject)
        return journey

    def observe(self, taxi_samples, buses, tick):
        """Read completed native records; observing never injects a transfer."""
        samples = list(taxi_samples)
        if self.settings["mode"] == "intermodal" and self.live:
            for bus in buses:
                metrics = bus.get("transitMetrics")
                if not isinstance(metrics, dict) or metrics.get("version") != 1:
                    raise RuntimeError("Native bus lifecycle journal is unavailable")
                for row in metrics.get("pickupSamples", []):
                    samples.append({"request_id": row["requestId"], "pickup_tick": row["pickupTick"],
                                    "completion_tick": row.get("completionTick"), "bus_id": bus["busId"],
                                    "route_name": row.get("routeName"), "observed_run_id": row.get("observedRunId")})
        for sample in samples:
            match = self.requests.get(sample["request_id"])
            if match is None:
                continue
            journey, leg = match
            if journey["stage"] == "abandoned" and leg["pickup_tick"] is None:
                raise RuntimeError("A confirmed abandoned journey subsequently boarded a native vehicle")
            if leg["mode"] == "bus" and sample.get("route_name") != leg["line_id"]:
                raise RuntimeError("Native passenger boarded a different bus line than selected")
            if (leg.get("observed_run_id") is not None
                    and sample.get("observed_run_id") != leg["observed_run_id"]):
                raise RuntimeError("Native passenger boarded a different observed bus run than selected")
            pickup = sample["pickup_tick"]
            completion = sample.get("completion_tick")
            if pickup < leg["generation_tick"] or pickup > tick or (completion is not None and not pickup <= completion <= tick):
                raise RuntimeError("Native journey timestamps are inconsistent")
            if leg["pickup_tick"] is not None and leg["pickup_tick"] != pickup:
                raise RuntimeError("Native journey pickup timestamp changed")
            leg["pickup_tick"] = pickup
            if "bus_id" in sample:
                leg["bus_id"] = sample["bus_id"]
            if completion is None or leg["completion_tick"] is not None:
                continue
            leg["completion_tick"] = completion
            if leg["kind"] in {"direct", "egress", "recovery"}:
                journey["completion_tick"] = completion
                journey["stage"] = "completed"
            else:
                journey["stage"] = "transfer_to_bus" if leg["kind"] == "access" else "transfer_to_egress"
                journey["release_tick"] = completion + math.ceil(self.settings["transfer_buffer_seconds"] / self.step_size)

    def unresolved_ids(self, pending_ids):
        """Only requests absent from the queue and not yet observed onboard."""
        return [identifier for identifier, (journey, leg) in self.requests.items()
                if identifier not in pending_ids and leg["pickup_tick"] is None
                and journey["stage"] not in {"completed", "abandoned"}]

    def observe_request_states(self, rows):
        for row in rows:
            if row.get("requestState") != "abandoned" or row.get("requestId") not in self.requests:
                continue
            journey, leg = self.requests[row["requestId"]]
            if leg["pickup_tick"] is not None:
                raise RuntimeError("An onboard journey request was reported abandoned")
            journey["stage"] = "abandoned"
            journey["abandoned_tick"] = row.get("abandonmentTick")
            journey["abandonment_reason"] = row.get("reason", "native_queue_wait_limit")

    def _abandon_for_patience(self, journey, tick, *, observed_tick, receipt=None):
        """Record a confirmed cancellation, or a transfer with no live request."""
        waited = cumulative_wait_ticks(journey, tick)
        journey["stage"] = "abandoned"
        journey["abandoned_tick"] = tick
        journey["abandonment_wait_ticks"] = waited
        journey["abandonment_reason"] = "passenger_patience_exhausted"
        journey["patience"]["expired_tick"] = tick
        journey["patience"]["observed_tick"] = observed_tick
        journey["patience"]["total_wait_seconds_at_abandonment"] = waited * self.step_size
        if receipt is not None:
            journey["patience"]["native_cancellation"] = copy.deepcopy(receipt)

    def expire_due(self, tick, cancel=None):
        """Enforce original-journey patience after refreshing native journals.

        ``cancel(leg, journey)`` must return ``{"confirmed": True, ...}`` only
        after the paused simulator confirms cancellation. Assigned but unpicked
        requests count as waiting. Onboard passengers cannot be cancelled here.
        Unknown/failed mutation outcomes stop further journey mutations.
        """
        self.assert_ready()
        expired = []
        for journey in self.journeys:
            deadline = waiting_deadline_tick(journey, self.step_size)
            if deadline is None or deadline > tick:
                continue
            leg = journey["legs"][-1] if journey["legs"] else None
            needs_cancel = leg is not None and leg["pickup_tick"] is None
            receipt = None
            if needs_cancel:
                if cancel is None:
                    raise RuntimeError("Passenger patience requires confirmed native request cancellation")
                try:
                    receipt = cancel(leg, journey)
                    if not isinstance(receipt, dict) or receipt.get("confirmed") is not True:
                        raise RuntimeError("Native request cancellation did not confirm passenger abandonment")
                except Exception as error:
                    self.failure = "Patience cancellation: " + str(error)
                    raise
            # Active requests leave when cancellation actually occurs. A
            # transfer gap has no native request and can retain its model tick.
            abandoned_tick = tick if needs_cancel else deadline
            self._abandon_for_patience(journey, abandoned_tick, observed_tick=tick, receipt=receipt)
            journey["patience"]["deadline_tick"] = deadline
            journey["patience"]["cancellation_lateness_seconds"] = max(0, abandoned_tick - deadline) * self.step_size
            expired.append({"journey_id": journey["journey_id"],
                            "request_id": leg["request_id"] if needs_cancel else None,
                            "leg_kind": leg["kind"] if needs_cancel else "transfer",
                            "deadline_tick": deadline, "abandonment_tick": abandoned_tick})
        return expired

    def next_patience_seconds(self):
        ticks = [deadline for journey in self.journeys
                 if (deadline := waiting_deadline_tick(journey, self.step_size)) is not None]
        return (min(ticks) - self.start_tick) * self.step_size if ticks else math.inf

    def release_due(self, tick, inject):
        self.assert_ready()
        for journey in self.journeys:
            if journey["stage"] not in {"transfer_to_bus", "transfer_to_egress"} or journey["release_tick"] > tick:
                continue
            deadline = waiting_deadline_tick(journey, self.step_size)
            if deadline is not None and deadline <= tick:
                self._abandon_for_patience(journey, deadline, observed_tick=tick)
                journey["patience"]["deadline_tick"] = deadline
                journey["patience"]["cancellation_lateness_seconds"] = 0.0
                continue
            previous = journey["legs"][-1]
            ready = previous["completion_tick"]
            plan = journey["plan"]
            if journey["stage"] == "transfer_to_bus":
                connection_limits = ({"max_bus_distance_m": plan["max_bus_distance_m"]}
                                     if "max_bus_distance_m" in plan else {})
                departure = self.planner.next_departure(plan["line_id"], plan["board_stop_id"], plan["alight_stop_id"],
                                                       (tick - self.start_tick) * self.step_size, **connection_limits)
                if departure is None:
                    journey["fallback_after_access"] = True
                    self._leg(journey, "recovery", plan["board_stop_id"], journey["destination"], ready, tick, inject)
                else:
                    # Keep the actual rechecked source run and its distance in
                    # the audit. A later run may follow a different GPS trace.
                    # The same board/alight pair retains its original feeder
                    # distances, alpha budget and planned mileage saving.
                    journey["boarding_connection"] = copy.deepcopy(departure)
                    plan.update(departure)
                    if "bus_distance_m" in departure:
                        plan["total_distance_m"] = plan["access_distance_m"] + departure["bus_distance_m"] + plan["egress_distance_m"]
                        plan["detour_ratio"] = plan["total_distance_m"] / plan["direct_distance_m"]
                        plan["planned_destination_arrival_seconds"] = departure["alight_arrival_seconds"] + plan["egress_distance_m"] / self.settings["access_speed_mps"]
                    self._leg(journey, "bus", plan["board_stop_id"], plan["alight_stop_id"], ready, tick, inject,
                              line_id=plan["line_id"], observed_run_id=departure.get("observed_run_id"))
            else:
                self._leg(journey, "egress", plan["alight_stop_id"], journey["destination"], ready, tick, inject)

    def next_release_seconds(self):
        ticks = [j["release_tick"] for j in self.journeys if j["stage"] in {"transfer_to_bus", "transfer_to_egress"}]
        return (min(ticks) - self.start_tick) * self.step_size if ticks else math.inf

    def report(self, tick, *, details=False):
        completed = [j for j in self.journeys if j["stage"] == "completed"]
        passengers = sum(j["passengers"] for j in self.journeys)
        served = sum(j["passengers"] for j in completed)
        waits = [(j, sum(leg["pickup_tick"] - leg["ready_tick"] for leg in j["legs"]) * self.step_size) for j in completed]
        total_time = sum((j["completion_tick"] - j["generation_tick"]) * self.step_size * j["passengers"] for j in completed)
        stages = Counter(j["stage"] for j in self.journeys)
        result = {"available": self.live, "strategy": self.settings["mode"],
                  "patience_model": copy.deepcopy(self.patience),
                  "patience_abandoned_requests": sum(j.get("abandonment_reason") == "passenger_patience_exhausted"
                                                       for j in self.journeys),
                  "patience_abandoned_passengers": sum(j["passengers"] for j in self.journeys
                                                       if j.get("abandonment_reason") == "passenger_patience_exhausted"),
                  "feeder_fleet_policy": self.settings["feeder_fleet_policy"],
                  "feeder_reuse_radius_miles": self.settings["feeder_reuse_radius_miles"],
                  "microtransit_mileage_reduction_required": self.settings["mode"] == "intermodal",
                  "feeder_distance_ratio_limit": self.settings["feeder_distance_ratio_limit"],
                  "connection_selection": self.settings["connection_selection"],
                  "max_bus_wait_seconds": self.settings["max_bus_wait_seconds"],
                  "generated_requests": len(self.journeys), "generated_passengers": passengers,
                  "served_passengers": served if self.live else None,
                  "completed_requests": len(completed) if self.live else None,
                  "service_rate_percent": 100 * served / passengers if self.live and passengers else None,
                  "average_waiting_time_seconds": sum(j["passengers"] * wait for j, wait in waits) / served if served else None,
                  "average_journey_time_seconds": total_time / served if served else None,
                  "planned_intermodal_requests": sum(j["plan"]["mode"] == "intermodal" for j in self.journeys),
                  "completed_intermodal_requests": sum(any(leg["kind"] == "bus" for leg in j["legs"]) for j in completed),
                  "direct_fallback_requests": sum(j["plan"]["mode"] != "intermodal" for j in self.journeys) if self.settings["mode"] == "intermodal" else 0,
                  "recovery_requests": sum(j["fallback_after_access"] for j in self.journeys),
                  "abandoned_requests": stages["abandoned"], "stage_counts": dict(stages),
                  "abandoned_passengers": sum(j["passengers"] for j in self.journeys if j["stage"] == "abandoned"),
                  "waiting_passengers": sum(j["passengers"] for j in self.journeys
                      if j["stage"].startswith("transfer_to_") or (j["stage"] not in {"completed", "abandoned"}
                          and j["legs"] and j["legs"][-1]["pickup_tick"] is None)),
                  "incomplete_requests": len(self.journeys) - len(completed),
                  "recent_journeys": [{"journey_id": j["journey_id"], "stage": j["stage"],
                      "passengers": j["passengers"], "origin": j["origin"], "destination": j["destination"],
                      **{key: j["plan"].get(key) for key in ("line_id", "line_name", "board_stop_id", "alight_stop_id", "detour_ratio",
                          "planned_microtransit_distance_m", "planned_microtransit_saved_m", "planned_microtransit_saved_fraction",
                          "feeder_distance_ratio_limit", "max_feeder_distance_m", "planned_feeder_distance_ratio")}}
                      for j in self.journeys[-20:]],
                  "definitions": {"served": "Original passengers reaching the final destination; transfer legs are not additional passengers.",
                                  "patience": "When active, one deterministic latent budget per original party covers cumulative pre-pickup waiting across taxi, bus, transfer-buffer and recovery stages. Onboard travel does not consume the budget. Assigned-but-unpicked taxi requests can expire. Native pickup at the deadline wins the tie. Abandonment requires a confirmed native cancellation or an empty transfer gap. Parameters are an operational model whose empirical interpretation depends on the separately documented calibration cohort.",
                                  "feeder_fleet": "reactive_bus_stop starts with an empty feeder pool. Each ready access, egress or recovery request reuses the closest available feeder by current projected distance; if none is available, create a six-seat taxi at the nearest bus-stop spawn zone by native approach route. Feeder taxis park at dropoff and remain available. The direct/fallback pool remains fixed. Feeder supply has no fixed upper limit. Shared uses the initial pool for every taxi leg.",
                                  "waiting": "Passenger-weighted sum of all pre-pickup waits for completed journeys, including transfer buffers and controller delay.",
                                  "journey_time": "Passenger-weighted original generation to final dropoff for completed journeys.",
                                  "detour": "Planned road access and egress plus the selected observed or timetable bus trace (legacy: bus road path), divided by direct road distance. Actual taxi routing may differ; this is not a guarantee of realized total detour.",
                                  "microtransit_mileage_saving": "Connecting service also requires planned road access plus egress < feeder_distance_ratio_limit (alpha) times direct road distance, beyond floating-point tolerance. Alpha ranges from 0 (no connections) to 1; its default is 0.5. Saved meters still equal direct minus access minus egress; saved fraction divides this by direct distance. Fixed bus mileage, unknown pickup deadhead and charging travel are excluded. The separate full passenger-path detour limit remains in force. These estimates do not guarantee lower realized fleet mileage or savings after a recovery taxi.",
                                  "fallback": "No qualifying connection at origin: direct taxi. Connection unavailable after access: taxi from the actual transfer stop.",
                                  "connection_selection": "Distance-only selection jointly minimizes directed-road first-mile plus last-mile distance over ordered stop pairs on one line, subject to alpha and total-path distance constraints. Departure times are first consulted after actual access and transfer buffer; there is no bus-wait cap when max_bus_wait_seconds is null. Timetable-feasible selection is retained only as an explicit legacy option.",
                                  "incomplete": "All journeys not completed by this observation, including abandonment; never counted as served."}}
        if details:
            result["journeys"] = copy.deepcopy(self.journeys)
        return result
