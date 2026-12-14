"""Native physical-spawn eligibility, correlated route errors and lazy zone queries."""
import re

PROBE_MARKER = "TRANSIT_REACTIVE_FEASIBILITY_VERIFIED=1"


def patch(sources, once):
    result = dict(sources)
    result["vehicle"] = once(result["vehicle"], "\tprivate boolean isDeparturableRoad(Road road) {",
        SPAWN_METHOD + "\n\tprivate boolean isDeparturableRoad(Road road) {", "public read-only physical spawn eligibility")
    control = result["control"]
    start = control.index("private HashMap<String, Object> addTaxi(JSONObject jsonMsg)")
    end = control.index("private HashMap<String, Object> addBus(", start)
    method = control[start:end]
    method = once(method, "\t\t\t\t// Ensure taxi maps exist for this zone (may be a dynamically added zone)",
        '\t\t\t\tString spawnReason = Vehicle.transitSpawnIneligibility(departureRoad, req.resolvedLength(), LaneAccessControl.TAXI);\n'
        '\t\t\t\tif (spawnReason != null) {\n'
        '\t\t\t\t\tHashMap<String,Object> error = statusRecord("zoneId", req.zoneId, "error");\n'
        '\t\t\t\t\terror.put("errorCode", "TAXI_SPAWN_INELIGIBLE"); error.put("message", spawnReason);\n'
        '\t\t\t\t\terror.put("departureRoadId", departureRoad.getOrigID()); jsonData.add(error); continue;\n'
        '\t\t\t\t}\n\n'
        '\t\t\t\t// Ensure taxi maps exist for this zone (may be a dynamically added zone)',
        "reject unenterable taxi birth before allocating any vehicle")
    result["control"] = control[:start] + method + control[end:]
    control = result["control"]
    start = control.index("\tprivate Road nearestTaxiTripEndpointByFullScan(\n")
    end = control.index("\n\tprivate Road resolveDynamicFacilityRoad", start)
    method = control[start:end]
    method = once(method, "(goDest ? !road.canBeTripDestination() : !road.canBeTripOrigin())",
                  "(goDest ? !road.canBeTripDestination() : !TransitEndpointIndex.isTaxiPickupRoad(road))",
                  "directional full-scan taxi fallback uses the same approach-and-depart predicate")
    result["control"] = control[:start] + method + control[end:]
    query = result["query"]
    start = query.index("\tpublic HashMap<String, Object> getRoutesBwRoads(JSONObject jsonMsg) {")
    end = query.index("\n\t/**", start)
    method = query[start:end]
    method = once(method, 'jsonData.add(errorRecord("vehicleId", origRoadDestRoad.vehicleId));',
        'jsonData.add(transitRouteError(origRoadDestRoad, "VEHICLE_NOT_FOUND"));', "correlate missing route vehicle")
    method = once(method, "\t\t\t\t\t\taddRouteMetrics(record2, roadList, queryVehicle);",
        '\t\t\t\t\t\taddRouteMetrics(record2, roadList, queryVehicle);\n'
        '\t\t\t\t\t\trecord2.put("originRoadId", origRoad.getOrigID()); record2.put("destinationRoadId", destRoad.getOrigID());\n'
        '\t\t\t\t\t\trecord2.put("accessCategory", queryVehicle == null ? origRoadDestRoad.resolvedAccessCategory() : queryVehicle.getAccessCategory());\n'
        '\t\t\t\t\t\trecord2.put("status", "ok");', "correlate successful native road routes")
    method = once(method, '\t\t\t\t\t\tjsonData.add(errorRecord("originRoadId", origRoadDestRoad.originRoadId));',
        '\t\t\t\t\t\tjsonData.add(transitRouteError(origRoadDestRoad, transitNullRouteReason(origRoad, destRoad)));',
        "differentiate native exhausted route search from invalid endpoints")
    method = once(method, '\t\t\t\telse jsonData.add(errorRecord("originRoadId", origRoadDestRoad.originRoadId));',
        '\t\t\t\telse jsonData.add(transitRouteError(origRoadDestRoad, "ENDPOINT_NOT_FOUND"));', "correlate missing native endpoint")
    query = query[:start] + ROUTE_METHODS + method + query[end:]
    query = once(query, 'jsonObj.put("transitReactiveFleetVersion", 1);',
        'jsonObj.put("transitReactiveFleetVersion", 1);\n'
        '\t\tjsonObj.put("transitTaxiSpawnEligibilityVersion", 1);\n'
        '\t\tjsonObj.put("transitRouteErrorVersion", 1);\n'
        '\t\tjsonObj.put("transitTaxiPickupEndpointVersion", 1);\n'
        '\t\tjsonObj.put("transitZoneLazyFieldMaskVersion", 1);', "advertise verified feasibility and lazy query capabilities")
    result["query"] = query
    return result


