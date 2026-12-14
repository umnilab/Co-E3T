"""Taxi-only cumulative results from native lifecycle and movement counters.

No coordinate chords, pending-request waits, reserved-seat counts, battery
differences, or fleet-wide zone totals are used as substitutes for outcomes.
Register demo-created taxis and take a baseline while the simulator is paused
at creation; then feed complete ``query_taxi`` records after each native step.
"""
from __future__ import annotations

import math
from copy import deepcopy

METERS_PER_MILE = 1609.344
METRIC_KEYS = (
    "total_vehicle_mileage_miles", "served_passengers", "service_rate_percent",
    "average_waiting_time_seconds", "total_deadhead_mileage_miles",
    "total_vacant_time_seconds", "total_energy_kwh", "completed_requests",
    "request_service_rate_percent", "picked_up_requests", "picked_up_passengers",
)
DEFINITIONS = {
    "scope": "Only microtransit taxi IDs created by this dashboard; buses excluded.",
    "served_passengers": "Passengers who actually reached their destination (native dropoff).",
    "service_rate_percent": "100 × completed passengers / generated microtransit passengers to date.",
    "request_service_rate_percent": "100 × completed requests / generated microtransit requests to date.",
    "average_waiting_time_seconds": "Passenger-weighted generation-to-actual-pickup wait; includes picked-up trips still on board.",
    "total_vehicle_mileage_miles": "Native physical movement along roads and connectors since taxi creation baseline; no polling interpolation.",
    "total_deadhead_mileage_miles": "Native movement with no passenger physically on board; matched reservations do not count as occupancy.",
    "total_vacant_time_seconds": "Total vehicle-seconds with nobody on board, including parked, driving to pickup, cruising and charging intervals.",
    "total_energy_kwh": "Native net energy consumption since baseline in kWh; regenerative recovery subtracts. Charging input energy is not consumption.",
    "fleet_size": "Legacy cumulative count of all registered taxis, including retired vehicles; not the concurrent fleet.",
    "initial_pool_size": "Taxis registered as the initial reusable pool.",
    "created_vehicle_count": "Additional reactive taxis created during the run; excludes the initial pool.",
    "total_registered_vehicle_count": "Initial pool plus all reactive taxis ever created, including retired vehicles.",
    "active_vehicle_count": "Registered taxis that have not retired, including parked and charging vehicles.",
    "retired_vehicle_count": "Taxis whose final native counters have been captured and frozen after retirement.",
    "peak_active_vehicle_count": "Maximum simultaneous active taxis, including the initial pool; native birth/retirement ticks are used when available.",
}
COUNTER_KEYS = ("distanceMeters", "emptyDistanceMeters", "emptySeconds", "energyConsumed",
                "dropoffRequests", "dropoffPassengers", "pickupRequests", "pickupPassengers")


def _number(value, label, *, minimum=None, integer=False):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError(f"{label} must be finite numeric data")
    if minimum is not None and value < minimum:
        raise ValueError(f"{label} must be at least {minimum}")
    if integer and value != int(value):
        raise ValueError(f"{label} must be an integer")
    return int(value) if integer else float(value)


