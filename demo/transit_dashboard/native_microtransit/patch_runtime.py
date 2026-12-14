"""Compile and verify taxi capacity and lifecycle metrics in a disposable image.

No installed source or class is modified. The caller mounts the verified output
classes read-only into a *new* simulator. Native callers without a capacity keep
the original four-seat default; the transit demos explicitly request six seats.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
from pathlib import Path
import shutil
import subprocess
import tempfile

try:
    from . import observed_bus_patch, parking_patch, reactive_fleet_patch, reactive_feasibility_patch
    from .patch_fingerprint import patch_source_sha256
except ImportError:
    import observed_bus_patch, parking_patch, reactive_fleet_patch, reactive_feasibility_patch
    from patch_fingerprint import patch_source_sha256


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def replace_once(source, old, new, label):
    if source.count(old) != 1:
        raise RuntimeError(f"Unsupported native source layout at {label}; refusing an unverified patch")
    return source.replace(old, new, 1)


def patch_sources(sim_dir, destination):
    paths = {
        "vehicle": "mets_r/mobility/Vehicle.java",
        "vehicle_context": "mets_r/mobility/VehicleContext.java",
        "taxi": "mets_r/mobility/ElectricTaxi.java",
        "bus": "mets_r/mobility/ElectricBus.java",
        "bus_schedule": "mets_r/data/input/BusSchedule.java",
        "zone": "mets_r/facility/Zone.java",
        "travel_demand": "mets_r/data/input/TravelDemand.java",
        "scheduler": "mets_r/ThreadedScheduler.java",
        "message": "mets_r/communication/MessageClass.java",
        "control": "mets_r/communication/ControlMessageHandler.java",
        "query": "mets_r/communication/QueryMessageHandler.java",
    }
    originals = {name: (sim_dir / "src" / relative).read_text(encoding="utf-8") for name, relative in paths.items()}
    sources = dict(originals)
    # lastStepMove_ is the native collision-clamped movement along lane and
    # connector geometry. Capture it before trip resets; never infer movement
    # from polling coordinates or the resetting accumulated-distance field.
    sources["vehicle"] = replace_once(sources["vehicle"],
        "\tpublic void move() {", "\tprotected void recordTransitMovement(double meters) {}\n\n\tpublic void move() {",
        "native movement callback")
    sources["vehicle"] = replace_once(sources["vehicle"],
        "\t\tif (lastStepMove_ > 0.001) {\n\t\t\tthis.accummulatedDistance_ += lastStepMove_;",
        "\t\tthis.recordTransitMovement(lastStepMove_);\n\t\tif (lastStepMove_ > 0.001) {\n\t\t\tthis.accummulatedDistance_ += lastStepMove_;",
        "native actual movement accounting")
    sources["taxi"] = replace_once(sources["taxi"],
        "\tprivate int passNum;", "\tprivate TransitTaxiMetrics transitMetrics;\n\tprivate int passNum;", "taxi metric field")
    sources["taxi"] = replace_once(sources["taxi"],
        "\t\tthis.passNum = 0;",
        "\t\tthis.transitMetrics = new TransitTaxiMetrics(ContextCreator.getCurrentTick(), GlobalVariables.SIMULATION_STEP_SIZE);\n\t\tthis.passNum = 0;",
        "taxi metric creation epoch")
    sources["taxi"] = replace_once(sources["taxi"],
        "\t\tthis.pickupRequests += 1;",
        "\t\tthis.transitMetrics.pickup(request.getID(), request.getNumPeople(), request.generationTime, ContextCreator.getCurrentTick());\n\t\tthis.pickupRequests += 1;",
        "actual passenger pickup metric")
    sources["taxi"] = replace_once(sources["taxi"],
        "\t\tthis.dropoffRequests += 1;",
        "\t\tthis.transitMetrics.dropoff(request.getID(), ContextCreator.getCurrentTick());\n\t\tthis.dropoffRequests += 1;",
        "actual passenger completion metric")
    sources["taxi"] = replace_once(sources["taxi"],
        "\tpublic int remainingCapacity() {", """\t@Override
\tprotected void recordTransitMovement(double meters) { this.transitMetrics.move(meters); }

\tpublic java.util.Map<String, Object> getTransitMetrics() {
\t\treturn this.transitMetrics.snapshot(ContextCreator.getCurrentTick());
\t}