def lazy_zone_fields(method, once):
    """Preserve full/masked values; never evaluate an unrequested field getter."""
    method = once(method,
        'Coordinate coord = coordinateForQuery(zone.getCoord(), request.transformCoordinates);',
        'Coordinate coord = selectedFields == null || selectedFields.contains("x") || selectedFields.contains("y") || selectedFields.contains("z")\n'
        '\t\t\t\t\t\t? coordinateForQuery(zone.getCoord(), request.transformCoordinates) : null;', "skip unrequested zone coordinate transforms")
    pattern = re.compile(r'(?m)^(\s*)(record2\.put\("([^"]+)",[^\n]*\);)')
    fields = []
    def guard(match):
        indent, statement, key = match.groups()
        fields.append(key)
        if key in {"zoneId", "status"}:
            return match.group(0)
        return indent + f'if (selectedFields == null || selectedFields.contains("{key}")) ' + statement
    method = pattern.sub(guard, method)
    if len(fields) < 40 or "taxiSpawnEligible" not in fields:
        raise RuntimeError("Unsupported native zone field construction; lazy mask refused")
    return method


SPAWN_METHOD = r'''
    /** Same lane feasibility as departure(), with current access permission before a new birth. */
    public static String transitSpawnIneligibility(Road road, double vehicleLength, int accessCategory) {
        if (road == null) return "MISSING_SPAWN_ROAD";
        if (!Double.isFinite(vehicleLength) || vehicleLength <= 0) return "INVALID_VEHICLE_LENGTH";
        if (!road.canBeTripOrigin()) return "ROAD_NOT_TRIP_ORIGIN";
        boolean geometry = false, length = false, downstream = false;
        for (Lane lane : road.getLanes()) {
            if (lane == null || lane.getRoad() != road || !lane.isDepartureGeometryUsable()) continue;
            geometry = true;
            if (road.getControlType() != Road.COSIM && (!Double.isFinite(lane.getLength()) || lane.getLength() < 1.2 * vehicleLength)) continue;
            length = true;
            if (road.getControlType() != Road.COSIM && lane.getDownStreamLanes().isEmpty()) continue;
            downstream = true;
            if (lane.isAccessAllowed(accessCategory)) return null;
        }
        return !geometry ? "NO_DEPARTURE_GEOMETRY" : !length ? "LANE_TOO_SHORT"
            : !downstream ? "NO_DOWNSTREAM_LANE" : "TAXI_ACCESS_DENIED";
    }
'''


ROUTE_METHODS = r'''
    private HashMap<String,Object> transitRouteError(OrigRoadDestRoad request, String reason) {
        HashMap<String,Object> row = new HashMap<String,Object>();
        row.put("status", "error"); row.put("errorCode", reason);
        row.put("originRoadId", request.originRoadId); row.put("destinationRoadId", request.destinationRoadId);
        row.put("accessCategory", request.resolvedAccessCategory());
        if (request.vehicleId != null) row.put("vehicleId", request.vehicleId);
        return row;
    }
    private String transitNullRouteReason(Road origin, Road destination) {
        if (RouteContext.vbr == null) return "ROUTING_UNAVAILABLE";
        if (origin instanceof ConnectorRoad) origin = ((ConnectorRoad)origin).getTargetRoad();
        if (origin == null || destination == null || destination instanceof ConnectorRoad
                || !origin.canBeOrigin() || !destination.canBeDest()
                || origin.getDownStreamNode() == null || destination.getUpStreamNode() == null)
            return "ENDPOINT_NOT_ROUTABLE";
        // shortestPathRoute has already exhausted both its derived graph and
        // authoritative directed-road adjacency fallback under current access rules.
        return "NO_ACCESSIBLE_ROUTE";
    }

'''