def _read_row(row):
    native = row.get("transitMetrics")
    if not isinstance(native, dict) or native.get("version") != 1:
        raise ValueError("native taxi lifecycle metrics extension version 1 is unavailable")
    values = {key: _number(native.get(key), key, minimum=0) for key in
              ("distanceMeters", "emptyDistanceMeters", "emptySeconds")}
    if values["emptyDistanceMeters"] > values["distanceMeters"] + 1e-7:
        raise ValueError("native empty distance exceeds total distance")
    values["energyConsumed"] = _number(row.get("energyConsumed", row.get("totalEnergyConsumed")), "energyConsumed")
    for key in ("dropoffRequests", "dropoffPassengers", "pickupRequests", "pickupPassengers"):
        values[key] = _number(row.get(key), key, minimum=0, integer=True)
    samples = []
    if not isinstance(native.get("pickupSamples"), list):
        raise ValueError("native pickup sample journal is unavailable")
    seen = set()
    for sample in native["pickupSamples"]:
        request_id = _number(sample.get("requestId"), "requestId", minimum=0, integer=True)
        passengers = _number(sample.get("passengers"), "passengers", minimum=1, integer=True)
        pickup_tick = _number(sample.get("pickupTick"), "pickupTick", minimum=0, integer=True)
        generation_tick = _number(sample.get("generationTick"), "generationTick", minimum=0, integer=True)
        if pickup_tick < generation_tick or (request_id, pickup_tick) in seen:
            raise ValueError("native pickup journal contains an invalid time or duplicate")
        seen.add((request_id, pickup_tick))
        completion_tick = sample.get("completionTick")
        if completion_tick is not None:
            completion_tick = _number(completion_tick, "completionTick", minimum=pickup_tick, integer=True)
        samples.append({"request_id": request_id, "passengers": passengers,
                        "waiting_seconds": _number(sample.get("waitingSeconds"), "waitingSeconds", minimum=0),
                        "generation_tick": generation_tick, "pickup_tick": pickup_tick,
                        "completion_tick": completion_tick,
                        "status": "completed" if completion_tick is not None else "on_board"})
    completed = [sample for sample in samples if sample["completion_tick"] is not None]
    if (len(samples) != values["pickupRequests"] or sum(sample["passengers"] for sample in samples) != values["pickupPassengers"]
            or len(completed) != values["dropoffRequests"] or sum(sample["passengers"] for sample in completed) != values["dropoffPassengers"]):
        raise ValueError("native pickup/completion journal does not reconcile with lifecycle counters")
    values["samples"] = samples
    return values


def _sample_key(sample):
    return sample["request_id"], sample["pickup_tick"]


def _check_progress(values, previous, taxi_id):
    for key in COUNTER_KEYS:
        # Regenerative recovery can reduce net consumed energy.
        if key != "energyConsumed" and values[key] + 1e-7 < previous[key]:
            raise ValueError(f"native cumulative counter reset for taxi {taxi_id}: {key}")
    current_samples = {_sample_key(sample): sample for sample in values["samples"]}
    for old in previous["samples"]:
        sample = current_samples.get(_sample_key(old))
        if sample is None or any(sample[key] != old[key] for key in
                                 ("passengers", "waiting_seconds", "generation_tick")):
            raise ValueError(f"native pickup journal changed for taxi {taxi_id}")
        if old["completion_tick"] is not None and sample["completion_tick"] != old["completion_tick"]:
            raise ValueError(f"native completion journal changed for taxi {taxi_id}")


def _registration(cohort, created_tick):
    if cohort not in ("initial_pool", "reactive"):
        raise ValueError("taxi cohort must be initial_pool or reactive")
    return {"cohort": cohort,
            "created_tick": (_number(created_tick, "created_tick", minimum=0, integer=True)
                             if created_tick is not None else None),
            "retired_tick": None}


def _native_created_tick(row, registered_tick=None):
    tick = row["transitMetrics"].get("createdTick")
    if tick is not None:
        tick = _number(tick, "native createdTick", minimum=0, integer=True)
        if registered_tick is not None and registered_tick != tick:
            raise ValueError("native taxi creation tick differs from registration")
    return tick if tick is not None else registered_tick


