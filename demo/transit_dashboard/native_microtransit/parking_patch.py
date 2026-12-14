"""Explicit curbside idle policy for the demo's six-seat microtransit taxis.

The existing external-control configuration already held these taxis still.
This guard makes the policy independent of those global switches, without
inventing a reserved parking space or interrupting assignments/charging.
"""
from __future__ import annotations

CAPABILITY = "taxiIdleParkingVersion"
MANIFEST_KEY = "verified_idle_parking_version"
PROBE_MARKER = "TRANSIT_IDLE_PARKING_VERIFIED=1"


def _once(source, old, new, label):
    if source.count(old) != 1:
        raise RuntimeError(f"Unsupported native source layout at {label}; refusing an unverified parking patch")
    return source.replace(old, new, 1)


def patch_idle_parking(sources):
    """Return patched sources after the main capacity/idle-lane transforms."""
    result = dict(sources)
    taxi = result["taxi"]
    taxi = _once(taxi, "\tprivate boolean shouldWaitForExternalDispatchControl() {", r'''\t/** Six-seat demo taxis hold their endpoint whenever they have no work. */
\tpublic boolean hasTransitIdleParkingPolicy() { return this.passengerCapacity == 6; }

\tpublic boolean isTransitIdleParked() {
\t\treturn this.hasTransitIdleParkingPolicy() && !this.hasPassengerAssignments()
\t\t\t\t&& this.getPassNum() == 0 && !this.onChargingRoute_
\t\t\t\t&& (this.getState() == Vehicle.PARKING
\t\t\t\t\t\t|| (this.getState() == Vehicle.NONE_OF_THE_ABOVE
\t\t\t\t\t\t\t\t&& this.isDormantOnRoad() && this.getLane() == null));
\t}

\tprivate boolean shouldWaitForExternalDispatchControl() {'''.replace("\\t", "\t"), "idle parking accessors")
    taxi = _once(taxi,
        "\t\treturn GlobalVariables.DISPATCHING_CONTROLLED_BY_CONTROL_APIS\n",
        "\t\treturn this.hasTransitIdleParkingPolicy() || GlobalVariables.DISPATCHING_CONTROLLED_BY_CONTROL_APIS\n",
        "idle after passenger service")
    taxi = _once(taxi,
        "\t\treturn GlobalVariables.REPOSITIONING_CONTROLLED_BY_CONTROL_APIS;",
        "\t\treturn this.hasTransitIdleParkingPolicy() || GlobalVariables.REPOSITIONING_CONTROLLED_BY_CONTROL_APIS;",
        "idle after relocation or charging return")
    taxi = _once(taxi, "\tpublic void goCruising(Zone z) {", r'''\tpublic void goCruising(Zone z) {
\t\tif (this.hasTransitIdleParkingPolicy()) {
\t\t\t// Existing reservations, assigned passenger legs, charging, and an
\t\t\t// unfinished relocation retain their native plans and counters.
\t\t\tif (this.getState() == Vehicle.PARKING || this.hasPassengerAssignments()
\t\t\t\t\t|| this.getPassNum() != 0 || this.onChargingRoute_
\t\t\t\t\t|| this.getState() == Vehicle.CHARGING_TRIP
\t\t\t\t\t|| (!this.isReachDest() && (this.getState() == Vehicle.PICKUP_TRIP
\t\t\t\t\t\t\t|| this.getState() == Vehicle.OCCUPIED_TRIP
\t\t\t\t\t\t\t|| this.getState() == Vehicle.INACCESSIBLE_RELOCATION_TRIP
\t\t\t\t\t\t\t|| this.getState() == Vehicle.ACCESSIBLE_RELOCATION_TRIP))) return;
\t\t\tthis.becomeAvailableForExternalControl(z);
\t\t\treturn;
\t\t}'''.replace("\\t", "\t"), "prevent unassigned microtransit cruising")
    taxi = _once(taxi, "\tpublic void becomeAvailableForExternalControl(Zone z) {", r'''\tpublic void becomeAvailableForExternalControl(Zone z) {
\t\tif (this.hasTransitIdleParkingPolicy() && (this.hasPassengerAssignments()
\t\t\t\t|| this.getPassNum() != 0 || this.onChargingRoute_
\t\t\t\t|| this.getState() == Vehicle.CHARGING_TRIP)) return;'''.replace("\\t", "\t"),
        "idle transition cannot erase passenger or charging work")
    result["taxi"] = taxi
    query = result["query"]
    query = _once(query, 'jsonObj.put("taxiExternalIdleLaneVersion", 1);',
                  'jsonObj.put("taxiExternalIdleLaneVersion", 1);\n\t\tjsonObj.put("taxiIdleParkingVersion", 1);',
                  "idle parking capability")
    query = _once(query, 'record2.put("transitMetrics", taxi.getTransitMetrics());',
                  'record2.put("transitMetrics", taxi.getTransitMetrics());\n'
                  '\t\t\t\t\trecord2.put("idlePolicy", taxi.hasTransitIdleParkingPolicy() ? "park_when_unassigned" : "native");\n'
                  '\t\t\t\t\trecord2.put("idleParked", taxi.isTransitIdleParked());', "idle parking query")
    result["query"] = query
    return result


