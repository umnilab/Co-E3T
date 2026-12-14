"""Native endpoint metadata and opt-in one-service reactive taxi lifecycle."""

PROBE_MARKER = "TRANSIT_REACTIVE_FLEET_VERIFIED=1"


def patch_zone_endpoints(sources, once):
    result = dict(sources)
    result["zone"] = once(result["zone"], "\tpublic int sampleRoad(boolean goDest) {", ZONE_METHODS + "\n\tpublic int sampleRoad(boolean goDest) {", "read-only native taxi endpoints")
    start = result["query"].index("\tpublic HashMap<String, Object> getZone(JSONObject jsonMsg) {")
    end = result["query"].index("\n\t// =============================================================", start)
    method = result["query"][start:end]
    method = once(method, '\t\t\t\t\trecord2.put("zoneType", zone.getZoneType());',
        '\t\t\t\t\trecord2.put("zoneType", zone.getZoneType());\n' + ZONE_FIELDS,
        "native endpoint query fields")
    result["query"] = result["query"][:start] + method + result["query"][end:]
    return result


def patch_lifecycle(sources, once):
    result = dict(sources)
    result["message"] = once(result["message"], "Integer passengerCapacity;",
        "Integer passengerCapacity;\n        Boolean retireAfterService;", "reactive creation flag")
    taxi = result["taxi"]
    taxi = once(taxi, "\tprivate int passengerCapacity = 4;", "\tprivate int passengerCapacity = 4;\n" + TAXI_METHODS, "reactive taxi lifecycle")
    taxi = once(taxi, "return this.transitMetrics.snapshot(ContextCreator.getCurrentTick());",
        "return this.transitMetrics.snapshot(this.transitRetired ? this.transitRetirementTick : ContextCreator.getCurrentTick());",
        "freeze lifetime metrics at retirement")
    taxi = once(taxi, "\t\t\t\telse { // charging or join the current zone",
        "\t\t\t\telse if (this.transitRetireAfterService) {\n"
        "\t\t\t\t\tthis.finishTransitRetirement();\n"
        "\t\t\t\t}\n\t\t\t\telse { // charging or join the current zone", "retire after real native dropoff before charging")
    result["taxi"] = taxi
    control = result["control"]
    control = once(control, 'messageHandlers.put("addTaxi", this::addTaxi);',
        'messageHandlers.put("addTaxi", this::addTaxi);\n\t\tmessageHandlers.put("retireTaxi", this::retireTaxi);', "reactive retirement endpoint")
    control = once(control, "v.setPassengerCapacity(req.resolvedPassengerCapacity());",
        "v.setPassengerCapacity(req.resolvedPassengerCapacity());\n"
        "\t\t\t\t\tv.setTransitRetireAfterService(Boolean.TRUE.equals(req.retireAfterService));", "apply reactive creation flag")
    start = control.index("private HashMap<String, Object> addTaxi(JSONObject jsonMsg)")
    end = control.index("private HashMap<String, Object> addBus(", start)
    method = control[start:end]
    method = once(method, 'record.put("passengerCapacity", req.resolvedPassengerCapacity());',
        'record.put("passengerCapacity", req.resolvedPassengerCapacity());\n'
        '\t\t\t\trecord.put("retireAfterService", Boolean.TRUE.equals(req.retireAfterService));\n'
        '\t\t\t\trecord.put("createdTick", ContextCreator.getCurrentTick());\n'
        '\t\t\t\trecord.put("departureRoadId", departureRoad.getOrigID());', "reactive creation provenance")
    control = control[:start] + method + control[end:]
    start = control.index("private HashMap<String, Object> dispatchTaxi(JSONObject jsonMsg)")
    end = control.index("\n\tprivate boolean isTaxiChargingOrOnChargingTrip", start)
    method = control[start:end]
    method = once(method, "ElectricTaxi veh = (ElectricTaxi) publicVehicle;",
        "ElectricTaxi veh = (ElectricTaxi) publicVehicle;\n"
        "\t\t\t\tif (veh.isTransitRetired() || (veh.isTransitRetireAfterService() && veh.hasPassengerAssignments())) {\n"
        "\t\t\t\t\trecord.put(\"status\", \"error\"); record.put(\"errorCode\", \"REACTIVE_TAXI_UNAVAILABLE\");\n"
        "\t\t\t\t\trecord.put(\"message\", \"One-service taxi is retired or already assigned\"); jsonData.add(record); continue;\n"
        "\t\t\t\t}", "prevent one-service taxi reuse before removing pending request")
    control = control[:start] + method + control[end:]
    control = once(control, "\tprivate HashMap<String, Object> addTaxi(JSONObject jsonMsg) {", RETIRE_HANDLER + "\n\tprivate HashMap<String, Object> addTaxi(JSONObject jsonMsg) {", "safe idle retirement control")
    result["control"] = control
    query = result["query"]
    query = once(query, 'record2.put("idleParked", taxi.isTransitIdleParked());',
        'record2.put("idleParked", taxi.isTransitIdleParked());\n'
        '\t\t\t\t\trecord2.put("retireAfterService", taxi.isTransitRetireAfterService());\n'
        '\t\t\t\t\trecord2.put("retired", taxi.isTransitRetired());\n'
        '\t\t\t\t\trecord2.put("retirementTick", taxi.getTransitRetirementTick());', "reactive lifecycle query")
    query = once(query, 'jsonObj.put("taxiIdleParkingVersion", 1);',
        'jsonObj.put("taxiIdleParkingVersion", 1);\n\t\tjsonObj.put("transitZoneEndpointVersion", 1);\n\t\tjsonObj.put("transitReactiveFleetVersion", 1);', "reactive capabilities")
    result["query"] = query
    return result