class MicrotransitMetricsCollector:
    """Baseline-subtracted exact native metrics, scoped to registered taxi IDs."""

    def __init__(self):
        self._taxi_ids = set()
        self._baselines = {}
        self._latest = {}
        self._raw_rows = {}
        self._registrations = {}
        self._retired_ids = set()
        self._peak_registered_active = 0

    @property
    def taxi_ids(self):
        """All owned IDs, including retired taxis, for cumulative audits."""
        return sorted(self._taxi_ids)

    @property
    def active_taxi_ids(self):
        """IDs that must be queried at the next native boundary."""
        return sorted(self._taxi_ids.difference(self._retired_ids))

    @property
    def final_fleet_records(self):
        """Latest raw native records, with retired rows retained permanently."""
        missing = self._taxi_ids.difference(self._raw_rows)
        if missing:
            raise ValueError(f"Native records have not been captured for {len(missing)} owned taxi(s).")
        return [deepcopy(self._raw_rows[taxi_id]) for taxi_id in self.taxi_ids]

    @property
    def vehicle_registration_records(self):
        return [{"taxi_id": taxi_id, **self._registrations[taxi_id]}
                for taxi_id in self.taxi_ids]

    @property
    def fleet_summary(self):
        registrations = list(self._registrations.values())
        peak = self._peak_registered_active
        if registrations and all(record["created_tick"] is not None for record in registrations):
            # Compute from native lifetimes, not the order in which polling
            # discovers births/retirements. Retirement ends an active interval.
            events = {}
            for record in registrations:
                start, end = record["created_tick"], record["retired_tick"]
                events[start] = events.get(start, 0) + 1
                if end is not None:
                    events[end] = events.get(end, 0) - 1
            concurrent, peak = 0, 0
            for tick in sorted(events):
                concurrent += events[tick]
                peak = max(peak, concurrent)
            # An immediately retired, never-dispatched taxi was still created.
            peak = max(peak, 1)
        initial = sum(record["cohort"] == "initial_pool" for record in registrations)
        return {"fleet_size": len(self._taxi_ids), "initial_pool_size": initial,
                "created_vehicle_count": len(self._taxi_ids) - initial,
                "total_registered_vehicle_count": len(self._taxi_ids),
                "active_vehicle_count": len(self._taxi_ids) - len(self._retired_ids),
                "retired_vehicle_count": len(self._retired_ids),
                "peak_active_vehicle_count": peak}

    def register_taxis(self, ids, *, cohort="initial_pool", created_tick=None):
        metadata = _registration(cohort, created_tick)
        values = {_number(value, "taxi ID", minimum=0, integer=True) for value in ids}
        for taxi_id in values.intersection(self._taxi_ids):
            existing = self._registrations[taxi_id]
            if existing["cohort"] != cohort or (created_tick is not None and
                    existing["created_tick"] not in (None, metadata["created_tick"])):
                raise ValueError(f"taxi {taxi_id} is already registered with different birth metadata")
        for taxi_id in values.difference(self._taxi_ids):
            self._registrations[taxi_id] = dict(metadata)
        self._taxi_ids.update(values)
        self._peak_registered_active = max(self._peak_registered_active, len(self.active_taxi_ids))

    def capture_births(self, taxi_records, *, created_tick=None, cohort="reactive"):
        """Atomically baseline only newly created taxis, before any native step.

        Existing taxis need not be queried and their counters/journals are never
        reset. Nonzero creation counters are rejected instead of silently
        discarding movement, waiting time or service before this capture.
        """
        metadata = _registration(cohort, created_tick)
        births = {}
        for row in taxi_records:
            if not isinstance(row, dict):
                raise ValueError("new taxi records must be objects")
            taxi_id = _number(row.get("taxiId", row.get("ID")), "taxi ID", minimum=0, integer=True)
            if taxi_id in self._taxi_ids or taxi_id in births:
                raise ValueError(f"taxi {taxi_id} birth was already registered")
            values = _read_row(row)
            if any(abs(values[key]) > 1e-7 for key in COUNTER_KEYS) or values["samples"]:
                raise ValueError(f"taxi {taxi_id} birth counters must be zero before its first native step")
            if row.get("retired", False):
                raise ValueError(f"taxi {taxi_id} is already retired at birth capture")
            registration = dict(metadata)
            registration["created_tick"] = _native_created_tick(row, metadata["created_tick"])
            snapshot_tick = row["transitMetrics"].get("snapshotTick")
            if snapshot_tick is not None:
                snapshot_tick = _number(snapshot_tick, "snapshotTick", minimum=0, integer=True)
                if registration["created_tick"] is not None and snapshot_tick != registration["created_tick"]:
                    raise ValueError(f"taxi {taxi_id} birth snapshot must be captured at its creation tick")
            births[taxi_id] = (values, deepcopy(row), registration)
        for taxi_id, (values, row, registration) in births.items():
            self._taxi_ids.add(taxi_id)
            self._baselines[taxi_id] = deepcopy(values)
            self._latest[taxi_id] = values
            self._raw_rows[taxi_id] = row
            self._registrations[taxi_id] = registration
        self._peak_registered_active = max(self._peak_registered_active, len(self.active_taxi_ids))
        return sorted(births)

    def retire_taxis(self, final_rows, *, retired_tick=None):
        """Freeze final native rows before excluding retired taxis from queries.

        Retirement must be confirmed by the simulator; this method never
        manufactures dropoffs or removes unfinished journeys from metrics.
        """
        explicit_tick = (_number(retired_tick, "retired_tick", minimum=0, integer=True)
                         if retired_tick is not None else None)
        retired = {}
        for row in final_rows:
            if not isinstance(row, dict):
                raise ValueError("retired taxi records must be objects")
            taxi_id = _number(row.get("taxiId", row.get("ID")), "taxi ID", minimum=0, integer=True)
            if taxi_id not in self._taxi_ids or taxi_id not in self._baselines:
                raise ValueError(f"taxi {taxi_id} has no registered creation baseline")
            if taxi_id in retired:
                raise ValueError(f"duplicate retirement record for taxi {taxi_id}")
            if row.get("retired") is not True:
                raise ValueError(f"taxi {taxi_id} retirement is not confirmed by the native simulator")
            tick = _number(row.get("retirementTick"), "retirementTick", minimum=0, integer=True)
            if explicit_tick is not None and tick != explicit_tick:
                raise ValueError(f"taxi {taxi_id} native retirement tick differs from requested tick")
            values = _read_row(row)
            if row.get("passengerCount", 0) != 0 or row.get("onBoard") or row.get("toBoard"):
                raise ValueError(f"taxi {taxi_id} retirement still has passengers or reservations")
            registration = dict(self._registrations[taxi_id])
            registration["created_tick"] = _native_created_tick(row, registration["created_tick"])
            if registration["created_tick"] is not None and tick < registration["created_tick"]:
                raise ValueError(f"taxi {taxi_id} retirement precedes its creation")
            if _number(row["transitMetrics"].get("snapshotTick"), "snapshotTick", minimum=0,
                       integer=True) != tick:
                raise ValueError(f"taxi {taxi_id} final native snapshot must be frozen at retirement")
            if any(sample["completion_tick"] is None or sample["completion_tick"] > tick
                   for sample in values["samples"]):
                raise ValueError(f"taxi {taxi_id} retirement has an unfinished or later passenger dropoff")
            _check_progress(values, self._latest.get(taxi_id, self._baselines[taxi_id]), taxi_id)
            if taxi_id in self._retired_ids and (values != self._latest[taxi_id] or
                    tick != registration["retired_tick"]):
                raise ValueError(f"taxi {taxi_id} counters changed after retirement")
            registration["retired_tick"] = tick
            retired[taxi_id] = (values, deepcopy(row), registration)
        for taxi_id, (values, row, registration) in retired.items():
            self._latest[taxi_id] = values
            self._raw_rows[taxi_id] = row
            self._registrations[taxi_id] = registration
            self._retired_ids.add(taxi_id)
        return sorted(retired)

    def observe(self, taxi_records, *, generated_requests=0, generated_passengers=0, baseline=False):
        generated_requests = _number(generated_requests, "generated_requests", minimum=0, integer=True)
        generated_passengers = _number(generated_passengers, "generated_passengers", minimum=0, integer=True)
        result = {key: None for key in METRIC_KEYS}
        result.update(available=False, **self.fleet_summary, generated_requests=generated_requests,
                      generated_passengers=generated_passengers, waiting_time_samples=[], definitions=dict(DEFINITIONS))
        if not self._taxi_ids:
            result["reason"] = "No microtransit taxis have been deployed."
            return result
        # Ignore foreign taxis even if a caller accidentally queries the whole
        # simulator. Active taxis must be present; retired totals stay frozen.
        rows = {}
        for row in taxi_records:
            if isinstance(row, dict):
                taxi_id = row.get("taxiId", row.get("ID"))
                if isinstance(taxi_id, int) and not isinstance(taxi_id, bool) and taxi_id in self._taxi_ids:
                    rows[taxi_id] = row
        missing = set(self.active_taxi_ids).difference(rows)
        if missing:
            result["reason"] = f"Native metric snapshot is missing {len(missing)} owned taxi record(s)."
            return result
        try:
            current = {taxi_id: self._latest[taxi_id] for taxi_id in self._retired_ids}
            for taxi_id in self._retired_ids.intersection(rows):
                if _read_row(rows[taxi_id]) != self._latest[taxi_id]:
                    raise ValueError(f"taxi {taxi_id} counters changed after retirement")
            current.update({taxi_id: _read_row(rows[taxi_id]) for taxi_id in self.active_taxi_ids})
            new_baselines = deepcopy(self._baselines)
            new_registrations = deepcopy(self._registrations)
            for taxi_id in self.active_taxi_ids:
                new_registrations[taxi_id]["created_tick"] = _native_created_tick(
                    rows[taxi_id], new_registrations[taxi_id]["created_tick"])
            if baseline:
                for taxi_id, values in current.items():
                    if taxi_id not in new_baselines:
                        new_baselines[taxi_id] = deepcopy(values)
            if self._taxi_ids.difference(new_baselines):
                raise ValueError("taxi creation baseline has not been captured")
            total = {key: 0.0 for key in COUNTER_KEYS}
            samples = []
            for taxi_id, values in current.items():
                origin = new_baselines[taxi_id]
                previous = self._latest.get(taxi_id, origin)
                _check_progress(values, previous, taxi_id)
                for key in total:
                    total[key] += values[key] - origin[key]
                old_samples = {_sample_key(sample) for sample in origin["samples"]}
                for sample in values["samples"]:
                    if _sample_key(sample) not in old_samples:
                        samples.append({"taxi_id": taxi_id, **sample})
        except (ValueError, TypeError, KeyError) as error:
            result["reason"] = str(error)
            return result
        self._baselines = new_baselines
        self._latest = current
        self._registrations = new_registrations
        self._raw_rows.update({taxi_id: deepcopy(rows[taxi_id]) for taxi_id in self.active_taxi_ids})
        samples.sort(key=lambda sample: (sample["pickup_tick"], sample["taxi_id"], sample["request_id"]))
        picked_passengers = sum(sample["passengers"] for sample in samples)
        result.update(
            available=True, native_metrics_version=1, **self.fleet_summary,
            total_vehicle_mileage_miles=total["distanceMeters"] / METERS_PER_MILE,
            total_deadhead_mileage_miles=total["emptyDistanceMeters"] / METERS_PER_MILE,
            total_vacant_time_seconds=total["emptySeconds"], total_energy_kwh=total["energyConsumed"],
            served_passengers=int(total["dropoffPassengers"]), completed_requests=int(total["dropoffRequests"]),
            picked_up_requests=int(total["pickupRequests"]), picked_up_passengers=int(total["pickupPassengers"]),
            service_rate_percent=(100 * total["dropoffPassengers"] / generated_passengers if generated_passengers else None),
            request_service_rate_percent=(100 * total["dropoffRequests"] / generated_requests if generated_requests else None),
            average_waiting_time_seconds=(sum(sample["waiting_seconds"] * sample["passengers"] for sample in samples) /
                                          picked_passengers if picked_passengers else None),
            waiting_time_samples=samples,
        )
        return result