def extend_probe(probe, once):
    probe = once(probe, "    static void verifyReactiveFleet(Unsafe unsafe) throws Exception {",
                 PROBE + "\n    static void verifyReactiveFleet(Unsafe unsafe) throws Exception {", "feasibility probe methods")
    return once(probe, "        verifyReactiveFleet(unsafe);", "        verifyReactiveFleet(unsafe);\n        verifyReactiveFeasibility(unsafe);", "feasibility probe invocation")


PROBE = r'''
    public static class FeasibilityCityProbe extends CityContext {
        Map<String,Road> roads;
        @Override public Road findRoadWithOrigID(String identifier) { return roads.get(identifier); }
    }
    public static class DeniedSpawnLaneProbe extends Lane {
        DeniedSpawnLaneProbe(int id) { super(id); }
        @Override public boolean isAccessAllowed(int category) { return false; }
    }
    public static class ExpensiveZoneProbe extends Zone {
        ExpensiveZoneProbe() { super(0, 0, 0); }
        @Override public java.util.List<String> getTransitEndpointRoadIDs(boolean destination) { throw new AssertionError("unrequested endpoint array getter evaluated"); }
        @Override public String getTransitTaxiSpawnIneligibleReason() { throw new AssertionError("unrequested spawn feasibility getter evaluated"); }
        @Override public Coordinate getCoord() { throw new AssertionError("unrequested zone coordinate getter evaluated"); }
    }
    static void verifyReactiveFeasibility(Unsafe unsafe) throws Exception {
        Field context=ContextCreator.class.getDeclaredField("mainContext");context.setAccessible(true);Object old=context.get(null);
        try {
            ProbeRoadContext roads=(ProbeRoadContext)unsafe.allocateInstance(ProbeRoadContext.class);roads.roads=new HashMap<>();roads.entering=new HashMap<>();
            ProbeZoneContext zones=(ProbeZoneContext)unsafe.allocateInstance(ProbeZoneContext.class);zones.zones=new HashMap<>();
            FeasibilityCityProbe city=(FeasibilityCityProbe)unsafe.allocateInstance(FeasibilityCityProbe.class);city.roads=new HashMap<>();
            ProbeVehicleContext vehicles=(ProbeVehicleContext)unsafe.allocateInstance(ProbeVehicleContext.class);
            context.set(null,Proxy.newProxyInstance(Context.class.getClassLoader(),new Class[]{Context.class},(p,m,a)-> {
                if(m.getName().equals("findContext")) {if("RoadContext".equals(a[0]))return roads;if("ZoneContext".equals(a[0]))return zones;if("CityContext".equals(a[0]))return city;if("VehicleContext".equals(a[0]))return vehicles;}return null;}));
            Road shortRoad=road(98901,new Coordinate(0,0),new Coordinate(.2,0),true);roads.roads.put(shortRoad.getID(),shortRoad);
            Lane lane=shortRoad.firstLane();lane.setRoad(shortRoad.getID());lane.setLength(.2);lane.setDepartureGeometryUsable(true);lane.addDownStreamLane(lane.getID());
            check("LANE_TOO_SHORT".equals(Vehicle.transitSpawnIneligibility(shortRoad,5.5,mets_r.facility.LaneAccessControl.TAXI)),"known 0.20m road cannot host a 5.5m taxi birth");
            ElectricTaxi taxi=idleFixture(unsafe,98902,6,shortRoad,0);field(taxi,"length",5.5);
            Method depart=Vehicle.class.getDeclaredMethod("isDeparturableRoad",Road.class);depart.setAccessible(true);
            check(!((Boolean)depart.invoke(taxi,shortRoad)),"spawn exclusion matches real native departure rejection");
            lane.setLength(6.6);
            check(Vehicle.transitSpawnIneligibility(shortRoad,5.5,mets_r.facility.LaneAccessControl.TAXI)==null && ((Boolean)depart.invoke(taxi,shortRoad)),"exact 1.2-length boundary is natively enterable");
            lane.setDepartureGeometryUsable(false);check("NO_DEPARTURE_GEOMETRY".equals(Vehicle.transitSpawnIneligibility(shortRoad,5.5,4)),"invalid departure geometry rejected");lane.setDepartureGeometryUsable(true);
            // A source-only motorway is physically long enough to spawn but
            // cannot be reached as the empty taxi's pickup destination.
            Road source=road(98906,new Coordinate(0,0),new Coordinate(.01,0),true);roads.roads.put(source.getID(),source);
            source.firstLane().setRoad(source.getID());source.firstLane().setLength(2452.19);source.firstLane().setDepartureGeometryUsable(true);source.firstLane().addDownStreamLane(98906);source.setCanBeDest(false);
            Road pickup=road(98907,new Coordinate(.0002,0),new Coordinate(.0012,0),true);roads.roads.put(pickup.getID(),pickup);
            pickup.firstLane().setRoad(pickup.getID());pickup.firstLane().setLength(100);pickup.firstLane().setDepartureGeometryUsable(true);pickup.firstLane().addDownStreamLane(98907);pickup.setOrigID("valid-pickup");
            Road tiePickup=road(98908,pickup.getStartCoord(),pickup.getEndCoord(),true);roads.roads.put(tiePickup.getID(),tiePickup);
            tiePickup.firstLane().setRoad(tiePickup.getID());tiePickup.firstLane().setLength(100);tiePickup.firstLane().setDepartureGeometryUsable(true);tiePickup.firstLane().addDownStreamLane(98908);
            check(source.canBeTripOrigin() && Vehicle.transitSpawnIneligibility(source,5.5,4)==null && !TransitEndpointIndex.isTaxiPickupRoad(source),"drt143-style source-only road excluded as an approach-and-depart pickup");
            lane.setLength(.2);check(!TransitEndpointIndex.isTaxiPickupRoad(shortRoad),"short lane also excluded from dynamic pickup mapping");
            ArrayList<Road> pickupCandidates=new ArrayList<>(Arrays.asList(source,shortRoad,tiePickup,pickup));
            GeodeticCalculator pickupDistance=new GeodeticCalculator(DefaultGeographicCRS.WGS84);
            TransitEndpointIndex pickupIndex=new TransitEndpointIndex(pickupCandidates,false,DefaultGeographicCRS.WGS84,
                (a,b)-> {pickupDistance.setStartingGeographicPoint(a.x,a.y);pickupDistance.setDestinationGeographicPoint(b.x,b.y);return pickupDistance.getOrthodromicDistance();},true);
            Road mapped=pickupIndex.nearest(new Coordinate(0,0));check(mapped==pickup,"exact nearest eligible pickup preserves native road-ID tie breaking and rejects closer invalid roads");
            Zone pickupZone=(Zone)unsafe.allocateInstance(Zone.class);pickupZone.setID(98909);zones.zones.put(pickupZone.getID(),pickupZone);
            field(pickupZone,"zoneType",Zone.HUB);
            field(pickupZone,"neighboringDepartureLinks",new ArrayList<Integer>(Arrays.asList(pickup.getID())));field(pickupZone,"neighboringArrivalLinks",new ArrayList<Integer>(Arrays.asList(pickup.getID())));
            pickupZone.setClosestRoad(mapped.getID(),false);pickupZone.setClosestRoad(pickup.getID(),true);
            check(pickupZone.sampleRoad(false)==pickup.getID() && "valid-pickup".equals(pickupZone.getTransitDeterministicTaxiRoadID(false)),"native request sampling and endpoint metadata use the identical corrected pickup road");
            ControlMessageHandler control=(ControlMessageHandler)unsafe.allocateInstance(ControlMessageHandler.class);
            Method generation=ControlMessageHandler.class.getDeclaredMethod("selectTaxiGenerationDepartureRoad",Zone.class);generation.setAccessible(true);
            check(Integer.valueOf(pickup.getID()).equals(generation.invoke(control,pickupZone)),"actual addTaxi endpoint selection equals native request pickup sampling");
            System.out.println("TRANSIT_TAXI_PICKUP_ENDPOINT_VERIFIED=1");
            Road denied=road(98903,new Coordinate(0,0),new Coordinate(100,0),false);roads.roads.put(denied.getID(),denied);
            Lane deniedLane=new DeniedSpawnLaneProbe(98903);denied.addLane(deniedLane);deniedLane.setRoad(denied.getID());deniedLane.setLength(100);deniedLane.setDepartureGeometryUsable(true);deniedLane.addDownStreamLane(98903);
            check("TAXI_ACCESS_DENIED".equals(Vehicle.transitSpawnIneligibility(denied,5.5,4)),"a physically long lane still requires current taxi access");
            QueryMessageHandler query=(QueryMessageHandler)unsafe.allocateInstance(QueryMessageHandler.class);
            ExpensiveZoneProbe zone=(ExpensiveZoneProbe)unsafe.allocateInstance(ExpensiveZoneProbe.class);zone.setID(98900);zones.zones.put(zone.getID(),zone);
            zone.taxiServedPassengers=17;zone.busServedPassengers=23;zone.numberOfLeavedTaxiPassengers=5;zone.numberOfLeavedBusPassengers=7;
            JSONObject q=new JSONObject();q.put("data",Arrays.asList(98900));q.put("fieldMask","[\"dropoffTaxiPassengers\",\"dropoffBusPassengers\",\"leftTaxiPassengers\",\"leftBusPassengers\"]");
            Map masked=(Map)((List)query.getZone(q).get("data")).get(0);
            check(Integer.valueOf(17).equals(masked.get("dropoffTaxiPassengers")) && Integer.valueOf(23).equals(masked.get("dropoffBusPassengers")),"counter mask returns exact values without evaluating expensive metadata");
            Method reason=QueryMessageHandler.class.getDeclaredMethod("transitNullRouteReason",Road.class,Road.class);reason.setAccessible(true);
            Object oldRouting=mets_r.routing.RouteContext.vbr;
            try {
                mets_r.routing.RouteContext.vbr=null;
                check("ROUTING_UNAVAILABLE".equals(reason.invoke(query,shortRoad,shortRoad)),"missing routing engine is never called unreachable");
                mets_r.routing.RouteContext.vbr=(mets_r.routing.VehicleRouting)unsafe.allocateInstance(mets_r.routing.VehicleRouting.class);
                check("ENDPOINT_NOT_ROUTABLE".equals(reason.invoke(query,shortRoad,shortRoad)),"missing endpoint nodes are never called unreachable");
                shortRoad.setDownStreamNode(new mets_r.facility.Node(1));shortRoad.setUpStreamNode(new mets_r.facility.Node(2));
                check("NO_ACCESSIBLE_ROUTE".equals(reason.invoke(query,shortRoad,shortRoad)),"valid exhausted search has explicit typed result");
                MessageClass.OrigRoadDestRoad request=new Gson().fromJson("{\"originRoadId\":\"a\",\"destinationRoadId\":\"b\",\"accessCategory\":\"taxi\"}",MessageClass.OrigRoadDestRoad.class);
                Method error=QueryMessageHandler.class.getDeclaredMethod("transitRouteError",MessageClass.OrigRoadDestRoad.class,String.class);error.setAccessible(true);
                Map row=(Map)error.invoke(query,request,"NO_ACCESSIBLE_ROUTE");
                check("a".equals(row.get("originRoadId")) && "b".equals(row.get("destinationRoadId")) && Integer.valueOf(4).equals(row.get("accessCategory")),"typed route errors preserve pair and taxi access correlation");
                shortRoad.setOrigID("a");shortRoad.setLength(6.6);city.roads.put("a",shortRoad);
                denied.setOrigID("b");denied.setUpStreamNode(new mets_r.facility.Node(3));denied.setDownStreamNode(new mets_r.facility.Node(4));city.roads.put("b",denied);
                Map<String,MessageHandler.CustomizableHandler> handlers=new HashMap<>();handlers.put("routesBwRoads",query::getRoutesBwRoads);field(query,"messageHandlers",handlers);
                JSONObject batch=new JSONObject();batch.put("data","[{\"originRoadId\":\"a\",\"destinationRoadId\":\"a\",\"accessCategory\":\"taxi\"},{\"originRoadId\":\"a\",\"destinationRoadId\":\"b\",\"accessCategory\":\"taxi\"},{\"originRoadId\":\"missing\",\"destinationRoadId\":\"a\",\"accessCategory\":\"taxi\"}]");
                Map mixed=new Gson().fromJson(query.handleMessage("routesBwRoads",batch),Map.class);List mixedRows=(List)mixed.get("data");
                check("partial".equals(mixed.get("status")) && mixedRows.size()==3,"actual query handler retains exact ordered rows for a mixed partial batch");
                check("ok".equals(((Map)mixedRows.get(0)).get("status")) && "NO_ACCESSIBLE_ROUTE".equals(((Map)mixedRows.get(1)).get("errorCode")) && "ENDPOINT_NOT_FOUND".equals(((Map)mixedRows.get(2)).get("errorCode")),"native reachable, exhausted and invalid endpoints remain distinct");
            } finally {mets_r.routing.RouteContext.vbr=(mets_r.routing.VehicleRouting)oldRouting;}
            // A previously moving taxi retains a real departurable checkpoint
            // when its dropoff road is short; do not invent a new nearby anchor.
            Road checkpoint=road(98904,new Coordinate(-100,0),new Coordinate(0,0),true);roads.roads.put(checkpoint.getID(),checkpoint);
            checkpoint.setLength(100);checkpoint.firstLane().setRoad(checkpoint.getID());checkpoint.firstLane().setCoords(checkpoint.getCoords());checkpoint.firstLane().setLength(100);checkpoint.firstLane().addDownStreamLane(98904);
            lane.setLength(.2);shortRoad.setLength(.2);shortRoad.firstVehicle(taxi);shortRoad.lastVehicle(taxi);shortRoad.changeNumberOfVehicles(1);
            field(taxi,"lastDeparturableRoad_",checkpoint);field(taxi,"lastDeparturableRoadExitTick",Math.max(0,ContextCreator.getCurrentTick()-10));field(taxi,"departurableExcursionTicks",10);
            Zone holding=(Zone)unsafe.allocateInstance(Zone.class);holding.setID(98905);taxi.setCurrentCoord(shortRoad.getEndCoord());
            Coordinate pose=new Coordinate(taxi.getCurrentCoord());taxi.reachDestButNotLeave();taxi.becomeAvailableForExternalControl(holding);
            check(taxi.getCurrentCoord().equals3D(pose) && taxi.getLane()==null,"parking at short completed dropoff preserves actual pose");
            taxi.relocation(holding.getID(),checkpoint.getID());
            check(taxi.hasPendingRecovery() && roads.entering.get(taxi.getID())==checkpoint && taxi.getEarliestEntryTick()>ContextCreator.getCurrentTick(),"reused short-road taxi queues existing delayed native checkpoint recovery");
            check(Double.valueOf(0).equals(taxi.getTransitMetrics().get("distanceMeters")),"recovery scheduling fabricates no movement counter");
            Map caps=query.getCapabilities(new JSONObject());check(Integer.valueOf(1).equals(caps.get("transitTaxiSpawnEligibilityVersion")) && Integer.valueOf(1).equals(caps.get("transitRouteErrorVersion")),"feasibility/error capabilities");
            check(Integer.valueOf(1).equals(caps.get("transitTaxiPickupEndpointVersion")),"corrected pickup mapping capability");
        } finally {context.set(null,old);}
        System.out.println("TRANSIT_REACTIVE_FEASIBILITY_VERIFIED=1");
    }
'''