ZONE_METHODS = r'''
    private Road transitEndpointRoad(Integer id) {
        return id == null || ContextCreator.getRoadContext() == null ? null : ContextCreator.getRoadContext().get(id);
    }
    public String getTransitClosestRoadID(boolean destination) {
        Road road = transitEndpointRoad(this.getClosestRoad(destination));
        return road == null ? null : road.getOrigID();
    }
    public java.util.List<String> getTransitEndpointRoadIDs(boolean destination) {
        java.util.ArrayList<String> result = new java.util.ArrayList<String>();
        java.util.List<Integer> links = this.getNeighboringLinks(destination);
        if (links != null) for (Integer id : links) {
            Road road = transitEndpointRoad(id);
            if (road != null) result.add(road.getOrigID());
        }
        return result;
    }
    /** Mirrors deterministic sampleRoad without consuming random state. */
    public String getTransitDeterministicTaxiRoadID(boolean destination) {
        Road road = getTransitDeterministicTaxiRoad(destination);
        return road == null ? null : road.getOrigID();
    }
    private Road getTransitDeterministicTaxiRoad(boolean destination) {
        java.util.List<Integer> links = this.getNeighboringLinks(destination);
        boolean closest = this.zoneType == Zone.HUB || !GlobalVariables.DEMAND_DIFFUSION;
        if (!closest && links != null && links.size() > 1) return null;
        Integer candidate = closest ? this.getClosestRoad(destination)
            : links == null || links.isEmpty() ? null : links.get(0);
        Road road = transitEndpointRoad(candidate);
        if (road != null && (destination ? road.canBeTripDestination() : road.canBeTripOrigin())) return road;
        if (links != null) for (Integer id : links) {
            road = transitEndpointRoad(id);
            if (road != null && (destination ? road.canBeTripDestination() : road.canBeTripOrigin())) return road;
        }
        return null;
    }
    public String getTransitTaxiSpawnIneligibleReason() {
        Road road = getTransitDeterministicTaxiRoad(false);
        if (road == null) return "NON_DETERMINISTIC_OR_MISSING_ENDPOINT";
        return mets_r.mobility.Vehicle.transitSpawnIneligibility(road,
            GlobalVariables.DEFAULT_VEHICLE_LENGTH, mets_r.facility.LaneAccessControl.TAXI);
    }
'''

ZONE_FIELDS = r'''
                    record2.put("departureRoadId", zone.getTransitClosestRoadID(false));
                    record2.put("arrivalRoadId", zone.getTransitClosestRoadID(true));
                    record2.put("departureRoadIds", zone.getTransitEndpointRoadIDs(false));
                    record2.put("arrivalRoadIds", zone.getTransitEndpointRoadIDs(true));
                    record2.put("taxiSpawnRoadId", zone.getTransitDeterministicTaxiRoadID(false));
                    record2.put("taxiPickupRoadId", zone.getTransitDeterministicTaxiRoadID(false));
                    record2.put("taxiDropoffRoadId", zone.getTransitDeterministicTaxiRoadID(true));
                    record2.put("taxiEndpointDeterministic", zone.getTransitDeterministicTaxiRoadID(false) != null && zone.getTransitDeterministicTaxiRoadID(true) != null);
                    record2.put("taxiSpawnEligible", zone.getTransitTaxiSpawnIneligibleReason() == null);
                    record2.put("taxiSpawnIneligibleReason", zone.getTransitTaxiSpawnIneligibleReason());
                    record2.put("taxiSpawnVehicleLengthMeters", GlobalVariables.DEFAULT_VEHICLE_LENGTH);
'''