PARKING_PROBE = r'''
    static void verifyIdleParking(Unsafe unsafe) throws Exception {
        boolean dispatchControl = GlobalVariables.DISPATCHING_CONTROLLED_BY_CONTROL_APIS;
        boolean repositionControl = GlobalVariables.REPOSITIONING_CONTROLLED_BY_CONTROL_APIS;
        int previousInitTick = ContextCreator.initTick;
        Field context = ContextCreator.class.getDeclaredField("mainContext"); context.setAccessible(true);
        Object previousContext = context.get(null);
        ProbeRoadContext roads = (ProbeRoadContext) unsafe.allocateInstance(ProbeRoadContext.class);
        roads.roads = new HashMap<>(); roads.entering = new HashMap<>();
        ProbeVehicleContext vehicles = (ProbeVehicleContext) unsafe.allocateInstance(ProbeVehicleContext.class);
        context.set(null, Proxy.newProxyInstance(Context.class.getClassLoader(), new Class[]{Context.class},
            (proxy, method, args) -> method.getName().equals("findContext")
                ? ("RoadContext".equals(args[0]) ? roads : "VehicleContext".equals(args[0]) ? vehicles : null) : null));
        try {
            GlobalVariables.DISPATCHING_CONTROLLED_BY_CONTROL_APIS = false;
            GlobalVariables.REPOSITIONING_CONTROLLED_BY_CONTROL_APIS = false;
            Road road = road(9500, new Coordinate(0, 0, 0), new Coordinate(100, 0, 0), true);
            road.setLength(100); road.firstLane().setCoords(road.getCoords()); road.firstLane().setLength(100);
            roads.roads.put(road.getID(), road); road.firstLane().setRoad(road.getID());
            road.firstLane().addDownStreamLane(road.firstLane().getID());
            ElectricTaxi idle = idleFixture(unsafe, 8500, 6, road, 0);
            road.firstVehicle(idle); road.lastVehicle(idle); road.changeNumberOfVehicles(1);
            Zone zone = (Zone) unsafe.allocateInstance(Zone.class); field(zone, "ID", 3500);
            field(zone, "parkingVehicleStock", new AtomicInteger(3));
            Method dispatch = ElectricTaxi.class.getDeclaredMethod("shouldWaitForExternalDispatchControl");
            Method reposition = ElectricTaxi.class.getDeclaredMethod("shouldWaitForExternalRepositioningControl");
            dispatch.setAccessible(true); reposition.setAccessible(true);
            check(Boolean.TRUE.equals(dispatch.invoke(idle)) && Boolean.TRUE.equals(reposition.invoke(idle)),
                  "six-seat idle parking independent of external-control switches");
            ElectricTaxi ordinary = (ElectricTaxi) unsafe.allocateInstance(ElectricTaxi.class); ordinary.setPassengerCapacity(4);
            check(!ordinary.hasTransitIdleParkingPolicy() && Boolean.FALSE.equals(dispatch.invoke(ordinary))
                  && Boolean.FALSE.equals(reposition.invoke(ordinary)), "ordinary taxi policy unchanged");
            Coordinate pose = new Coordinate(idle.getCurrentCoord());
            idle.setState(Vehicle.CRUISING_TRIP); idle.reachDestButNotLeave(); idle.goCruising(zone);
            check(idle.isTransitIdleParked() && idle.isDormantOnRoad() && idle.getLane() == null,
                  "cruise fallback instead holds curbside, without occupying a traffic lane");
            check(zone.getParkingVehicleStock() == 3 && road.getVehicleNum() == 1,
                  "curbside hold invents no parking reservation or road-membership changes");
            for (int i = 1; i <= 1000; i++) {
                ContextCreator.initTick = (int) RepastEssentials.GetTickCount() - (120 + i);
                road.stepPart1(); road.stepPart2();
            }
            check(idle.getCurrentCoord().equals3D(pose) && idle.currentSpeed() == 0.0,
                  "1000 real road-step phases preserve parked position and zero speed");
            check(Double.valueOf(0).equals(idle.getTransitMetrics().get("distanceMeters"))
                  && idle.getTotalConsume() == 0 && idle.getBatteryLevel() == 20.0,
                  "parked stepping adds no mileage or traction consumption");
            check(Double.valueOf(500).equals(idle.getTransitMetrics().get("emptySeconds")),
                  "vacant clock continues while parked without inventing movement");
            ElectricTaxi assigned = idleFixture(unsafe, 8501, 6, road, 5);
            assigned.setState(Vehicle.PICKUP_TRIP); assigned.setPassNum(1);
            assigned.getPlan().add(new mets_r.mobility.Plan(zone.getID(), road.getID(), ContextCreator.getNextTick()));
            assigned.goCruising(zone); assigned.becomeAvailableForExternalControl(zone);
            check(assigned.getState() == Vehicle.PICKUP_TRIP && assigned.getPlan().size() == 1
                  && assigned.getLane() == road.firstLane(), "assigned pickup preserved by parking guards");
            ElectricTaxi charging = idleFixture(unsafe, 8502, 6, road, 10);
            charging.setState(Vehicle.CHARGING_TRIP); field(charging, "onChargingRoute_", true);
            charging.goCruising(zone); charging.becomeAvailableForExternalControl(zone);
            check(charging.getState() == Vehicle.CHARGING_TRIP && charging.isOnChargingRoute()
                  && !charging.isTransitIdleParked(), "necessary charging trip preserved");
            ElectricTaxi returning = idleFixture(unsafe, 8503, 6, road, 15);
            returning.setState(Vehicle.INACCESSIBLE_RELOCATION_TRIP);
            returning.goCruising(zone);
            check(returning.getState() == Vehicle.INACCESSIBLE_RELOCATION_TRIP
                  && returning.getLane() == road.firstLane(), "unfinished relocation/charging return preserved");
            ElectricTaxi reserved = idleFixture(unsafe, 8504, 6, road, 20);
            reserved.setState(Vehicle.PARKING); reserved.setCurrentParkingRoad(-2);
            reserved.goCruising(zone);
            check(reserved.getState() == Vehicle.PARKING && reserved.getCurrentParkingRoad() == -2
                  && zone.getParkingVehicleStock() == 3, "existing parking reservation remains unchanged");
        } finally {
            GlobalVariables.DISPATCHING_CONTROLLED_BY_CONTROL_APIS = dispatchControl;
            GlobalVariables.REPOSITIONING_CONTROLLED_BY_CONTROL_APIS = repositionControl;
            ContextCreator.initTick = previousInitTick; context.set(null, previousContext);
        }
        System.out.println("TRANSIT_IDLE_PARKING_VERIFIED=1");
    }
'''


def extend_parking_probe(probe):
    """Exercise real native road phases; no full simulator/network is launched."""
    if PROBE_MARKER in probe:
        raise RuntimeError("Duplicate native parking probe; refusing an unverified parking patch")
    probe = _once(probe, "    static void verifyIdleLane(Unsafe unsafe) throws Exception {",
                  PARKING_PROBE + "\n    static void verifyIdleLane(Unsafe unsafe) throws Exception {", "parking probe methods")
    probe = _once(probe, "        verifyIdleLane(unsafe);",
                  "        verifyIdleLane(unsafe);\n        verifyIdleParking(unsafe);", "parking probe invocation")
    return _once(probe,
        'check(Integer.valueOf(1).equals(capabilities.get("taxiExternalIdleLaneVersion")), "idle lane capability");',
        'check(Integer.valueOf(1).equals(capabilities.get("taxiExternalIdleLaneVersion")), "idle lane capability");\n'
        '        check(Integer.valueOf(1).equals(capabilities.get("taxiIdleParkingVersion")), "idle parking capability");',
        "parking capability probe")
