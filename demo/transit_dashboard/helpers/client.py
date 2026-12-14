"""Client extensions used only by the transit dashboard's isolated runtime.

The shared METSRClient and model API mixins retain their upstream behavior.
TransitDemoClient opts into the demo's bus journals, six-seat/reactive taxis,
safe zone creation, and reduced zone counters without global monkeypatching.
"""

import json
import math

from clients.METSRClient import METSRClient
from models._api_utils import (
    _batch_field_values, _optional_vehicle_lengths, _optional_vehicle_parameters,
)
from utils.primitives import _as_list


class TransitDemoAPIsMixin:
    """Opt-in API helpers for the demo's patched native simulator."""

    def add_observed_bus_runs(self, records):
        """Create or append source-vehicle blocks of exogenous bus service.

        Requires ``transitObservedBusVersion=1``. One record, or a list, has
        ``sourceVehicleId``, ``passengerCapacity`` (default40), explicit
        ``transformCoordinates`` (True for de-offset SUMO x/y, False for native
        longitude/latitude), ``maxInterpolationGapTicks``, and ``runs``.
        Each run contains ``sourceRunId``, ``routeName``, optional ``sourceKind``
        (gps/default or timetable), optional ``stopZoneIds`` (an ordered subset
        of the registered route), per-stop ``arrivalTicks``/``departureTicks``,
        and ``trajectory`` rows ``[tick,x,y]``. Times are native simulation ticks.

        The same source vehicle keeps its native bus ID across uploads/runs.
        Runs must be future, nonoverlapping, and bounded by trajectory samples
        whose gaps satisfy the declared bound. Upload modest batches per vehicle
        before advancing. Native boarding, capacity, and dropoff journals remain
        authoritative; motion is exogenous and bus energy is not modeled.
        Each response record has busId, sourceVehicleId, addedRunIds, and status.
        """
        rows = [records] if isinstance(records, dict) else records
        if not isinstance(rows, list) or not rows or any(not isinstance(row, dict) for row in rows):
            raise ValueError("records must contain one or more observed vehicle objects")
        if any(not isinstance(row.get("sourceVehicleId"), str) or not row["sourceVehicleId"].strip()
               for row in rows):
            raise ValueError("sourceVehicleId must be a nonempty string")
        try:
            rows = json.loads(json.dumps(rows, allow_nan=False))
        except (TypeError, ValueError) as error:
            raise ValueError("Observed service must contain finite JSON values") from error
        response = self.send_receive_msg({"messageType": "addObservedBusRuns", "data": rows}, ignore_heartbeats=True)
        assert response["messageType"] == "addObservedBusRuns", response["messageType"]
        assert response["status"] in {"ok", "partial"}, response["status"]
        return response

    def add_bus_requests(self, zoneID, dest, num, max_waiting_time = None, *, route_name=None, observed_run_id=None):
        """Add one or more pending bus requests.

        ``max_waiting_time`` is optional and uses simulation ticks. It maps to
        the API field ``maxWaitTicks``. When it is positive, the simulator
        overrides the request's default waiting tolerance.

        ``route_name`` optionally binds each request to a particular registered
        route (scalar or aligned list). It requires ``transitIntermodalVersion``
        support; an invalid or incompatible route is rejected without falling
        back to another line. Omit it to preserve the native route selection.
        ``observed_run_id`` additionally binds to an uploaded ``sourceRunId``
        (scalar or aligned list), requiring observed replay support. Native
        boarding then rejects other runs, including earlier same-line runs.
        """
        msg = {
                "messageType": "addBusRequests",
                "data": []
                }
        if not isinstance(zoneID, list):
            zoneID = [zoneID]
        if not isinstance(dest, list):
            dest = [dest] * len(zoneID)
        if not isinstance(num, list):
            num = [num] * len(zoneID)
        if max_waiting_time is None:
            max_waiting_time = [None] * len(zoneID)
        elif not isinstance(max_waiting_time, list):
            max_waiting_time = [max_waiting_time] * len(zoneID)
        assert len(zoneID) == len(dest) == len(num) == len(max_waiting_time), \
            "zoneID, dest, num, and max_waiting_time must have the same length"
        route_names = _batch_field_values(route_name, len(zoneID), "route_name", batch_name="zoneID")
        if any(name is not None and (not isinstance(name, str) or not name.strip()) for name in route_names):
            raise ValueError("route_name must contain nonempty route names or None")
        run_ids = _batch_field_values(observed_run_id, len(zoneID), "observed_run_id", batch_name="zoneID")
        if any(run is not None and (not isinstance(run, str) or not run.strip()) for run in run_ids):
            raise ValueError("observed_run_id must contain nonempty source run IDs or None")

        for zoneID, dest, num, max_wait, name, run in zip(zoneID, dest, num, max_waiting_time, route_names, run_ids):
            record = {"originZoneId": zoneID, "destinationZoneId": dest, "passengerCount": num}
            if max_wait is not None:
                record["maxWaitTicks"] = max_wait
            if name is not None:
                record["routeName"] = name
            if run is not None:
                record["observedRunId"] = run
            msg["data"].append(record)
        res = self.send_receive_msg(msg, ignore_heartbeats=True)
        assert res["messageType"] == "addBusRequests", res["messageType"]
        assert res["status"] in {"ok", "partial"}, res["status"]
        return res

    def add_taxi(self, zoneID, num, length = None, *,
            vehicle_mass=None, battery_capacity=None, initial_soc=None,
            meters_per_kwh=None, energy_parameters=None, passenger_capacity=None,
            retire_after_service=False):
        """Spawn parked e-taxis, optionally with a custom length in meters.

        ``length`` may be a scalar or one value per zone. When omitted, the
        simulator uses ``DEFAULT_VEHICLE_LENGTH``. Each successful record
        returns the applied ``vehicleLength`` together with the spawned ``vehicleIds``.
        Optional creation-only parameters accept scalars or per-record lists:
        ``vehicle_mass`` (kg), ``battery_capacity`` (kWh), ``initial_soc`` (0..1),
        ``meters_per_kwh``, and ``energy_parameters`` (native coefficient names).
        ``passenger_capacity`` requires native capacity support, supplied by the
        transit demos' isolated runtime extension. Omit it for ordinary taxis.
        ``retire_after_service=True`` opts into one completed passenger leg,
        followed by native retirement before charging. Requires
        ``transitReactiveFleetVersion=1``; ordinary taxis default to False.
        """
        msg = {"messageType": "addTaxi", "data": []}
        zone_ids = _as_list(zoneID)
        counts = _batch_field_values(num, len(zone_ids), "num", batch_name="zoneId")
        lengths = _optional_vehicle_lengths(length, len(zone_ids), "zoneId")
        for zone_id, count, vehicle_length in zip(zone_ids, counts, lengths):
            record = {"zoneId": zone_id, "vehicleCount": count}
            if vehicle_length is not None:
                record["vehicleLength"] = vehicle_length
            msg["data"].append(record)
        parameters = _optional_vehicle_parameters(len(zone_ids), "zone_ids",
            vehicle_mass=vehicle_mass, battery_capacity=battery_capacity,
            initial_soc=initial_soc, meters_per_kwh=meters_per_kwh,
            energy_parameters=energy_parameters)
        for record, values in zip(msg["data"], parameters):
            record.update(values)
        if passenger_capacity is not None:
            capacities = _batch_field_values(passenger_capacity, len(zone_ids),
                                             "passenger_capacity", batch_name="zoneId")
            for record, capacity in zip(msg["data"], capacities):
                if isinstance(capacity, bool) or not isinstance(capacity, int) or not 1 <= capacity <= 100:
                    raise ValueError("passenger_capacity must be an integer between 1 and 100")
                record["passengerCapacity"] = capacity
        retire_flags = _batch_field_values(retire_after_service, len(zone_ids),
                                           "retire_after_service", batch_name="zoneId")
        for record, flag in zip(msg["data"], retire_flags):
            if not isinstance(flag, bool):
                raise ValueError("retire_after_service must be a boolean")
            if flag:
                record["retireAfterService"] = True

        res = self.send_receive_msg(msg, ignore_heartbeats=True)
        assert res["messageType"] == "addTaxi", res["messageType"]
        assert res["status"] in {"ok", "partial"}, res["status"]
        return res

    def retire_taxi(self, taxi_ids):
        """Retire opt-in reactive taxis only when empty and idle.

        This never marks a passenger trip complete. Registered taxi objects,
        native journals and final lifetime counters remain queryable.
        """
        identifiers = _as_list(taxi_ids)
        if any(isinstance(value, bool) or not isinstance(value, int) for value in identifiers):
            raise ValueError("taxi_ids must be integer IDs")
        res = self.send_receive_msg({"messageType": "retireTaxi", "data": identifiers}, ignore_heartbeats=True)
        assert res["messageType"] == "retireTaxi", res["messageType"]
        return res

    def add_zone(self, x, y, capacity, zone_type, z=0.0, transform_coord=False,
                 *, timeout=300.0):
        """Create zones once, allowing time for native road-zone reassignment.

        ``timeout`` is a positive finite number of seconds. Zone creation is
        not idempotent: a missing response must never trigger another send.
        Start a fresh simulator if the outcome is unknown after a timeout.
        """
        try:
            timeout_seconds = float(timeout)
        except (TypeError, ValueError, OverflowError) as exc:
            raise ValueError("addZone timeout must be finite and positive") from exc
        if isinstance(timeout, bool) or not math.isfinite(timeout_seconds) or timeout_seconds <= 0:
            raise ValueError("addZone timeout must be finite and positive")
        msg = {"messageType": "addZone", "data": []}
        if not isinstance(x, list):
            x = [x]
            y = [y]
            z = [z]
            capacity = [capacity]
            zone_type = [zone_type]
        if not isinstance(z, list):
            z = [z] * len(x)
        if not isinstance(transform_coord, list):
            transform_coord = [transform_coord] * len(x)
        assert len(x) == len(y) == len(z) == len(capacity) == len(zone_type), \
            "x, y, z, capacity, and zone_type must have the same length"
        for xi, yi, zi, cap, ztype, tc in zip(x, y, z, capacity, zone_type, transform_coord):
            msg["data"].append({"x": xi, "y": yi, "z": zi, "transformCoordinates": tc, "capacity": cap, "zoneType": ztype})
        try:
            res = self.send_receive_msg(
                msg, ignore_heartbeats=True, max_attempts=1,
                timeout=timeout_seconds, return_errors=True,
            )
        except TimeoutError as exc:
            raise TimeoutError(
                f"METS-R SIM addZone timed out after {timeout_seconds:g} seconds. "
                "The outcome is unknown: zone creation may already have applied. "
                "The request was not retried; start a fresh simulator before deploying again."
            ) from exc
        except Exception as exc:
            raise RuntimeError(
                f"METS-R SIM addZone failed while awaiting its response: {exc}. "
                "The outcome is unknown: zone creation may already have applied. "
                "The request was not retried; start a fresh simulator before deploying again."
            ) from exc
        if isinstance(res, dict) and res.get("messageType") == "error":
            raise RuntimeError(f"METS-R SIM rejected addZone: {res}")
        if not isinstance(res, dict) or res.get("messageType") != "addZone":
            response_type = res.get("messageType") if isinstance(res, dict) else type(res).__name__
            raise RuntimeError(
                f"METS-R SIM expected addZone response, received {response_type!r}. "
                "The zone creation outcome is unknown; start a fresh simulator before deploying again."
            )
        if res.get("status") not in {"ok", "partial"}:
            raise RuntimeError(f"METS-R SIM rejected addZone: {res}")
        return res

    def query_request(self, reqID):
        """Query one or more ride-hailing or bus request records by ID.

        The transit intermodal extension retains queue-timeout records with
        ``status="ok"``, ``requestState="abandoned"`` and ``abandonmentTick``.
        Live records expose ``requestState`` separately from API status. Missing
        IDs are not completion evidence; completed taxi/bus legs are retained
        in their vehicles' native ``transitMetrics.pickupSamples`` journals.
        """
        msg = {"messageType": "request", "data": []}
        if not isinstance(reqID, list):
            reqID = [reqID]
        for rid in reqID:
            msg["data"].append(rid)
        res = self.send_receive_msg(msg, ignore_heartbeats=True)
        assert res["messageType"] == "request", res["messageType"]
        return res

    def query_zone(self, id = None, *, field_mask=None):
        """Query demand and supply statistics for one or more traffic zones.

        Without ``id`` returns the full zone index::

            {'zoneIds': [...], 'messageType': 'zone'}

        With ``id`` each matched zone produces::

            {
              'zoneId':      <int>   zone ID,
              'zoneType':    <int>   zone type code,
              'taxiDemand':  <int>   number of pending taxi requests currently
                                     waiting in this zone,
              'busDemand':   <int>   number of pending bus requests currently
                                     waiting in this zone,
              'vehicleStock': <int>  number of available taxis parked / cruising
                                     in this zone at this tick,
              'x':           <float> centroid x coordinate (network CRS),
              'y':           <float> centroid y coordinate (network CRS),
              'z':           <float> centroid elevation,
              'leftTaxiRequests':    <int> cumulative taxi requests that
                                           abandoned after waiting too long,
              'leftTaxiPassengers':  <int> cumulative passengers in those
                                           abandoned taxi requests,
              'leftBusRequests':     <int> cumulative bus requests that
                                           abandoned after waiting too long,
              'leftBusPassengers':   <int> cumulative passengers in those
                                           abandoned bus requests
            }

        Parameters
        ----------
        id : int | list[int] | None
            Zone ID(s) to query. Pass ``None`` to get the full zone ID list.
        field_mask : list[str] | tuple[str] | None
            Optional selected record fields. ``zoneId`` and error information
            are always retained. Requires native ``transitZoneFieldMaskVersion``
            capability 1 for reduced payloads; omit for the legacy full record.
        """
        my_msg = {"messageType": "zone"}
        if field_mask is not None:
            if not isinstance(field_mask, (list, tuple)) or any(
                    not isinstance(field, str) or not field.strip() for field in field_mask):
                raise ValueError("field_mask must be a list of nonempty field names")
            my_msg["fieldMask"] = list(dict.fromkeys(field_mask))
        if id is not None:
            my_msg['data'] = []
            if not isinstance(id, list):
                id = [id]
            for i in id:
                my_msg['data'].append(i)
        res = self.send_receive_msg(my_msg, ignore_heartbeats=True)
        assert res["messageType"] == "zone", res["messageType"]
        return res


class TransitDemoClient(TransitDemoAPIsMixin, METSRClient):
    """METS-R client with extensions confined to the transit dashboard demo."""