TAXI_METHODS = r'''
    private boolean transitRetireAfterService = false;
    private boolean transitRetired = false;
    private int transitRetirementTick;
    public void setTransitRetireAfterService(boolean enabled) { this.transitRetireAfterService = enabled; }
    public boolean isTransitRetireAfterService() { return this.transitRetireAfterService; }
    public boolean isTransitRetired() { return this.transitRetired; }
    public Integer getTransitRetirementTick() { return this.transitRetired ? Integer.valueOf(this.transitRetirementTick) : null; }
    public void retireTransitTaxiIfIdle() {
        if (this.transitRetired) return;
        if (!this.transitRetireAfterService) throw new IllegalStateException("Taxi is not an opt-in reactive taxi");
        if (this.hasPassengerAssignments() || this.getPassNum() != 0 || this.onChargingRoute_
                || !(this.getState() == Vehicle.PARKING
                    || this.getState() == Vehicle.NONE_OF_THE_ABOVE && (!this.isOnRoad() || this.isDormantOnRoad())))
            throw new IllegalStateException("Reactive taxi is not empty and idle");
        this.finishTransitRetirement();
    }
    private void finishTransitRetirement() {
        if (this.transitRetired) return;
        if (this.hasPassengerAssignments() || this.getPassNum() != 0 || this.onChargingRoute_)
            throw new IllegalStateException("Cannot retire active passenger or charging work");
        this.transitRetirementTick = ContextCreator.getCurrentTick();
        if (this.getState() == Vehicle.PARKING)
            this.releaseParkingSpot(ContextCreator.getZoneContext().get(this.getCurrentZone()));
        ContextCreator.getVehicleContext().removeAvailableTaxiFromAllZones(this);
        ContextCreator.getVehicleContext().removeRelocationTaxiFromAllZones(this);
        ContextCreator.getRoadContext().removeVehicleFromEnteringQueues(this);
        this.leaveNetwork();
        this.setState(Vehicle.NONE_OF_THE_ABOVE);
        this.transitRetired = true;
    }
'''

RETIRE_HANDLER = r'''
    private HashMap<String, Object> retireTaxi(JSONObject jsonMsg) {
        HashMap<String, Object> answer = new HashMap<String, Object>();
        ArrayList<Object> rows = new ArrayList<Object>();
        try {
            Collection<Integer> ids = new Gson().fromJson(jsonMsg.get("data").toString(), new TypeToken<Collection<Integer>>() {}.getType());
            for (Integer id : ids) {
                HashMap<String, Object> row = new HashMap<String, Object>(); row.put("taxiId", id);
                try {
                    ElectricTaxi taxi = ContextCreator.getVehicleContext().getTaxi(id);
                    if (taxi == null) throw new IllegalArgumentException("Taxi not found");
                    taxi.retireTransitTaxiIfIdle();
                    row.put("retired", taxi.isTransitRetired()); row.put("retirementTick", taxi.getTransitRetirementTick());
                    row.put("transitMetrics", taxi.getTransitMetrics()); row.put("energyConsumed", taxi.getTotalConsume());
                    row.put("status", "ok");
                } catch (Exception error) { row.put("status", "error"); row.put("message", error.getMessage()); }
                rows.add(row);
            }
            answer.put("data", rows); answer.put("status", "ok");
        } catch (Exception error) { answer.put("status", "error"); answer.put("message", error.getMessage()); }
        return answer;
    }
'''


def extend_probe(probe, once):
    probe = once(probe, "    static void verifyIdleLane(Unsafe unsafe) throws Exception {",
                 PROBE + "\n    static void verifyIdleLane(Unsafe unsafe) throws Exception {", "reactive probe definition")
    return once(probe, "        verifyIdleParking(unsafe);", "        verifyIdleParking(unsafe);\n        verifyReactiveFleet(unsafe);", "reactive probe invocation")