\tpublic int remainingCapacity() {""", "taxi metric accessors")
    sources["taxi"] = replace_once(sources["taxi"],
        "private static final int MAX_PASSENGERS = 4;",
        "private int passengerCapacity = 4;", "taxi capacity field")
    sources["taxi"] = replace_once(sources["taxi"],
        "Math.max(0, MAX_PASSENGERS - this.passNum)",
        "Math.max(0, this.passengerCapacity - this.passNum)", "remaining capacity")
    sources["taxi"] = replace_once(sources["taxi"],
        "\tpublic int remainingCapacity() {",
        """\tpublic int getPassengerCapacity() { return this.passengerCapacity; }

\t/** Creation-time capacity; legacy taxis retain the original four seats. */
\tpublic void setPassengerCapacity(int capacity) {
\t\tif (capacity < 1 || capacity > 100 || capacity < this.passNum)
\t\t\tthrow new IllegalArgumentException("passengerCapacity must be 1..100 and cover current passengers");
\t\tthis.passengerCapacity = capacity;
\t}

\tpublic int remainingCapacity() {""", "taxi capacity accessors")
    # Native arrival marks onLane=false but leaves lane linked-list membership.
    # An externally held taxi can then block a following occupied taxi forever.
    # Detach only the demo's empty six-seat taxis from the traffic lane; retain
    # the exact pose and road anchor, including native departure/recovery rules.
    sources["taxi"] = replace_once(sources["taxi"],
        "\t\tthis.pauseOnRoadWithoutMovement();\n\t\tContextCreator.getVehicleContext().addAvailableTaxi(this, z.getID());",
        "\t\tif (this.passengerCapacity == 6 && !this.hasPassengerAssignments() && this.getPassNum() == 0) {\n"
        "\t\t\tthis.removeFromCurrentLane();\n\t\t}\n"
        "\t\tthis.pauseOnRoadWithoutMovement();\n\t\tContextCreator.getVehicleContext().addAvailableTaxi(this, z.getID());",
        "six-seat external idle lane membership")
    sources["message"] = replace_once(sources["message"],
        "class AddTaxiToZone extends VehicleCreationParameters {",
        """class AddTaxiToZone extends VehicleCreationParameters {
        Integer passengerCapacity;

        int resolvedPassengerCapacity() {
            return passengerCapacity == null ? 4 : passengerCapacity;
        }

        @Override
        String validationError() {
            String error = super.validationError();
            if (error != null) return error;
            if (passengerCapacity != null && (passengerCapacity < 1 || passengerCapacity > 100))
                return "passengerCapacity must be an integer from 1 to 100";
            return null;
        }
""", "taxi creation parameters")
    sources["control"] = replace_once(sources["control"],
        "ElectricTaxi v = new ElectricTaxi(req.resolvedLength());",
        "ElectricTaxi v = new ElectricTaxi(req.resolvedLength());\n"
        "\t\t\t\t\tv.setPassengerCapacity(req.resolvedPassengerCapacity());", "taxi creation")
    start = sources["control"].index("private HashMap<String, Object> addTaxi(JSONObject jsonMsg)")
    end = sources["control"].index("private HashMap<String, Object> addBus(", start)
    taxi_method = sources["control"][start:end]
    taxi_method = replace_once(taxi_method, 'record.put("vehicleIds", spawnedIDs);',
        'record.put("vehicleIds", spawnedIDs);\n'
        '\t\t\t\trecord.put("passengerCapacity", req.resolvedPassengerCapacity());', "taxi response")
    sources["control"] = sources["control"][:start] + taxi_method + sources["control"][end:]
    # Demo buses start on a one-stop holding route at midnight. The native
    # ten-minute schedule window otherwise parks them permanently before the
    # morning timetable begins. Mark only these explicitly created buses and
    # let them reserve a future run; existing per-stop departure ticks still
    # control actual admission and movement. The flag survives route changes.
    sources["bus"] = replace_once(sources["bus"],
        "\tprivate ArrayList<Integer> departureTime;",
        "\tprivate ArrayList<Integer> departureTime;\n"
        "\tprivate boolean transitTimetableBus = false;\n\n"
        "\tpublic void markTransitHoldingRoute(String name) {\n"
        "\t\tthis.transitTimetableBus = name != null && name.startsWith(\"__transit_start__\");\n"
        "\t}\n\n"
        "\tpublic boolean acceptsFutureTransitSchedule() { return this.transitTimetableBus; }",
        "holding-route bus timetable marker")
    bus_start = sources["control"].index("private HashMap<String, Object> addBus(")
    bus_end = sources["control"].index("private HashMap<String, Object>", bus_start + 1)
    bus_method = sources["control"][bus_start:bus_end]
    bus_method = replace_once(bus_method, "\t\t\t\t\treq.applyTo(b);",
        "\t\t\t\t\treq.applyTo(b);\n\t\t\t\t\tb.markTransitHoldingRoute(req.routeName);",
        "mark only demo holding-route bus creation")
    sources["control"] = sources["control"][:bus_start] + bus_method + sources["control"][bus_end:]
    sources["bus_schedule"] = replace_once(sources["bus_schedule"],
        "\t\t\t\tif (this.pendingSchedules.get(startZone).peek().departureTime\n"
        "\t\t\t\t\t\t.get(0) < (ContextCreator.getCurrentTick() + 600 / GlobalVariables.SIMULATION_STEP_SIZE)) {",
        "\t\t\t\tif (b.acceptsFutureTransitSchedule() || this.pendingSchedules.get(startZone).peek().departureTime\n"
        "\t\t\t\t\t\t.get(0) < (ContextCreator.getCurrentTick() + 600 / GlobalVariables.SIMULATION_STEP_SIZE)) {",
        "reserve future schedules only for marked transit buses")
    # Actual bus boarding and alighting form a durable lifecycle journal. A
    # request disappearing from the pending queues is never completion proof.
    sources["bus"] = replace_once(sources["bus"], "\tprivate int passNum;",
        "\tprivate TransitBusMetrics transitMetrics;\n\tprivate int passNum;", "bus lifecycle field")
    sources["bus"] = replace_once(sources["bus"], "\t\tthis.passNum = 0;\n\t\tthis.nextStop = 0;\n\t\tthis.numSeat = 40;",
        "\t\tthis.transitMetrics = new TransitBusMetrics(ContextCreator.getCurrentTick(), GlobalVariables.SIMULATION_STEP_SIZE);\n\t\tthis.passNum = 0;\n\t\tthis.nextStop = 0;\n\t\tthis.numSeat = 40;",
        "bus lifecycle creation epoch")
    sources["bus"] = replace_once(sources["bus"], "\t\tthis.pickupRequests += 1;",
        "\t\tthis.transitLifecycle().pickup(p, this.getRouteID(), ContextCreator.bus_schedule.getRouteName(this.getRouteID()), ContextCreator.getCurrentTick());\n\t\tthis.pickupRequests += 1;",
        "bus native pickup journal")
    sources["bus"] = replace_once(sources["bus"], "\t\tthis.dropoffRequests += 1;",
        "\t\tthis.transitLifecycle().dropoff(request.getID(), ContextCreator.getCurrentTick());\n\t\tthis.dropoffRequests += 1;",
        "bus native completion journal")
    sources["bus"] = replace_once(sources["bus"], "\tpublic int getPassNum() {",
        "\tprivate TransitBusMetrics transitLifecycle() {\n"
        "\t\tif (this.transitMetrics == null) this.transitMetrics = new TransitBusMetrics(ContextCreator.getCurrentTick(), GlobalVariables.SIMULATION_STEP_SIZE);\n"
        "\t\treturn this.transitMetrics;\n\t}\n"
        "\tpublic java.util.Map<String, Object> getTransitMetrics() { return this.transitLifecycle().snapshot(ContextCreator.getCurrentTick()); }\n\n"
        "\tpublic int getPassNum() {", "bus lifecycle accessor")
    sources["message"] = replace_once(sources["message"], "    class OriginDestNumMaxW{",
        "    class OriginDestNumMaxW{\n        String routeName;", "optional requested bus route")
    route_match_start = sources["control"].index("\tprivate static BusRequestMatch findBusRequestMatch(int originZoneID, int destZoneID) {")
    route_match_end = sources["control"].index("\n\t// =============================================================", route_match_start)
    route_match = sources["control"][route_match_start:route_match_end]
    route_match = replace_once(route_match,
        "\tprivate static BusRequestMatch findBusRequestMatch(int originZoneID, int destZoneID) {",
        "\tprivate static BusRequestMatch findBusRequestMatch(int originZoneID, int destZoneID) {\n"
        "\t\treturn findBusRequestMatch(originZoneID, destZoneID, null);\n\t}\n\n"
        "\tprivate static BusRequestMatch findBusRequestMatch(int originZoneID, int destZoneID, String routeName) {",
        "route-restricted bus matching overload")
    route_match = replace_once(route_match,
        "\t\tif (originZone != null && originZone.traversingBusRoutes.containsKey(destZoneID)) {",
        "\t\tif (routeName != null) {\n"
        "\t\t\tint routeID = ContextCreator.bus_schedule.getRouteID(routeName);\n"
        "\t\t\tif (routeID < 0) return null;\n\t\t\trouteIDs.add(routeID);\n"
        "\t\t} else if (originZone != null && originZone.traversingBusRoutes.containsKey(destZoneID)) {",
        "explicit route cannot silently choose another line")
    sources["control"] = sources["control"][:route_match_start] + route_match + sources["control"][route_match_end:]
    sources["control"] = replace_once(sources["control"],
        "BusRequestMatch match = findBusRequestMatch(zoneIDOrigDestRouteNameNum.originZoneId, zoneIDOrigDestRouteNameNum.destinationZoneId);",
        "BusRequestMatch match = findBusRequestMatch(zoneIDOrigDestRouteNameNum.originZoneId, zoneIDOrigDestRouteNameNum.destinationZoneId, zoneIDOrigDestRouteNameNum.routeName);",
        "honor selected bus route at request creation")
    # Explicit native queue-timeout tombstones distinguish abandonment from
    # assignments, completed legs, and an unsupported/missing request query.
    taxi_timeout = 'SimulationEventJournal.record("cancellation", -1, gone, this.ID);'
    if sources["zone"].count(taxi_timeout) != 2:
        raise RuntimeError("Unsupported native taxi timeout layout")
    sources["zone"] = sources["zone"].replace(taxi_timeout, taxi_timeout +
        '\n\t\t\t\tmets_r.communication.TransitRequestTerminal.record(gone, "taxi", this.ID);')
    sources["zone"] = replace_once(sources["zone"], "\t\t\t\tRequest gone = requestInQueueForBus.poll();",
        '\t\t\t\tRequest gone = requestInQueueForBus.poll();\n\t\t\t\tmets_r.communication.TransitRequestTerminal.record(gone, "bus", this.ID);',
        "native bus queue timeout tombstone")
    sources["query"] = replace_once(sources["query"],
        '\t\trec.put("status", status);\n\t\trec.put("zoneId", zoneId);',
        '\t\trec.put("requestState", status);\n\t\trec.put("status", status);\n\t\trec.put("zoneId", zoneId);',
        "preserve live lifecycle state separately from API status")
    sources["query"] = replace_once(sources["query"],
        "\tprivate HashMap<String, Object> findRequestInfo(int requestId) {",
        "\tprivate HashMap<String, Object> findRequestInfo(int requestId) {\n"
        "\t\tHashMap<String, Object> terminal = TransitRequestTerminal.get(requestId);\n\t\tif (terminal != null) return terminal;",
        "query explicit abandonment before scanning live queues")
    # This demo injects demand via APIs. An empty built-in demand table must not
    # cause every zone pair to run mode-choice/routing work each refresh/hour.
    # Keep all clock/future-demand bookkeeping and external queues unchanged.
    sources["travel_demand"] = replace_once(sources["travel_demand"],
        "\tpublic double getPublicTravelDemand(int originID, int destID, int hour) {",
        "\tpublic boolean hasAnyPublicDemand() { return !this.publicTravelDemand.isEmpty(); }\n\n"
        "\tpublic double getPublicTravelDemand(int originID, int destID, int hour) {",
        "built-in public demand availability")
    sources["zone"] = replace_once(sources["zone"],
        "\t\tboolean updateFutureDemand = this.lastDemandUpdateHour != this.publicTripTimeIndex;\n\t\tthis.refreshModeSplitCacheIfNeeded();",
        "\t\tboolean updateFutureDemand = this.lastDemandUpdateHour != this.publicTripTimeIndex;\n"
        "\t\tif (ContextCreator.travel_demand != null && !ContextCreator.travel_demand.hasAnyPublicDemand()) return;\n"
        "\t\tthis.refreshModeSplitCacheIfNeeded();",
        "skip empty generated demand without touching injected passengers")
    sources["scheduler"] = replace_once(sources["scheduler"],
        "\tprivate void precomputeModeSplitCachesIfNeeded() {",
        "\tprivate void precomputeModeSplitCachesIfNeeded() {\n"
        "\t\tif (ContextCreator.travel_demand != null && !ContextCreator.travel_demand.hasAnyPublicDemand()) return;",
        "skip empty public-demand OD precomputation")
    road_step_start = sources["scheduler"].index("\tpublic void paraRoadStep() {")
    road_step_end = sources["scheduler"].index("\n\t/** Return the active-road metrics", road_step_start)
    road_step = sources["scheduler"][road_step_start:road_step_end]
    road_step = replace_once(road_step,
        "\t\tthis.activeRoadPartitionNanos += elapsed(partitionStart);\n\t\tfor (int i = 0; i < this.nPartitions; i++) {",
        "\t\tthis.activeRoadPartitionNanos += elapsed(partitionStart);\n\t\tboolean hasSteppableRoads = false;\n\t\tfor (int i = 0; i < this.nPartitions; i++) {",
        "empty road partition detection")
    road_step = replace_once(road_step,
        "\t\t\tthis.roadPart1Tasks[i].setRoads(roads);",
        "\t\t\thasSteppableRoads |= !roads.isEmpty();\n\t\t\tthis.roadPart1Tasks[i].setRoads(roads);",
        "queued admission roads remain steppable")
    for phase in (1, 2):
        road_step = replace_once(road_step,
            f"\t\t\tsubmitAndAwait(this.roadPart{phase}Tasks);",
            f"\t\t\tif (hasSteppableRoads) submitAndAwait(this.roadPart{phase}Tasks);",
            f"skip empty road phase {phase} worker barrier")
    sources["scheduler"] = sources["scheduler"][:road_step_start] + road_step + sources["scheduler"][road_step_end:]
    sources["query"] = replace_once(sources["query"],
        'jsonObj.putAll(ContextCreator.getCapabilities());\n\t\treturn jsonObj;',
        'jsonObj.putAll(ContextCreator.getCapabilities());\n'
        '\t\tjsonObj.put("taxiPassengerCapacity", true);\n'
        '\t\tjsonObj.put("taxiPassengerCapacityMax", 100);\n'
        '\t\tjsonObj.put("taxiLifecycleMetricsVersion", 1);\n'
        '\t\tjsonObj.put("taxiExternalIdleLaneVersion", 1);\n'
        '\t\tjsonObj.put("transitBusFutureScheduleVersion", 1);\n'
        '\t\tjsonObj.put("transitExternalDemandFastPathVersion", 1);\n'
        '\t\tjsonObj.put("transitEmptyRoadFastPathVersion", 1);\n'
        '\t\tjsonObj.put("transitZoneFieldMaskVersion", 1);\n'
        '\t\tjsonObj.put("transitIntermodalVersion", 1);\n\t\treturn jsonObj;', "capacity capability")
    sources["query"] = replace_once(sources["query"],
        'record2.put("dropoffPassengers", taxi.getDropoffPassengers());',
        'record2.put("dropoffPassengers", taxi.getDropoffPassengers());\n'
        '\t\t\t\t\trecord2.put("transitMetrics", taxi.getTransitMetrics());', "taxi lifecycle query")
    sources["query"] = replace_once(sources["query"],
        'record2.put("dropoffPassengers", bus.getDropoffPassengers());',
        'record2.put("dropoffPassengers", bus.getDropoffPassengers());\n'
        '\t\t\t\t\trecord2.put("transitMetrics", bus.getTransitMetrics());', "bus lifecycle query")
    sources = reactive_fleet_patch.patch_zone_endpoints(sources, replace_once)
    zone_query_start = sources["query"].index("\tpublic HashMap<String, Object> getZone(JSONObject jsonMsg) {")
    zone_query_end = sources["query"].index("\n\t// =============================================================", zone_query_start)
    zone_query = sources["query"][zone_query_start:zone_query_end]
    supported_zone_fields = sorted(set(re.findall(r'record2.put\("([^\"]+)"', zone_query)))
    zone_query = replace_once(zone_query,
        '\t\t\tArrayList<IDTransformQuery> requests = parseIDTransformQueries(jsonMsg.get("data"), "zoneId");',
        '\t\t\tjava.util.HashSet<String> selectedFields = null;\n'
        '\t\t\tif (jsonMsg.containsKey("fieldMask")) {\n'
        '\t\t\t\tCollection<String> fields = new Gson().fromJson(jsonMsg.get("fieldMask").toString(), new TypeToken<Collection<String>>() {}.getType());\n'
        '\t\t\t\tif (fields == null) throw new IllegalArgumentException("fieldMask must be a list");\n'
        '\t\t\t\tjava.util.HashSet<String> allowed = new java.util.HashSet<String>(java.util.Arrays.asList('
        + ','.join(json.dumps(field) for field in supported_zone_fields) + '));\n'
        '\t\t\t\tfor (String field : fields) if (!allowed.contains(field)) throw new IllegalArgumentException("Unknown zone field: " + field);\n'
        '\t\t\t\tselectedFields = new java.util.HashSet<String>(fields); selectedFields.add("zoneId"); selectedFields.add("status");\n'
        '\t\t\t}\n'
        '\t\t\tArrayList<IDTransformQuery> requests = parseIDTransformQueries(jsonMsg.get("data"), "zoneId");',
        "optional validated zone field mask")
    zone_query = replace_once(zone_query, "\t\t\t\t\tjsonData.add(record2);",
        "\t\t\t\t\tif (selectedFields != null) record2.keySet().retainAll(selectedFields);\n\t\t\t\t\tjsonData.add(record2);",
        "compact zone records without changing counter values or errors")
    zone_query = reactive_feasibility_patch.lazy_zone_fields(zone_query, replace_once)
    sources["query"] = sources["query"][:zone_query_start] + zone_query + sources["query"][zone_query_end:]
    # The native API otherwise performs two full 128k-road geodesic scans for
    # every added zone. Build fresh immutable indices only for this batch, so
    # road mutations elsewhere cannot leave a stale shared index behind.
    zone_start = sources["control"].index("private HashMap<String, Object> addZone(JSONObject jsonMsg)")
    zone_end = sources["control"].index("private HashMap<String, Object> addChargingStation(", zone_start)
    zone_method = sources["control"][zone_start:zone_end]
    zone_method = replace_once(zone_method,
        "boolean metaZonePresent = zoneContext.contains(0);",
        "boolean metaZonePresent = zoneContext.contains(0);\n"
        "\t\t\tTransitEndpointIndex departureIndex = new TransitEndpointIndex(ContextCreator.getRoadContext().getAll(), false, true);\n"
        "\t\t\tTransitEndpointIndex arrivalIndex = new TransitEndpointIndex(ContextCreator.getRoadContext().getAll(), true);",
        "batch endpoint index creation")
    zone_method = replace_once(zone_method, "nearestTaxiTripEndpointByFullScan(coord, false)",
                               "departureIndex.nearest(coord)", "indexed zone departure endpoint")
    zone_method = replace_once(zone_method, "nearestTaxiTripEndpointByFullScan(coord, true)",
                               "arrivalIndex.nearest(coord)", "indexed zone arrival endpoint")
    sources["control"] = sources["control"][:zone_start] + zone_method + sources["control"][zone_end:]
    sources = observed_bus_patch.patch_observed_bus(sources, replace_once)
    sources = parking_patch.patch_idle_parking(sources)
    sources = reactive_fleet_patch.patch_lifecycle(sources, replace_once)
    sources = reactive_feasibility_patch.patch(sources, replace_once)
    for name, relative in paths.items():
        target = destination / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(sources[name], encoding="utf-8")
    metric_source = destination / "mets_r/mobility/TransitTaxiMetrics.java"
    metric_source.write_text(METRICS_SOURCE, encoding="utf-8")
    endpoint_source = destination / "mets_r/communication/TransitEndpointIndex.java"
    endpoint_source.write_text(ENDPOINT_SOURCE, encoding="utf-8")
    bus_metric_source = destination / "mets_r/mobility/TransitBusMetrics.java"
    bus_metric_source.write_text(BUS_METRICS_SOURCE, encoding="utf-8")
    terminal_source = destination / "mets_r/communication/TransitRequestTerminal.java"
    terminal_source.write_text(TERMINAL_SOURCE, encoding="utf-8")
    observed_source = destination / "mets_r/mobility/TransitObservedBus.java"
    observed_source.write_text(observed_bus_patch.SOURCE, encoding="utf-8")
    return [*[destination / relative for relative in paths.values()], metric_source, endpoint_source, bus_metric_source, terminal_source, observed_source], {
        relative: digest(sim_dir / "src" / relative) for relative in paths.values()}


METRICS_SOURCE = r'''
package mets_r.mobility;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.Map;

/** Lifetime taxi-only metrics. Matched reservations are NOT on-board riders. */
public final class TransitTaxiMetrics {
    private final double stepSeconds;
    private final int createdTick;
    private int occupancyTick;
    private int onboardPassengers = 0;
    private double distanceMeters = 0;
    private double emptyDistanceMeters = 0;
    private double emptySeconds = 0;
    private final ArrayList<Map<String, Object>> pickups = new ArrayList<Map<String, Object>>();
    private final Map<Integer, Map<String, Object>> active = new LinkedHashMap<Integer, Map<String, Object>>();

    public TransitTaxiMetrics(int tick, double stepSeconds) {
        if (!Double.isFinite(stepSeconds) || stepSeconds <= 0) throw new IllegalArgumentException("stepSeconds");
        this.createdTick = tick;
        this.occupancyTick = tick;
        this.stepSeconds = stepSeconds;
    }

    public synchronized void move(double meters) {
        if (!Double.isFinite(meters) || meters < 0) throw new IllegalArgumentException("movement must be finite and nonnegative");
        this.distanceMeters += meters;
        if (this.onboardPassengers == 0) this.emptyDistanceMeters += meters;
    }

    private void advance(int tick) {
        if (tick < this.occupancyTick) throw new IllegalStateException("taxi metric clock moved backwards");
        if (this.onboardPassengers == 0) this.emptySeconds += (tick - this.occupancyTick) * this.stepSeconds;
        this.occupancyTick = tick;
    }

    public synchronized void pickup(int requestId, int passengers, int generatedTick, int tick) {
        if (passengers <= 0 || tick < generatedTick || this.active.containsKey(requestId))
            throw new IllegalArgumentException("invalid or duplicate pickup");
        advance(tick);
        Map<String, Object> sample = new LinkedHashMap<String, Object>();
        sample.put("requestId", requestId);
        sample.put("passengers", passengers);
        sample.put("generationTick", generatedTick);
        sample.put("pickupTick", tick);
        sample.put("waitingSeconds", (tick - generatedTick) * this.stepSeconds);
        sample.put("completionTick", null);
        this.pickups.add(sample);
        this.active.put(requestId, sample);
        this.onboardPassengers += passengers;
    }

    public synchronized void dropoff(int requestId, int tick) {
        Map<String, Object> sample = this.active.get(requestId);
        if (sample == null) throw new IllegalStateException("dropoff without native pickup");
        advance(tick);
        this.active.remove(requestId);
        this.onboardPassengers -= ((Number) sample.get("passengers")).intValue();
        sample.put("completionTick", tick);
    }

    public synchronized Map<String, Object> snapshot(int tick) {
        if (tick < this.occupancyTick) throw new IllegalStateException("taxi metric clock moved backwards");
        Map<String, Object> result = new LinkedHashMap<String, Object>();
        result.put("version", 1);
        result.put("createdTick", this.createdTick);
        result.put("snapshotTick", tick);
        result.put("stepSeconds", this.stepSeconds);
        result.put("distanceMeters", this.distanceMeters);
        result.put("emptyDistanceMeters", this.emptyDistanceMeters);
        result.put("emptySeconds", this.emptySeconds + (this.onboardPassengers == 0 ? (tick - this.occupancyTick) * this.stepSeconds : 0));
        result.put("onboardPassengers", this.onboardPassengers);
        ArrayList<Map<String, Object>> samples = new ArrayList<Map<String, Object>>();
        for (Map<String, Object> sample : this.pickups) samples.add(new LinkedHashMap<String, Object>(sample));
        result.put("pickupSamples", samples);
        return result;
    }
}
'''


BUS_METRICS_SOURCE = r'''
package mets_r.mobility;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.Map;

/** Native bus-leg events retained after alighting and route reassignment. */
public final class TransitBusMetrics {
    private final int createdTick;
    private final double stepSeconds;
    private int onboardPassengers = 0;
    private final ArrayList<Map<String, Object>> pickups = new ArrayList<Map<String, Object>>();
    private final Map<Integer, Map<String, Object>> active = new LinkedHashMap<Integer, Map<String, Object>>();
    public TransitBusMetrics(int tick, double stepSeconds) {
        if (!Double.isFinite(stepSeconds) || stepSeconds <= 0) throw new IllegalArgumentException("stepSeconds");
        this.createdTick = tick; this.stepSeconds = stepSeconds;
    }
    public synchronized void pickup(Request request, int routeID, String routeName, int tick) {
        this.pickup(request, routeID, routeName, tick, null);
    }
    public synchronized void pickup(Request request, int routeID, String routeName, int tick, String observedRunId) {
        if (request == null || request.getNumPeople() <= 0 || tick < request.generationTime
                || this.active.containsKey(request.getID())) throw new IllegalArgumentException("invalid or duplicate bus pickup");
        Map<String, Object> row = new LinkedHashMap<String, Object>();
        row.put("requestId", request.getID()); row.put("passengers", request.getNumPeople());
        row.put("generationTick", request.generationTime); row.put("pickupTick", tick);
        row.put("waitingSeconds", (tick - request.generationTime) * this.stepSeconds);
        row.put("completionTick", null); row.put("originZoneId", request.getOriginZone());
        row.put("destinationZoneId", request.getDestZone()); row.put("routeId", routeID); row.put("routeName", routeName);
        row.put("observedRunId", observedRunId);
        this.pickups.add(row); this.active.put(request.getID(), row); this.onboardPassengers += request.getNumPeople();
    }
    public synchronized void dropoff(int requestID, int tick) {
        Map<String, Object> row = this.active.get(requestID);
        if (row == null || tick < ((Number) row.get("pickupTick")).intValue())
            throw new IllegalStateException("bus dropoff without native pickup or clock reversal");
        row.put("completionTick", tick); this.active.remove(requestID);
        this.onboardPassengers -= ((Number) row.get("passengers")).intValue();
    }
    public synchronized Map<String, Object> snapshot(int tick) {
        Map<String, Object> result = new LinkedHashMap<String, Object>();
        result.put("version", 1); result.put("createdTick", this.createdTick); result.put("snapshotTick", tick);
        result.put("stepSeconds", this.stepSeconds); result.put("onboardPassengers", this.onboardPassengers);
        ArrayList<Map<String, Object>> copy = new ArrayList<Map<String, Object>>();
        for (Map<String, Object> row : this.pickups) copy.add(new LinkedHashMap<String, Object>(row));
        result.put("pickupSamples", copy); return result;
    }
}
'''


TERMINAL_SOURCE = r'''
package mets_r.communication;
import java.util.HashMap;
import mets_r.ContextCreator;
import mets_r.mobility.Request;

/** Run-scoped exact queue-timeout outcomes, available after live queues remove them. */
public final class TransitRequestTerminal {
    private static long epoch = Long.MIN_VALUE;
    private static final HashMap<Integer, HashMap<String, Object>> records = new HashMap<Integer, HashMap<String, Object>>();
    private static void checkEpoch() {
        long current = ContextCreator.getRunEpoch();
        if (current != epoch) { records.clear(); epoch = current; }
    }
    public static synchronized void record(Request request, String mode, int zoneID) {
        checkEpoch();
        HashMap<String, Object> row = new HashMap<String, Object>();
        row.put("requestId", request.getID()); row.put("status", "ok"); row.put("requestState", "abandoned");
        row.put("mode", mode); row.put("zoneId", zoneID); row.put("originZoneId", request.getOriginZone());
        row.put("destinationZoneId", request.getDestZone()); row.put("passengerCount", request.getNumPeople());
        row.put("generationTime", request.generationTime); row.put("maxWaitTicks", request.getMaxWaitingTime());
        row.put("currentWaitingTime", request.getCurrentWaitingTime());
        row.put("abandonmentTick", ContextCreator.getCurrentTick()); row.put("reason", "native_queue_wait_limit");
        records.put(request.getID(), row);
    }
    public static synchronized HashMap<String, Object> get(int requestID) {
        checkEpoch(); HashMap<String, Object> row = records.get(requestID);
        return row == null ? null : new HashMap<String, Object>(row);
    }
}
'''


ENDPOINT_SOURCE = r'''
package mets_r.communication;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.Comparator;
import java.util.function.ToDoubleBiFunction;
import com.vividsolutions.jts.geom.Coordinate;
import org.geotools.referencing.GeodeticCalculator;
import org.opengis.referencing.crs.CoordinateReferenceSystem;
import org.opengis.referencing.datum.Ellipsoid;
import mets_r.ContextCreator;
import mets_r.facility.Road;

/** Exact native endpoint nearest-neighbor search; fresh for one addZone batch.
 *
 * Keys are 3D spherical chords at a radius below the ellipsoid's minimum
 * principal curvature radius. Therefore every key-space chord (and every
 * kd-tree axis separation) is a LOWER bound on native ellipsoidal geodesic
 * distance, which is itself no greater than native altitude-aware distance.
 * Bounds only prune impossible winners. Final candidates use the unchanged
 * CityContext.getDistance and exact native road-ID tie breaker.
 */
public final class TransitEndpointIndex {
    private final Node root;
    private final double radius;
    private final ToDoubleBiFunction<Coordinate, Coordinate> distance;

    public TransitEndpointIndex(Iterable<Road> roads, boolean destination) {
        this(roads, destination, ContextCreator.getLaneGeography().getCRS(),
             (a, b) -> ContextCreator.getCityContext().getDistance(a, b));
    }

    /** Dynamic taxi pickup roads must admit both the arriving empty trip and the occupied departure. */
    public TransitEndpointIndex(Iterable<Road> roads, boolean destination, boolean taxiPickup) {
        this(roads, destination, ContextCreator.getLaneGeography().getCRS(),
             (a, b) -> ContextCreator.getCityContext().getDistance(a, b), taxiPickup);
    }

    public static boolean isTaxiPickupRoad(Road road) {
        return road != null && road.canBeTripOrigin() && road.canBeTripDestination()
            && mets_r.mobility.Vehicle.transitSpawnIneligibility(road,
                mets_r.GlobalVariables.DEFAULT_VEHICLE_LENGTH, mets_r.facility.LaneAccessControl.TAXI) == null;
    }

    TransitEndpointIndex(Iterable<Road> roads, boolean destination,
                         CoordinateReferenceSystem crs,
                         ToDoubleBiFunction<Coordinate, Coordinate> distance) {
        this(roads, destination, crs, distance, false);
    }

    TransitEndpointIndex(Iterable<Road> roads, boolean destination,
                         CoordinateReferenceSystem crs,
                         ToDoubleBiFunction<Coordinate, Coordinate> distance, boolean taxiPickup) {
        Ellipsoid ellipsoid = new GeodeticCalculator(crs).getEllipsoid();
        double a = ellipsoid.getSemiMajorAxis(), b = ellipsoid.getSemiMinorAxis();
        this.radius = 0.999999 * Math.min(a, b) * Math.min(a, b) / Math.max(a, b);
        if (!Double.isFinite(this.radius) || this.radius <= 0)
            throw new IllegalArgumentException("Invalid geodesic ellipsoid");
        this.distance = distance;
        ArrayList<Entry> entries = new ArrayList<Entry>();
        for (Road road : roads) {
            if ((destination ? !road.canBeTripDestination() : !road.canBeTripOrigin())
                    || road.firstLane() == null) continue;
            if (!destination && taxiPickup && !isTaxiPickupRoad(road)) continue;
            Coordinate endpoint = destination ? road.getEndCoord() : road.getStartCoord();
            entries.add(new Entry(road, endpoint, key(endpoint)));
        }
        this.root = build(entries.toArray(new Entry[entries.size()]), 0, entries.size(), 0);
    }

    private double[] key(Coordinate point) {
        double longitude = Math.toRadians(point.x), latitude = Math.toRadians(point.y);
        double cosine = Math.cos(latitude);
        return new double[]{this.radius * cosine * Math.cos(longitude),
                            this.radius * cosine * Math.sin(longitude),
                            this.radius * Math.sin(latitude)};
    }

    private static Node build(Entry[] entries, int start, int end, int depth) {
        if (start == end) return null;
        final int axis = depth % 3;
        Arrays.sort(entries, start, end, new Comparator<Entry>() {
            public int compare(Entry left, Entry right) {
                int result = Double.compare(left.key[axis], right.key[axis]);
                return result != 0 ? result : Integer.compare(left.road.getID(), right.road.getID());
            }
        });
        int middle = (start + end) >>> 1;
        return new Node(entries[middle], axis, build(entries, start, middle, depth + 1),
                        build(entries, middle + 1, end, depth + 1));
    }

    public Road nearest(Coordinate point) {
        if (point == null || this.root == null) return null;
        Best best = new Best();
        search(this.root, point, key(point), best);
        return best.road;
    }

    private void search(Node node, Coordinate point, double[] query, Best best) {
        if (node == null) return;
        double candidate = this.distance.applyAsDouble(point, node.entry.endpoint);
        if (candidate < best.distance || (candidate == best.distance && best.road != null
                && node.entry.road.getID() < best.road.getID())) {
            best.distance = candidate;
            best.road = node.entry.road;
        }
        double separation = query[node.axis] - node.entry.key[node.axis];
        search(separation < 0 ? node.left : node.right, point, query, best);
        // One micrometre tolerance absorbs key-space floating-point rounding;
        // equality MUST visit both branches for deterministic native ID ties.
        if (Math.abs(separation) <= best.distance + 1e-6)
            search(separation < 0 ? node.right : node.left, point, query, best);
    }

    private static final class Entry {
        final Road road;
        final Coordinate endpoint;
        final double[] key;
        Entry(Road road, Coordinate endpoint, double[] key) {
            this.road = road; this.endpoint = endpoint; this.key = key;
        }
    }
    private static final class Node {
        final Entry entry;
        final int axis;
        final Node left, right;
        Node(Entry entry, int axis, Node left, Node right) {
            this.entry = entry; this.axis = axis; this.left = left; this.right = right;
        }
    }
    private static final class Best {
        Road road = null;
        double distance = Double.MAX_VALUE;
    }
}
'''


PROBE = r'''
package mets_r.communication;
import com.google.gson.Gson;
import java.lang.reflect.Field;
import java.lang.reflect.Method;
import java.util.List;
import java.util.Map;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.Random;
import java.util.HashMap;
import java.util.LinkedList;
import java.lang.reflect.Proxy;
import java.util.concurrent.atomic.AtomicInteger;
import java.util.concurrent.ConcurrentHashMap;
import com.vividsolutions.jts.geom.Coordinate;
import org.geotools.referencing.GeodeticCalculator;
import org.geotools.referencing.crs.DefaultGeographicCRS;
import org.json.simple.JSONObject;
import mets_r.GlobalVariables;
import mets_r.ContextCreator;
import mets_r.mobility.ElectricTaxi;
import mets_r.mobility.ElectricBus;
import mets_r.mobility.Vehicle;
import mets_r.mobility.VehicleContext;
import mets_r.mobility.Request;
import mets_r.mobility.TransitTaxiMetrics;
import mets_r.mobility.TransitBusMetrics;
import mets_r.data.input.TravelDemand;
import mets_r.ThreadedScheduler;
import mets_r.MetisPartition;
import java.util.concurrent.Phaser;
import java.util.TreeMap;
import mets_r.facility.CityContext;
import mets_r.facility.Road;
import mets_r.facility.Lane;
import mets_r.facility.RoadContext;
import mets_r.facility.Zone;
import mets_r.facility.ZoneContext;
import mets_r.data.input.BusSchedule;
import repast.simphony.context.Context;
import repast.simphony.engine.environment.RunEnvironment;
import repast.simphony.engine.schedule.Schedule;
import repast.simphony.essentials.RepastEssentials;
import sun.misc.Unsafe;

public class TransitCapacityProbe {
    static void check(boolean condition, String label) {
        if (!condition) throw new AssertionError(label);
    }
    static Road road(int id, Coordinate start, Coordinate end, boolean lane) {
        Road road = new Road(id);
        road.setCoords(new Coordinate[]{start, end});
        if (lane) road.addLane(new Lane(id));
        return road;
    }
    static void field(Object target, String name, Object value) throws Exception {
        Class<?> owner = target.getClass();
        while (owner != null) {
            try { Field f = owner.getDeclaredField(name); f.setAccessible(true); f.set(target, value); return; }
            catch (NoSuchFieldException missing) { owner = owner.getSuperclass(); }
        }
        throw new NoSuchFieldException(name);
    }
    // The fixtures supply only context lookup/registries; taxi idle, native
    // lane unlinking, native departure/recovery and Road queues are REAL code.
    public static class ProbeRoadContext extends RoadContext {
        Map<Integer, Road> roads = new HashMap<>();
        Map<Integer, Road> entering = new HashMap<>();
        int refreshCalls = 0;
        @Override public void refreshActiveRoadPartitions(List<? extends java.util.Collection<Road>> partitions) { this.refreshCalls++; }
        @Override public Road get(int id) { return roads.get(id); }
        @Override public void markRoadActive(Road road) {}
        @Override public void markPhysicalTopologyChanged(Road road) {}
        @Override public void markTravelTimeEstimatorRelevant(Road road) {}
        @Override public long markRoutingMetricChanged(Road road) { return 0; }
        @Override public boolean hasEnteringVehicleRegistration(Vehicle v) { return entering.containsKey(v.getID()); }
        @Override public boolean isOnlyEnteringVehicleRegistered(Road r, Vehicle v) { return entering.get(v.getID()) == r; }
        @Override public boolean isEnteringVehicleRegistered(Road r, Vehicle v) { return entering.get(v.getID()) == r; }
        @Override public void registerEnteringVehicle(Road r, Vehicle v) { entering.put(v.getID(), r); }
        @Override public void unregisterEnteringVehicle(Road r, Vehicle v) { entering.remove(v.getID(), r); }
        @Override public void removeVehicleFromEnteringQueues(Vehicle v) {
            Road r = entering.remove(v.getID()); if (r != null) r.removeVehicleFromEnteringQueue(v);
        }
    }
    public static class ProbeVehicleContext extends VehicleContext {
        int globalTransfers = 0;
        ProbeVehicleContext() { super(true); }
        @Override public synchronized void removeAvailableTaxiFromAllZones(ElectricTaxi taxi) {}
        @Override public synchronized void removeRelocationTaxiFromAllZones(ElectricTaxi taxi) {}
        @Override public synchronized void addAvailableTaxi(ElectricTaxi taxi, int zone) {}
        @Override public void executeGlobalTransfers() { this.globalTransfers++; }
    }
    public static class ProbePartitioner extends MetisPartition {
        ArrayList<ArrayList<Road>> partitions = new ArrayList<>();
        ProbePartitioner() { super(1); }
        @Override public synchronized ArrayList<ArrayList<Road>> getActiveRoadPartitions(RoadContext roads, int tick) { return this.partitions; }
    }
    public static class ProbeSteppableRoad extends Road {
        int part1 = 0, part2 = 0;
        ProbeSteppableRoad(int id) { super(id); }
        @Override public void stepPart1() { this.part1++; }
        @Override public void stepPart2() { this.part2++; }
    }
    public static class ProbeZoneContext extends ZoneContext {
        Map<Integer,Zone> zones;
        @Override public Zone get(int id) { return this.zones == null ? null : this.zones.get(id); }
    }
    static ElectricTaxi idleFixture(Unsafe unsafe, int id, int capacity, Road road, double remaining) throws Exception {
        ElectricTaxi taxi = (ElectricTaxi) unsafe.allocateInstance(ElectricTaxi.class);
        taxi.setID(id); taxi.setPassengerCapacity(capacity); taxi.setDistance(remaining);
        field(taxi, "length", 4.5); field(taxi, "currentCoord_", new Coordinate(100 - remaining, 0, 0));
        field(taxi, "previousEpochCoord", new Coordinate(100 - remaining, 0, 0));
        field(taxi, "activityPlan", new ArrayList<>());
        field(taxi, "coordMap", new LinkedList<Coordinate>());
        field(taxi, "toBoardRequests", new LinkedList<Request>());
        field(taxi, "onBoardRequests", new LinkedList<Request>());
        field(taxi, "futureRoutingRoad", new ArrayList<Road>());
        field(taxi, "departurableExcursionStartTick", -1);
        field(taxi, "lastDeparturableRoadExitTick", -1);
        field(taxi, "recoveryReadyTick", -1);
        field(taxi, "currentParkingRoad", -1);
        field(taxi, "road", road); field(taxi, "onRoad", true);
        field(taxi, "transitMetrics", new TransitTaxiMetrics(120, 0.5));
        field(taxi, "batteryLevel", 20.0);
        taxi.insertToLane(road.firstLane());
        return taxi;
    }
    static void verifyIdleLane(Unsafe unsafe) throws Exception {
        ProbeRoadContext roads = (ProbeRoadContext) unsafe.allocateInstance(ProbeRoadContext.class);
        roads.roads = new HashMap<>(); roads.entering = new HashMap<>();
        ProbeVehicleContext vehicles = (ProbeVehicleContext) unsafe.allocateInstance(ProbeVehicleContext.class);
        Field context = ContextCreator.class.getDeclaredField("mainContext"); context.setAccessible(true);
        Object previous = context.get(null);
        context.set(null, Proxy.newProxyInstance(Context.class.getClassLoader(), new Class[]{Context.class},
            (proxy, method, args) -> method.getName().equals("findContext")
                ? ("RoadContext".equals(args[0]) ? roads : "VehicleContext".equals(args[0]) ? vehicles : null) : null));
        try {
            for (int capacity : new int[]{6, 4}) {
                Road road = road(9000 + capacity, new Coordinate(0, 0, 0), new Coordinate(100, 0, 0), true);
                road.setLength(100); road.firstLane().setCoords(road.getCoords()); road.firstLane().setLength(100);
                roads.roads.put(road.getID(), road);
                road.firstLane().setRoad(road.getID());
                road.firstLane().addDownStreamLane(road.firstLane().getID());
                check(road.canBeTripOrigin() && road.firstLane().getRoad() == road
                      && road.firstLane().isDepartureGeometryUsable() && road.firstLane().getLength() >= 10,
                      "fixture road origin=" + road.canBeTripOrigin() + " owner=" + (road.firstLane().getRoad() == road)
                      + " usable=" + road.firstLane().isDepartureGeometryUsable() + " length=" + road.firstLane().getLength());
                ElectricTaxi idle = idleFixture(unsafe, 8000 + capacity, capacity, road, 0);
                ElectricTaxi follower = idleFixture(unsafe, 8100 + capacity, 6, road, 5.5);
                road.firstVehicle(idle); road.lastVehicle(follower); road.changeNumberOfVehicles(2);
                idle.macroTrailing(follower); follower.macroLeading(idle);
                check(follower.vehicleAhead() == idle, "fixture reproduces endpoint obstruction");
                Zone zone = (Zone) unsafe.allocateInstance(Zone.class); field(zone, "ID", 3000 + capacity);
                Coordinate pose = idle.getCurrentCoord();
                idle.reachDestButNotLeave();
                idle.becomeAvailableForExternalControl(zone);
                idle.becomeAvailableForExternalControl(zone); // repeated observations cannot double-unlink
                check(idle.getCurrentCoord().equals3D(pose), "idle transition preserves exact endpoint pose");
                check(idle.getRoad() == road && road.getVehicleNum() == 2, "idle preserves road anchor and macro membership");
                check(idle.getState() == Vehicle.NONE_OF_THE_ABOVE, "idle remains externally dispatchable");
                check(Double.valueOf(0).equals(idle.getTransitMetrics().get("distanceMeters")), "parking adds no invented movement");
                check(idle.getBatteryLevel() == 20.0, "parking does not consume or reset battery");
                if (capacity == 4) {
                    check(idle.getLane() == road.firstLane() && follower.vehicleAhead() == idle,
                          "ordinary four-seat path is unchanged");
                    check(road.firstLane().nVehicles() == 2, "ordinary lane membership unchanged");
                    continue;
                }
                check(idle.getLane() == null && follower.vehicleAhead() == null, "six-seat idle no longer blocks follower");
                check(road.firstLane().firstVehicle() == follower && road.firstLane().lastVehicle() == follower,
                      "lane head and tail repaired");
                check(road.firstLane().nVehicles() == 1 && follower.leading() == null, "lane count and follower repaired");
                // Both native dispatch and relocation use departure(); preserve
                // the existing delayed recovery, not a new teleport shortcut.
                idle.relocation(zone.getID(), road.getID());
                check(!idle.isOnRoad() && idle.hasPendingRecovery(), "native relocation queues delayed recovery");
                check(roads.entering.get(idle.getID()) == road, "native recovery has one owning road");
                check(road.getVehicleNum() == 1 && road.firstLane().nVehicles() == 1,
                      "departure removes only idle macro anchor, never follower lane membership");
                idle.departure();
                check(roads.entering.size() == 1 && road.getVehicleNum() == 1,
                      "repeated pending departure is idempotent");
                check(Double.valueOf(0).equals(idle.getTransitMetrics().get("distanceMeters")), "queued resume adds no fabricated mileage");
            }
        } finally { context.set(null, previous); }
        System.out.println("TRANSIT_IDLE_LANE_VERIFIED=1");
    }
    static ElectricBus busFixture(Unsafe unsafe, int id, int zone, Road road, String creationRoute) throws Exception {
        ElectricBus bus = (ElectricBus) unsafe.allocateInstance(ElectricBus.class);
        bus.setID(id);
        field(bus, "vehicleClass", Vehicle.EBUS);
        field(bus, "length", 12.0);
        field(bus, "activityPlan", new ArrayList<>());
        field(bus, "coordMap", new LinkedList<Coordinate>());
        field(bus, "futureRoutingRoad", new ArrayList<Road>());
        field(bus, "departurableExcursionStartTick", -1);
        field(bus, "lastDeparturableRoadExitTick", -1);
        field(bus, "recoveryReadyTick", -1);
        field(bus, "currentParkingRoad", -1);
        field(bus, "currentCoord_", new Coordinate(road.getStartCoord()));
        field(bus, "previousEpochCoord", new Coordinate(road.getStartCoord()));
        field(bus, "stopZones", new ArrayList<Integer>(Arrays.asList(zone)));
        bus.updateSchedule(null);
        field(bus, "routeID", 900);
        field(bus, "nextStop", 1); // arrival at the end of the one-stop holding route
        field(bus, "batteryLevel", 100.0);
        field(bus, "lowerBatteryRechargeLevel_", 10.0);
        field(bus, "higherBatteryRechargeLevel_", 20.0);
        bus.initializePlan(zone, road.getID(), ContextCreator.getCurrentTick());
        bus.markTransitHoldingRoute(creationRoute);
        return bus;
    }
    static void verifyFutureBusSchedule(Unsafe unsafe) throws Exception {
        ProbeRoadContext roads = (ProbeRoadContext) unsafe.allocateInstance(ProbeRoadContext.class);
        roads.roads = new HashMap<>(); roads.entering = new HashMap<>();
        ProbeZoneContext zones = (ProbeZoneContext) unsafe.allocateInstance(ProbeZoneContext.class);
        Field context = ContextCreator.class.getDeclaredField("mainContext"); context.setAccessible(true);
        Object previous = context.get(null);
        BusSchedule previousSchedules = ContextCreator.bus_schedule;
        int previousInitTick = ContextCreator.initTick;
        context.set(null, Proxy.newProxyInstance(Context.class.getClassLoader(), new Class[]{Context.class},
            (proxy, method, args) -> method.getName().equals("findContext")
                ? ("RoadContext".equals(args[0]) ? roads : "ZoneContext".equals(args[0]) ? zones : null) : null));
        try {
            Road road = road(9700, new Coordinate(0, 0, 0), new Coordinate(100, 0, 0), true);
            road.setLength(100); road.firstLane().setCoords(road.getCoords()); road.firstLane().setLength(100);
            roads.roads.put(road.getID(), road);
            road.firstLane().setRoad(road.getID()); road.firstLane().addDownStreamLane(road.firstLane().getID());
            int zone = 970, route = 971;
            ArrayList<Integer> stopZones = new ArrayList<>(Arrays.asList(zone, zone + 1, zone));
            ArrayList<Road> stopRoads = new ArrayList<>(Arrays.asList(road, road, road));
            BusSchedule schedules = (BusSchedule) unsafe.allocateInstance(BusSchedule.class);
            field(schedules, "routeIDs", new ArrayList<Integer>(Arrays.asList(route)));
            HashMap<Integer, ArrayList<Integer>> byZone = new HashMap<>(); byZone.put(route, stopZones);
            HashMap<Integer, ArrayList<Road>> byRoad = new HashMap<>(); byRoad.put(route, stopRoads);
            field(schedules, "toVisitZones", byZone); field(schedules, "toVisitRoads", byRoad);
            field(schedules, "scheduledPaths", new HashMap<>());
            field(schedules, "pendingSchedules", new ConcurrentHashMap<>());
            field(schedules, "ongoingSchedules", new ConcurrentHashMap<>());
            ContextCreator.bus_schedule = schedules;
            int now = ContextCreator.getCurrentTick();
            int first = now + (int) Math.ceil(7200 / GlobalVariables.SIMULATION_STEP_SIZE);
            int second = first + (int) Math.ceil(172800 / GlobalVariables.SIMULATION_STEP_SIZE);
            check(schedules.insertBusRun(route, new ArrayList<>(Arrays.asList(first, first + 10, first + 20))), "first native bus run inserted");
            check(schedules.insertBusRun(route, new ArrayList<>(Arrays.asList(second, second + 10, second + 20))), "second native bus run inserted");
            ElectricBus ordinary = busFixture(unsafe, 9701, zone, road, "ordinary-route");
            schedules.popSchedule(zone, ordinary);
            check(!ordinary.acceptsFutureTransitSchedule() && ordinary.getRouteID() == -1,
                  "ordinary bus keeps original ten-minute assignment window");
            ElectricBus transit = busFixture(unsafe, 9702, zone, road, "__transit_start__probe");
            Coordinate pose = new Coordinate(transit.getCurrentCoord());
            transit.reachDest(); // real arrival -> popSchedule -> timetable -> native departure queue
            check(transit.getRouteID() == route && transit.acceptsFutureTransitSchedule(), "marked bus reserves far-future run and keeps marker");
            check(transit.getDepartureTimes().equals(Arrays.asList(first, first + 10, first + 20)), "all per-stop timetable ticks preserved");
            check(transit.getDepTime() == first && transit.getEarliestEntryTick() == first,
                  "native entry cannot precede first timetable tick");
            check(transit.isNonDrivingBusActivity() && !transit.isOnRoad() && roads.entering.get(transit.getID()) == road,
                  "future run waits off-road as a queued same-zone activity");
            ContextCreator.initTick = (int) RepastEssentials.GetTickCount() - (first - 1);
            road.stepPart1();
            check(!transit.isOnRoad() && transit.getNextStop() == 0 && road.getVehicleNum() == 0,
                  "real native road scheduler does not start bus before timetable");
            check(transit.getCurrentCoord().equals3D(pose) && transit.getBatteryLevel() == 100.0,
                  "future layover adds no movement or battery use");
            ContextCreator.initTick = (int) RepastEssentials.GetTickCount() - first;
            road.stepPart1();
            check(transit.getNextStop() == 1 && transit.getState() == Vehicle.BUS_TRIP,
                  "real native scheduler wakes bus at first timetable activity");
            check(transit.getDestID() == zone + 1 && transit.getDepTime() >= first
                  && !transit.isNonDrivingBusActivity() && roads.entering.get(transit.getID()) == road,
                  "scheduled start queues the real trip to the next stop");
            // Simulate a later return to the origin after the first route. The
            // real arrival must reserve the next run even across a two-day gap.
            roads.removeVehicleFromEnteringQueues(transit);
            ContextCreator.initTick = (int) RepastEssentials.GetTickCount() - (first + 1000);
            field(transit, "nextStop", stopZones.size());
            transit.setOriginID(zone); transit.setDestID(zone);
            transit.reachDest();
            check(transit.getRouteID() == route && transit.getDepTime() == second
                  && transit.getEarliestEntryTick() == second, "next run after long layover retains exact departure");
            check(!transit.isOnRoad() && roads.entering.size() == 1, "long layover remains one native queued departure");
            ElectricBus empty = busFixture(unsafe, 9703, zone, road, "__transit_start__empty");
            schedules.popSchedule(zone, empty);
            check(empty.getRouteID() == -1 && empty.getState() == Vehicle.PARKING, "empty schedule still parks marked bus");
            int near = ContextCreator.getCurrentTick() + (int) Math.floor(500 / GlobalVariables.SIMULATION_STEP_SIZE);
            check(schedules.insertBusRun(route, new ArrayList<>(Arrays.asList(near, near + 10, near + 20))), "near-future ordinary run inserted");
            schedules.popSchedule(zone, ordinary);
            check(ordinary.getRouteID() == route && ordinary.getDepartureTimes().get(0) == near,
                  "ordinary bus still accepts run inside original window");
        } finally {
            context.set(null, previous); ContextCreator.bus_schedule = previousSchedules; ContextCreator.initTick = previousInitTick;
        }
        System.out.println("TRANSIT_BUS_FUTURE_SCHEDULE_VERIFIED=1");
    }
    static void verifyIntermodal(Unsafe unsafe) throws Exception {
        Field context = ContextCreator.class.getDeclaredField("mainContext"); context.setAccessible(true);
        Object previous = context.get(null);
        BusSchedule previousSchedules = ContextCreator.bus_schedule;
        int previousInitTick = ContextCreator.initTick;
        ProbeZoneContext zones = (ProbeZoneContext) unsafe.allocateInstance(ProbeZoneContext.class);
        context.set(null, Proxy.newProxyInstance(Context.class.getClassLoader(), new Class[]{Context.class},
            (proxy, method, args) -> method.getName().equals("findContext") && "ZoneContext".equals(args[0]) ? zones : null));
        try {
            BusSchedule schedules = (BusSchedule) unsafe.allocateInstance(BusSchedule.class);
            int routeA = 981, routeB = 982, origin = 9810, destination = 9811;
            ArrayList<Integer> stops = new ArrayList<>(Arrays.asList(origin, destination, origin + 2));
            field(schedules, "routeIDs", new ArrayList<>(Arrays.asList(routeA, routeB)));
            HashMap<String, Integer> routeIDs = new HashMap<>(); routeIDs.put("line-a", routeA); routeIDs.put("line-b", routeB);
            HashMap<Integer, String> names = new HashMap<>(); names.put(routeA, "line-a"); names.put(routeB, "line-b");
            field(schedules, "routeName2RouteID", routeIDs); field(schedules, "routeID2RouteName", names);
            HashMap<Integer, ArrayList<Integer>> stopMap = new HashMap<>(); stopMap.put(routeA, stops); stopMap.put(routeB, stops);
            Road road = road(98100, new Coordinate(0,0,0), new Coordinate(100,0,0), true);
            HashMap<Integer, ArrayList<Road>> roadMap = new HashMap<>();
            roadMap.put(routeA, new ArrayList<>(Arrays.asList(road,road,road))); roadMap.put(routeB, new ArrayList<>(Arrays.asList(road,road,road)));
            field(schedules, "toVisitZones", stopMap); field(schedules, "toVisitRoads", roadMap);
            ContextCreator.bus_schedule = schedules;
            Method match = ControlMessageHandler.class.getDeclaredMethod("findBusRequestMatch", int.class, int.class, String.class);
            match.setAccessible(true);
            Object chosen = match.invoke(null, origin, destination, "line-b");
            Field chosenRoute = chosen.getClass().getDeclaredField("routeID"); chosenRoute.setAccessible(true);
            check(chosenRoute.getInt(chosen) == routeB, "selected shared-stop bus route retained");
            check(match.invoke(null, origin, destination, "missing") == null, "unknown route does not fall back");
            check(match.invoke(null, destination, origin, "line-b") == null, "reverse stop order rejected");
            check(chosenRoute.getInt(match.invoke(null, origin, destination, null)) == routeA, "legacy unspecified route behavior retained");
            MessageClass.OriginDestNumMaxW payload = new Gson().fromJson("{\"routeName\":\"line-b\"}", MessageClass.OriginDestNumMaxW.class);
            check("line-b".equals(payload.routeName), "explicit route JSON parsed");
            ElectricBus bus = (ElectricBus) unsafe.allocateInstance(ElectricBus.class);
            bus.setID(98100); field(bus,"routeID",routeB); field(bus,"numSeat",40); field(bus,"stopZones",stops);
            HashMap<Integer,Integer> reverse = new HashMap<>(); reverse.put(origin,0); reverse.put(destination,1);
            field(bus,"zoneStops",reverse);
            ArrayList<java.util.Queue<Request>> aboard = new ArrayList<>();
            aboard.add(new LinkedList<>()); aboard.add(new LinkedList<>()); aboard.add(new LinkedList<>());
            field(bus,"onBoardRequests",aboard);
            field(bus,"transitMetrics",new TransitBusMetrics(80,0.5));
            Request request = (Request) unsafe.allocateInstance(Request.class);
            request.setID(98200); request.setOrigin(origin); request.setDestination(destination); request.generationTime=90;
            field(request,"numPeople",3); field(request,"activityPlan",new LinkedList<>());
            ContextCreator.initTick=(int)RepastEssentials.GetTickCount()-100;
            bus.pickUpPassenger(request);
            Map live = bus.getTransitMetrics();
            Map liveRow=(Map)((List)live.get("pickupSamples")).get(0);
            check(Integer.valueOf(3).equals(live.get("onboardPassengers")),"actual bus pickup changes journal occupancy");
            check(Integer.valueOf(100).equals(liveRow.get("pickupTick")) && liveRow.get("completionTick")==null,"bus onboard leg has exact pickup and no completion");
            check(Double.valueOf(5).equals(liveRow.get("waitingSeconds")),"bus wait uses native generation and pickup ticks");
            check("line-b".equals(liveRow.get("routeName")) && Integer.valueOf(destination).equals(liveRow.get("destinationZoneId")),"bus leg retains route and endpoint");
            ContextCreator.initTick=(int)RepastEssentials.GetTickCount()-140;
            bus.dropOffPassenger(1);
            Map done=bus.getTransitMetrics(); Map doneRow=(Map)((List)done.get("pickupSamples")).get(0);
            check(Integer.valueOf(140).equals(doneRow.get("completionTick")) && Integer.valueOf(0).equals(done.get("onboardPassengers")),"actual bus alighting records completion");
            check(liveRow.get("completionTick")==null,"published bus snapshots do not mutate");
            field(bus,"routeID",routeA);
            check("line-b".equals(((Map)((List)bus.getTransitMetrics().get("pickupSamples")).get(0)).get("routeName")),"route reassignment preserves prior leg evidence");
            // Exercise the real native timeout path, not just a fabricated outcome.
            Request abandoned=(Request)unsafe.allocateInstance(Request.class);
            abandoned.setID(98201); abandoned.setOrigin(origin); abandoned.setDestination(destination);
            abandoned.generationTime=90; abandoned.setMaxWaitingTime(1); field(abandoned,"numPeople",2);
            Zone zone=(Zone)unsafe.allocateInstance(Zone.class); field(zone,"ID",origin);
            LinkedList<Request> pending=new LinkedList<>(); pending.add(abandoned); field(zone,"requestInQueueForBus",pending);
            Method wait=Zone.class.getDeclaredMethod("passengerWaitBus"); wait.setAccessible(true); wait.invoke(zone);
            check(pending.isEmpty(),"native bus timeout removes pending request");
            Map terminal=TransitRequestTerminal.get(98201);
            check("abandoned".equals(terminal.get("requestState")) && Integer.valueOf(140).equals(terminal.get("abandonmentTick")),"native timeout has exact durable tombstone");
            QueryMessageHandler query=(QueryMessageHandler)unsafe.allocateInstance(QueryMessageHandler.class);
            JSONObject requestQuery=new JSONObject(); requestQuery.put("data","[98201]");
            Map answer=query.getRequest(requestQuery); Map outcome=(Map)((List)answer.get("data")).get(0);
            check("ok".equals(outcome.get("status")) && "abandoned".equals(outcome.get("requestState")),"request API returns explicit terminal state");
            terminal.put("requestState","changed");
            check("abandoned".equals(TransitRequestTerminal.get(98201).get("requestState")),"terminal snapshots are detached");
        } finally {
            context.set(null,previous); ContextCreator.bus_schedule=previousSchedules; ContextCreator.initTick=previousInitTick;
        }
        System.out.println("TRANSIT_INTERMODAL_VERIFIED=1");
    }
    static void verifyExternalDemandFastPath(Unsafe unsafe) throws Exception {
        TravelDemand previous=ContextCreator.travel_demand;
        try {
            TravelDemand demand=(TravelDemand)unsafe.allocateInstance(TravelDemand.class);
            TreeMap<Integer,TreeMap<Integer,ArrayList<Double>>> table=new TreeMap<>(); field(demand,"publicTravelDemand",table);
            check(!demand.hasAnyPublicDemand(),"empty built-in demand recognized"); ContextCreator.travel_demand=demand;
            Zone zone=(Zone)unsafe.allocateInstance(Zone.class); field(zone,"lastDemandUpdateHour",-1); field(zone,"futureDemand",99.0);
            Method generate=Zone.class.getDeclaredMethod("generatePassenger"); generate.setAccessible(true); generate.invoke(zone);
            check(zone.getFutureDemand()==0.0 && zone.getPublicTripTimeIndex()>=0,"empty generated demand preserves clock and future-demand reset");
            ThreadedScheduler scheduler=(ThreadedScheduler)unsafe.allocateInstance(ThreadedScheduler.class);
            Method precompute=ThreadedScheduler.class.getDeclaredMethod("precomputeModeSplitCachesIfNeeded"); precompute.setAccessible(true);
            precompute.invoke(scheduler); // no partitioner/context is needed for empty demand
            TreeMap<Integer,ArrayList<Double>> destinations=new TreeMap<>(); destinations.put(2,new ArrayList<>(Arrays.asList(0.0,1.0))); table.put(1,destinations);
            check(demand.hasAnyPublicDemand() && demand.getPublicTravelDemand(1,2,1)==1.0,"nonempty native demand remains available without filtering zero current hours");
        } finally { ContextCreator.travel_demand=previous; }
        System.out.println("TRANSIT_EXTERNAL_DEMAND_FAST_PATH_VERIFIED=1");
    }
    static void verifyEmptyRoadFastPath(Unsafe unsafe) throws Exception {
        Field context=ContextCreator.class.getDeclaredField("mainContext"); context.setAccessible(true);
        Object previous=context.get(null); MetisPartition previousPartitioner=ContextCreator.partitioner;
        int previousInitTick=ContextCreator.initTick;
        boolean active=GlobalVariables.ACTIVE_ROAD_STEPPING, aggregate=GlobalVariables.ENABLE_AGGREGATE_WRITE;
        boolean display=GlobalVariables.ENABLE_METRICS_DISPLAY, collision=GlobalVariables.ENABLE_INTERSECTION_SWEPT_COLLISION_CHECK;
        ThreadedScheduler scheduler=null;
        try {
            GlobalVariables.ACTIVE_ROAD_STEPPING=true; GlobalVariables.ENABLE_AGGREGATE_WRITE=false;
            GlobalVariables.ENABLE_METRICS_DISPLAY=false; GlobalVariables.ENABLE_INTERSECTION_SWEPT_COLLISION_CHECK=false;
            ProbePartitioner partitioner=(ProbePartitioner)unsafe.allocateInstance(ProbePartitioner.class);
            partitioner.partitions=new ArrayList<>(); partitioner.partitions.add(new ArrayList<>()); ContextCreator.partitioner=partitioner;
            ProbeVehicleContext vehicles=(ProbeVehicleContext)unsafe.allocateInstance(ProbeVehicleContext.class);
            ProbeRoadContext roads=(ProbeRoadContext)unsafe.allocateInstance(ProbeRoadContext.class);
            context.set(null,Proxy.newProxyInstance(Context.class.getClassLoader(),new Class[]{Context.class},
                (proxy,method,args)->method.getName().equals("findContext")
                    ? ("VehicleContext".equals(args[0]) ? vehicles : "RoadContext".equals(args[0]) ? roads : null) : null));
            scheduler=new ThreadedScheduler(1);
            Field barrierField=ThreadedScheduler.class.getDeclaredField("workerBarrier"); barrierField.setAccessible(true);
            Phaser barrier=(Phaser)barrierField.get(scheduler); int before=barrier.getPhase();
            ContextCreator.initTick=(int)RepastEssentials.GetTickCount()-500;
            scheduler.paraRoadStep();
            check(barrier.getPhase()==before,"empty active roads skip both worker barriers");
            check(vehicles.globalTransfers==1 && roads.refreshCalls==1,"empty steps retain global transfers and active refresh");
            scheduler.getRoadMetricsSnapshot(500);
            check(barrier.getPhase()>before,"empty road metric collection still executes and clears workers");
            ProbeSteppableRoad admission=new ProbeSteppableRoad(98300); partitioner.partitions.get(0).add(admission);
            before=barrier.getPhase(); ContextCreator.initTick=(int)RepastEssentials.GetTickCount()-501;
            scheduler.paraRoadStep();
            check(barrier.getPhase()>before && admission.part1==1 && admission.part2==1,"a road present for queued admission runs both phases even with no on-road vehicles");
            check(vehicles.globalTransfers==2 && roads.refreshCalls==2,"active steps retain native transfers and refresh");
        } finally {
            if(scheduler!=null) scheduler.shutdownScheduler();
            context.set(null,previous); ContextCreator.partitioner=previousPartitioner; ContextCreator.initTick=previousInitTick;
            GlobalVariables.ACTIVE_ROAD_STEPPING=active; GlobalVariables.ENABLE_AGGREGATE_WRITE=aggregate;
            GlobalVariables.ENABLE_METRICS_DISPLAY=display; GlobalVariables.ENABLE_INTERSECTION_SWEPT_COLLISION_CHECK=collision;
        }
        System.out.println("TRANSIT_EMPTY_ROAD_FAST_PATH_VERIFIED=1");
    }
    static void verifyZoneFieldMask(Unsafe unsafe) throws Exception {
        Field context=ContextCreator.class.getDeclaredField("mainContext"); context.setAccessible(true);
        Object previous=context.get(null);
        try {
            ProbeZoneContext zones=(ProbeZoneContext)unsafe.allocateInstance(ProbeZoneContext.class); zones.zones=new HashMap<>();
            Zone zone=(Zone)unsafe.allocateInstance(Zone.class); zone.setID(98400);
            field(zone,"parkingVehicleStock",new AtomicInteger(0)); field(zone,"futureSupply",new AtomicInteger(0));
            zone.taxiServedPassengers=12; zone.busServedPassengers=9; zone.numberOfLeavedTaxiPassengers=3; zone.numberOfLeavedBusPassengers=2;
            zones.zones.put(zone.getID(),zone);
            context.set(null,Proxy.newProxyInstance(Context.class.getClassLoader(),new Class[]{Context.class},
                (proxy,method,args)->method.getName().equals("findContext") && "ZoneContext".equals(args[0]) ? zones : null));
            QueryMessageHandler query=(QueryMessageHandler)unsafe.allocateInstance(QueryMessageHandler.class);
            JSONObject message=new JSONObject(); message.put("data",Arrays.asList(98400,98401));
            Map full=query.getZone(message); List fullRows=(List)full.get("data"); Map fullZone=(Map)fullRows.get(0);
            List<String> selected=Arrays.asList("dropoffTaxiPassengers","dropoffBusPassengers","leftTaxiPassengers","leftBusPassengers");
            message.put("fieldMask",new Gson().toJson(selected));
            Map compact=query.getZone(message); List compactRows=(List)compact.get("data"); Map compactZone=(Map)compactRows.get(0);
            java.util.HashSet<String> expectedFields=new java.util.HashSet<>(selected); expectedFields.add("zoneId");
            if(fullZone.containsKey("status")) expectedFields.add("status");
            check(compactZone.keySet().equals(expectedFields) && compactZone.get("zoneId").equals(fullZone.get("zoneId")),"zone mask retains mandatory ID/status and only selected counters: " + compactZone);
            for(String key:selected) check(compactZone.get(key).equals(fullZone.get(key)),"masked native zone counter equals full query " + key);
            check("error".equals(((Map)compactRows.get(1)).get("status")),"masked missing-zone error retained");
            message.put("fieldMask","[]");
            check(((Map)((List)query.getZone(message).get("data")).get(0)).size()==(fullZone.containsKey("status") ? 2 : 1),"empty mask remains an ID/status-only query");
            message.put("fieldMask","[\"unknown-field\"]");
            check("error".equals(query.getZone(message).get("status")),"unknown mask field rejected");
        } finally { context.set(null,previous); }
        System.out.println("TRANSIT_ZONE_FIELD_MASK_VERIFIED=1");
    }
    static Road bruteForce(List<Road> roads, Coordinate point, boolean destination, CityContext city) {
        Road best = null;
        double distance = Double.MAX_VALUE;
        for (Road road : roads) {
            if ((destination ? !road.canBeTripDestination() : !road.canBeTripOrigin()) || road.firstLane() == null) continue;
            double candidate = city.getDistance(point, destination ? road.getEndCoord() : road.getStartCoord());
            if (candidate < distance || (candidate == distance && best != null && road.getID() < best.getID())) {
                distance = candidate; best = road;
            }
        }
        return best;
    }
    public static void main(String[] args) {
        try { verify(args); }
        catch (Throwable error) { error.printStackTrace(); System.exit(1); }
    }
    static void verify(String[] args) throws Exception {
        Field unsafeField = Unsafe.class.getDeclaredField("theUnsafe");
        unsafeField.setAccessible(true);
        Unsafe unsafe = (Unsafe) unsafeField.get(null);
        // Exercise the real native remaining-capacity method without creating a
        // simulation network or changing any external process.
        ElectricTaxi taxi = (ElectricTaxi) unsafe.allocateInstance(ElectricTaxi.class);
        taxi.setPassengerCapacity(6);
        check(taxi.getPassengerCapacity() == 6, "six-seat capacity");
        check(taxi.remainingCapacity() == 6, "empty six-seat taxi");
        taxi.setPassNum(4);
        check(taxi.remainingCapacity() == 2, "four aboard leaves two seats");
        taxi.setPassNum(6);
        check(taxi.remainingCapacity() == 0, "six passengers fill taxi");
        taxi.setPassNum(7);
        check(taxi.remainingCapacity() == 0, "capacity never negative");
        taxi.setPassNum(0);
        taxi.setPassengerCapacity(4);
        check(taxi.remainingCapacity() == 4, "ordinary four-seat taxi");
        for (int invalid : new int[]{0, -1, 101}) {
            boolean rejected = false;
            try { taxi.setPassengerCapacity(invalid); }
            catch (IllegalArgumentException expected) { rejected = true; }
            check(rejected, "invalid capacity " + invalid);
        }
        Gson gson = new Gson();
        MessageClass.AddTaxiToZone defaults = gson.fromJson("{}", MessageClass.AddTaxiToZone.class);
        check(defaults.resolvedPassengerCapacity() == 4, "legacy request defaults to four seats");
        MessageClass.AddTaxiToZone six = gson.fromJson("{\"passengerCapacity\":6}", MessageClass.AddTaxiToZone.class);
        check(six.validationError() == null && six.resolvedPassengerCapacity() == 6, "six-seat JSON request");
        for (int invalid : new int[]{0, -1, 101}) {
            MessageClass.AddTaxiToZone bad = gson.fromJson("{\"passengerCapacity\":" + invalid + "}", MessageClass.AddTaxiToZone.class);
            check(bad.validationError() != null, "invalid JSON request");
        }
        // Invalid creation must be rejected before touching zones or vehicles.
        ControlMessageHandler control = (ControlMessageHandler) unsafe.allocateInstance(ControlMessageHandler.class);
        Method addTaxi = ControlMessageHandler.class.getDeclaredMethod("addTaxi", JSONObject.class);
        addTaxi.setAccessible(true);
        JSONObject invalidRequest = new JSONObject();
        invalidRequest.put("data", "[{\"zoneId\":1,\"vehicleCount\":1,\"passengerCapacity\":0}]");
        Map response = (Map) addTaxi.invoke(control, invalidRequest);
        Map row = (Map) ((List) response.get("data")).get(0);
        check("INVALID_VEHICLE_PARAMETERS".equals(row.get("errorCode")), "handler validation");
        // ContextCreator capability initialization otherwise starts the image's
        // configured socket server. Disable networking only in this probe JVM.
        GlobalVariables.ENABLE_NETWORK = false;
        GlobalVariables.V2X = false;
        QueryMessageHandler query = (QueryMessageHandler) unsafe.allocateInstance(QueryMessageHandler.class);
        Map capabilities = query.getCapabilities(new JSONObject());
        check(Boolean.TRUE.equals(capabilities.get("taxiPassengerCapacity")), "capacity capability advertised");
        check(Integer.valueOf(100).equals(capabilities.get("taxiPassengerCapacityMax")), "capacity capability limit");
        check(Integer.valueOf(1).equals(capabilities.get("taxiLifecycleMetricsVersion")), "metric capability");
        check(Integer.valueOf(1).equals(capabilities.get("taxiExternalIdleLaneVersion")), "idle lane capability");
        check(Integer.valueOf(1).equals(capabilities.get("transitBusFutureScheduleVersion")), "future bus schedule capability");
        check(Integer.valueOf(1).equals(capabilities.get("transitIntermodalVersion")), "intermodal capability");
        check(Integer.valueOf(1).equals(capabilities.get("transitExternalDemandFastPathVersion")), "external demand fast path capability");
        check(Integer.valueOf(1).equals(capabilities.get("transitEmptyRoadFastPathVersion")), "empty road fast path capability");
        check(Integer.valueOf(1).equals(capabilities.get("transitZoneFieldMaskVersion")), "zone field mask capability");
        TransitTaxiMetrics metrics = new TransitTaxiMetrics(100, 0.5);
        // Parked empty time must accrue without move() calls or polling.
        metrics.move(100.0);
        metrics.pickup(1, 2, 90, 120);
        metrics.move(200.0);
        metrics.pickup(2, 1, 110, 130);
        metrics.dropoff(1, 140);
        metrics.move(50.0); // still one passenger on board
        metrics.dropoff(2, 150);
        metrics.move(20.0);
        Map metricSnapshot = metrics.snapshot(170);
        check(Double.valueOf(370).equals(metricSnapshot.get("distanceMeters")), "exact lifetime native distance");
        check(Double.valueOf(120).equals(metricSnapshot.get("emptyDistanceMeters")), "actual occupancy deadhead");
        check(Double.valueOf(20).equals(metricSnapshot.get("emptySeconds")), "parked plus pickup empty time");
        List samples = (List) metricSnapshot.get("pickupSamples");
        check(samples.size() == 2 && Double.valueOf(15).equals(((Map) samples.get(0)).get("waitingSeconds")), "generation-to-pickup wait");
        check(Integer.valueOf(140).equals(((Map) samples.get(0)).get("completionTick")), "completion marker");
        check(Double.valueOf(20).equals(metrics.snapshot(170).get("emptySeconds")), "snapshot is idempotent");
        // Exercise the actual native taxi callback, with reserved passNum > 0
        // but no boarded passenger: all movement still counts as deadhead.
        Field metricField = ElectricTaxi.class.getDeclaredField("transitMetrics");
        metricField.setAccessible(true);
        metricField.set(taxi, new TransitTaxiMetrics(0, 1.0));
        taxi.setPassNum(6);
        Method movement = ElectricTaxi.class.getDeclaredMethod("recordTransitMovement", double.class);
        movement.setAccessible(true);
        movement.invoke(taxi, 25.0);
        Map nativeMetrics = ((TransitTaxiMetrics) metricField.get(taxi)).snapshot(10);
        check(Double.valueOf(25).equals(nativeMetrics.get("emptyDistanceMeters")), "reservations not occupancy");
        // Exercise the real native lifecycle methods and query accessor too.
        // The probe's private schedule never starts a simulator or network.
        RunEnvironment.init(new Schedule(), null, null, true);
        ContextCreator.initTick = (int) RepastEssentials.GetTickCount() - 100;
        metricField.set(taxi, new TransitTaxiMetrics(80, 0.5));
        Request request = (Request) unsafe.allocateInstance(Request.class);
        request.setID(300);
        request.generationTime = 60;
        Field party = Request.class.getDeclaredField("numPeople");
        party.setAccessible(true);
        party.setInt(request, 2);
        Method pickup = ElectricTaxi.class.getDeclaredMethod("recordPassengerPickup", Request.class);
        pickup.setAccessible(true);
        pickup.invoke(taxi, request);
        movement.invoke(taxi, 75.0);
        nativeMetrics = taxi.getTransitMetrics();
        check(Integer.valueOf(2).equals(nativeMetrics.get("onboardPassengers")), "native pickup occupancy");
        check(Double.valueOf(0).equals(nativeMetrics.get("emptyDistanceMeters")), "native occupied movement");
        check(Double.valueOf(20).equals(((Map) ((List) nativeMetrics.get("pickupSamples")).get(0)).get("waitingSeconds")), "native generation-to-pickup wait");
        ContextCreator.initTick = (int) RepastEssentials.GetTickCount() - 120;
        Method dropoff = ElectricTaxi.class.getDeclaredMethod("recordPassengerDropoff", Request.class);
        dropoff.setAccessible(true);
        dropoff.invoke(taxi, request);
        check(taxi.getDropoffPassengers() == 2 && taxi.getDropoffRequests() == 1, "native actual completion counters");
        check(Integer.valueOf(120).equals(((Map) ((List) taxi.getTransitMetrics().get("pickupSamples")).get(0)).get("completionTick")), "native completion journal");
        verifyIdleLane(unsafe);
        verifyFutureBusSchedule(unsafe);
        verifyIntermodal(unsafe);
        verifyExternalDemandFastPath(unsafe);
        verifyEmptyRoadFastPath(unsafe);
        verifyZoneFieldMask(unsafe);
        // Differential test uses the REAL CityContext metric, including z,
        // and native endpoint eligibility. No approximation is the oracle.
        CityContext city = (CityContext) unsafe.allocateInstance(CityContext.class);
        Field calculators = CityContext.class.getDeclaredField("distanceCalculators");
        calculators.setAccessible(true);
        calculators.set(city, ThreadLocal.withInitial(() -> new GeodeticCalculator(DefaultGeographicCRS.WGS84)));
        ArrayList<Road> roads = new ArrayList<Road>();
        Random random = new Random(93473);
        for (int i = 0; i < 2000; i++) {
            double lon = i < 1400 ? -87 + random.nextDouble() : -180 + 360 * random.nextDouble();
            double lat = i < 1400 ? 33 + random.nextDouble() : -89.99 + 179.98 * random.nextDouble();
            Coordinate start = new Coordinate(lon, lat, i % 3 == 0 ? Double.NaN : random.nextDouble() * 10000);
            Coordinate end = new Coordinate(lon + 0.00001, lat + 0.00001, random.nextDouble() * 10000);
            Road road = road(1000 + i, start, end, i % 11 != 0);
            road.setCanBeOrigin(i % 7 != 0);
            road.setCanBeDest(i % 5 != 0);
            roads.add(road);
        }
        Coordinate tie = new Coordinate(-86.8, 33.5, 0);
        roads.add(road(8, tie, tie, true));
        roads.add(road(3, tie, tie, true));
        ArrayList<Coordinate> points = new ArrayList<Coordinate>(Arrays.asList(tie,
            new Coordinate(179.9999, 0, 0), new Coordinate(-179.9999, 0, 500),
            new Coordinate(12, 89.999, 0), new Coordinate(-120, -89.999, Double.NaN)));
        for (int i = 0; i < 120; i++) points.add(new Coordinate(
            i < 100 ? -87 + random.nextDouble() : -180 + 360 * random.nextDouble(),
            i < 100 ? 33 + random.nextDouble() : -89.99 + 179.98 * random.nextDouble(),
            i % 2 == 0 ? Double.NaN : random.nextDouble() * 10000));
        AtomicInteger indexedCalls = new AtomicInteger();
        for (boolean destination : new boolean[]{false, true}) {
            TransitEndpointIndex index = new TransitEndpointIndex(roads, destination, DefaultGeographicCRS.WGS84,
                (a, b) -> { indexedCalls.incrementAndGet(); return city.getDistance(a, b); });
            check(index.nearest(null) == null, "null endpoint query");
            check(index.nearest(tie).getID() == 3, "exact native ID tie");
            for (Coordinate point : points) check(index.nearest(point) == bruteForce(roads, point, destination, city),
                                                   "indexed endpoint equals native full scan at " + point);
        }
        check(indexedCalls.get() < roads.size() * points.size() / 2, "index prunes expensive native geodesic calls");
        System.out.println("TRANSIT_ENDPOINT_INDEX_VERIFIED=1");
        System.out.println("INDEXED_GEODESIC_CALLS=" + indexedCalls.get());
        System.out.println("TRANSIT_METRICS_VERIFIED=1");
        System.out.println("TRANSIT_CAPACITY_VERIFIED=6");
        System.exit(0);
    }
}
'''


def run(command, cwd=None):
    try:
        result = subprocess.run(command, capture_output=True, text=True, cwd=cwd, timeout=90)
    except subprocess.TimeoutExpired as exc:
        detail = (exc.stderr or b"") + (exc.stdout or b"")
        if isinstance(detail, bytes):
            detail = detail.decode("utf-8", errors="replace")
        raise RuntimeError(f"Native build/probe timed out: {detail[-12000:]}") from None
    if result.returncode:
        raise RuntimeError(f"Native capacity build/probe failed: {(result.stderr + result.stdout)[-12000:]}")
    return result.stdout


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--sim-dir", type=Path, required=True)
    parser.add_argument("--plugin-dir", type=Path, required=True)
    parser.add_argument("--image-id", required=True)
    parser.add_argument("--patch-sha256", required=True)
    args = parser.parse_args()
    if patch_source_sha256(Path(__file__).parent) != args.patch_sha256:
        raise RuntimeError("Patch script hash does not match the requested build")
    jars = sorted({*args.sim_dir.joinpath("lib").rglob("*.jar"), *args.plugin_dir.rglob("*.jar")})
    if not jars or not (args.sim_dir / "bin/mets_r/mobility/ElectricTaxi.class").is_file():
        raise RuntimeError("Native simulator classes and dependency jars are required")
    with tempfile.TemporaryDirectory(prefix="transit-capacity-") as temporary:
        root = Path(temporary)
        sources, source_hashes = patch_sources(args.sim_dir, root / "src")
        compiled = root / "compiled"
        verified = root / "verified"
        empty_sourcepath = root / "empty"
        for directory in [compiled, verified, empty_sourcepath]:
            directory.mkdir()
        base_classpath = ":".join(map(str, [args.sim_dir / "bin", *jars]))
        run(["javac", "-encoding", "UTF-8", "-implicit:none", "-sourcepath", str(empty_sourcepath),
             "-cp", base_classpath, "-d", str(compiled), *map(str, sources)])
        # Keep unchanged MessageClass siblings from the original image. Export
        # all generated companions for changed handlers to preserve linking.
        patterns = ["mets_r/mobility/ElectricTaxi*.class",
                    "mets_r/mobility/ElectricBus*.class",
                    "mets_r/data/input/BusSchedule*.class",
                    "mets_r/data/input/TravelDemand*.class",
                    "mets_r/ThreadedScheduler*.class",
                    "mets_r/mobility/Vehicle*.class",
                    "mets_r/mobility/TransitTaxiMetrics*.class",
                    "mets_r/mobility/TransitBusMetrics*.class",
                    "mets_r/mobility/TransitObservedBus*.class",
                    "mets_r/facility/Zone*.class",
                    "mets_r/communication/TransitRequestTerminal*.class",
                    "mets_r/communication/TransitEndpointIndex*.class",
                    "mets_r/communication/MessageClass$AddTaxiToZone.class",
                    "mets_r/communication/MessageClass$OriginDestNumMaxW.class",
                    "mets_r/communication/ControlMessageHandler*.class",
                    "mets_r/communication/QueryMessageHandler*.class"]
        artifacts = sorted({file for pattern in patterns for file in compiled.glob(pattern)})
        if not 4 <= len(artifacts) <= 200:
            raise RuntimeError("Unexpected native patch artifact count")
        for file in artifacts:
            target = verified / file.relative_to(compiled)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(file, target)
        probe = root / "TransitCapacityProbe.java"
        probe.write_text(reactive_feasibility_patch.extend_probe(reactive_fleet_patch.extend_probe(parking_patch.extend_parking_probe(observed_bus_patch.extend_probe(PROBE)), replace_once), replace_once))
        probe_classes = root / "probe"
        probe_classes.mkdir()
        classpath = f"{verified}:{base_classpath}"
        run(["javac", "-encoding", "UTF-8", "-cp", classpath, "-d", str(probe_classes), str(probe)])
        probe_output = run(["java", "-cp", f"{probe_classes}:{classpath}", "mets_r.communication.TransitCapacityProbe"], cwd=args.sim_dir)
        if any(marker not in probe_output for marker in ("TRANSIT_CAPACITY_VERIFIED=6", "TRANSIT_METRICS_VERIFIED=1", "TRANSIT_ENDPOINT_INDEX_VERIFIED=1", "TRANSIT_IDLE_LANE_VERIFIED=1", "TRANSIT_BUS_FUTURE_SCHEDULE_VERIFIED=1", "TRANSIT_INTERMODAL_VERIFIED=1", "TRANSIT_EXTERNAL_DEMAND_FAST_PATH_VERIFIED=1", "TRANSIT_EMPTY_ROAD_FAST_PATH_VERIFIED=1", "TRANSIT_ZONE_FIELD_MASK_VERIFIED=1")):
            raise RuntimeError("Native capacity verification did not finish")
        if any(marker not in probe_output for marker in (observed_bus_patch.PROBE_MARKER, parking_patch.PROBE_MARKER, reactive_fleet_patch.PROBE_MARKER, reactive_feasibility_patch.PROBE_MARKER, "TRANSIT_TAXI_PICKUP_ENDPOINT_VERIFIED=1")):
            raise RuntimeError("Observed bus/idle parking verification did not finish")
        classes = {file.relative_to(verified).as_posix(): digest(file) for file in sorted(verified.rglob("*.class"))}
        args.output.mkdir(parents=True, exist_ok=True)
        for relative in classes:
            target = args.output / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(verified / relative, target)
        manifest = {"image_id": args.image_id, "patch_sha256": args.patch_sha256,
                    "verified_capacity": 6, "ordinary_taxi_capacity": 4, "verified_metrics_version": 1,
                    "verified_endpoint_index_version": 1,
                    "verified_idle_lane_version": 1,
                    "verified_bus_schedule_version": 1,
                    "verified_intermodal_version": 1,
                    "verified_external_demand_fast_path_version": 1,
                    "verified_empty_road_fast_path_version": 1,
                    "verified_zone_field_mask_version": 1,
                    "verified_observed_bus_version": 1,
                    "verified_idle_parking_version": 1,
                    "verified_reactive_fleet_version": 1,
                    "verified_zone_endpoint_version": 1,
                    "verified_taxi_spawn_eligibility_version": 1,
                    "verified_route_error_version": 1,
                    "verified_zone_lazy_field_mask_version": 1,
                    "verified_taxi_pickup_endpoint_version": 1,
                    "classes": classes, "source_sha256": source_hashes,
                    "verification": "Native capacity, movement/lifecycle metrics, exact endpoint index, idle lane correction and marked bus future timetable reservation",
                    "probe_output": probe_output.strip()}
        (args.output / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
        print(json.dumps({"verified_capacity": 6, "class_count": len(classes)}))


if __name__ == "__main__":
    main()