PROBE = r'''
    static void verifyReactiveFleet(Unsafe unsafe) throws Exception {
        Field context=ContextCreator.class.getDeclaredField("mainContext");context.setAccessible(true);Object old=context.get(null);
        int oldTick=ContextCreator.initTick; boolean oldDiffusion=GlobalVariables.DEMAND_DIFFUSION;
        try {
            ProbeRoadContext roads=(ProbeRoadContext)unsafe.allocateInstance(ProbeRoadContext.class);roads.roads=new HashMap<>();roads.entering=new HashMap<>();
            ProbeZoneContext zones=(ProbeZoneContext)unsafe.allocateInstance(ProbeZoneContext.class);zones.zones=new HashMap<>();
            ProbeVehicleContext vehicles=(ProbeVehicleContext)unsafe.allocateInstance(ProbeVehicleContext.class);
            context.set(null,Proxy.newProxyInstance(Context.class.getClassLoader(),new Class[]{Context.class},(p,m,a)-> {
                if(m.getName().equals("findContext")) {if("RoadContext".equals(a[0]))return roads;if("ZoneContext".equals(a[0]))return zones;if("VehicleContext".equals(a[0]))return vehicles;}return null;}));
            Road departure=road(98801,new Coordinate(0,0),new Coordinate(100,0),true);
            departure.firstLane().setRoad(departure.getID());departure.firstLane().setCoords(departure.getCoords());departure.firstLane().setLength(100);
            departure.firstLane().addDownStreamLane(departure.firstLane().getID());roads.roads.put(departure.getID(),departure);
            Road arrival=road(98802,new Coordinate(100,0),new Coordinate(200,0),true);roads.roads.put(arrival.getID(),arrival);
            arrival.firstLane().setRoad(arrival.getID());arrival.firstLane().addUpStreamLane(arrival.firstLane().getID());
            Zone zone=(Zone)unsafe.allocateInstance(Zone.class);zone.setID(98800);zones.zones.put(zone.getID(),zone);
            field(zone,"neighboringDepartureLinks",new ArrayList<Integer>(java.util.Arrays.asList(departure.getID())));
            field(zone,"neighboringArrivalLinks",new ArrayList<Integer>(java.util.Arrays.asList(arrival.getID())));
            field(zone,"parkingVehicleStock",new AtomicInteger(1));field(zone,"futureSupply",new AtomicInteger(0));
            zone.setClosestRoad(departure.getID(),false);zone.setClosestRoad(arrival.getID(),true);
            GlobalVariables.DEMAND_DIFFUSION=false;
            check(departure.getOrigID().equals(zone.getTransitDeterministicTaxiRoadID(false)),"query departure equals native deterministic request/spawn endpoint");
            check(arrival.getOrigID().equals(zone.getTransitDeterministicTaxiRoadID(true)),"query arrival equals native deterministic dropoff endpoint");
            check(zone.sampleRoad(false)==departure.getID() && zone.sampleRoad(true)==arrival.getID(),"endpoint metadata matches actual native sampling");
            QueryMessageHandler query=(QueryMessageHandler)unsafe.allocateInstance(QueryMessageHandler.class);JSONObject q=new JSONObject();q.put("data",java.util.Arrays.asList(98800));
            q.put("fieldMask","[\"departureRoadId\",\"arrivalRoadId\",\"taxiSpawnRoadId\",\"taxiPickupRoadId\"]");
            Map row=(Map)((List)query.getZone(q).get("data")).get(0);
            check(departure.getOrigID().equals(row.get("taxiSpawnRoadId")) && row.size()==(row.containsKey("status") ? 6 : 5),"endpoint fields are independently maskable: " + row);
            ElectricTaxi taxi=idleFixture(unsafe,98803,6,departure,0);taxi.setCurrentZone(zone.getID());taxi.setState(Vehicle.PARKING);
            taxi.setTransitRetireAfterService(true);departure.firstVehicle(taxi);departure.lastVehicle(taxi);departure.changeNumberOfVehicles(1);
            ContextCreator.initTick=(int)RepastEssentials.GetTickCount()-150;
            taxi.retireTransitTaxiIfIdle();Map metrics=taxi.getTransitMetrics();
            check(taxi.isTransitRetired() && !taxi.isOnRoad() && taxi.getLane()==null && Integer.valueOf(150).equals(taxi.getTransitRetirementTick()),"reactive retirement removes real lane/network membership");
            check(zone.getParkingVehicleStock()==0 && roads.entering.isEmpty(),"retirement releases parking and queued entry once");
            ContextCreator.initTick=(int)RepastEssentials.GetTickCount()-1150;
            taxi.retireTransitTaxiIfIdle();check(metrics.equals(taxi.getTransitMetrics()),"retirement freezes counters and vacant time, idempotently");
            ElectricTaxi ordinary=idleFixture(unsafe,98804,6,departure,0);ordinary.setState(Vehicle.PARKING);
            boolean rejected=false;try{ordinary.retireTransitTaxiIfIdle();}catch(IllegalStateException expected){rejected=true;}
            check(rejected && !ordinary.isTransitRetired(),"ordinary fleet taxi cannot be retired by reactive endpoint");
            MessageClass.AddTaxiToZone configured=new Gson().fromJson("{\"retireAfterService\":true,\"passengerCapacity\":6}",MessageClass.AddTaxiToZone.class);
            check(Boolean.TRUE.equals(configured.retireAfterService),"JSON one-service creation flag");
            Map caps=query.getCapabilities(new JSONObject());check(Integer.valueOf(1).equals(caps.get("transitZoneEndpointVersion")) && Integer.valueOf(1).equals(caps.get("transitReactiveFleetVersion")),"reactive capabilities advertised");
        } finally {context.set(null,old);ContextCreator.initTick=oldTick;GlobalVariables.DEMAND_DIFFUSION=oldDiffusion;}
        System.out.println("TRANSIT_REACTIVE_FLEET_VERIFIED=1");
    }
'''
