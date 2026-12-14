"""Native, exogenous observed bus service with real passenger lifecycle events."""

PROBE_MARKER = "TRANSIT_OBSERVED_BUS_VERIFIED=1"


def patch_observed_bus(sources, replace_once):
    sources["message"] = replace_once(sources["message"],
        "    class OriginDestNumMaxW{\n        String routeName;",
        "    class OriginDestNumMaxW{\n        String routeName;\n        String observedRunId;", "optional observed run binding")
    sources["control"] = replace_once(sources["control"],
        "\t\t\t\t\tif(z1 != null && z2 != null && match != null) {",
        "\t\t\t\t\tif(z1 != null && z2 != null && match != null && mets_r.mobility.TransitObservedBus.validRequestBinding(\n"
        "                        zoneIDOrigDestRouteNameNum.observedRunId, match.routeID, z1.getID(), z2.getID())) {",
        "validate observed run route and actual stop subset before creating request")
    sources["control"] = replace_once(sources["control"],
        "\t\t\t\t\t\tp.setBusRoute(match.routeID);",
        "\t\t\t\t\t\tp.setBusRoute(match.routeID);\n"
        "                        mets_r.mobility.TransitObservedBus.bindRequest(p.getID(), zoneIDOrigDestRouteNameNum.observedRunId);",
        "retain exact requested source run")
    sources["control"] = replace_once(sources["control"],
        "\t\t\t\t\tPendingBusRequestRef ref = findAndRemovePendingBusRequest(busIDReqID.requestId);",
        "                    if (veh.isObservedTransitSupply()) {\n"
        "                        record2.put(\"status\", \"error\");\n"
        "                        record2.put(\"message\", \"Observed buses board pending stop queues; use addBusRequests with observedRunId, not explicit assignment\");\n"
        "                        jsonData.add(record2); continue;\n"
        "                    }\n"
        "\t\t\t\t\tPendingBusRequestRef ref = findAndRemovePendingBusRequest(busIDReqID.requestId);",
        "reject unsupported explicit observed reservations without removing pending passengers")
    sources["bus"] = replace_once(sources["bus"],
        "\tprivate int servableBoardStopIndex(Request p) {",
        "\tprivate int servableBoardStopIndex(Request p) {\n"
        "        if (p != null && !TransitObservedBus.accepts(this.getID(), p.getID())) return -1;",
        "all native bus assignment and boarding paths honor observed run binding")
    sources["bus"] = replace_once(sources["bus"],
        "this.transitLifecycle().pickup(p, this.getRouteID(), ContextCreator.bus_schedule.getRouteName(this.getRouteID()), ContextCreator.getCurrentTick());",
        "this.transitLifecycle().pickup(p, this.getRouteID(), ContextCreator.bus_schedule.getRouteName(this.getRouteID()), ContextCreator.getCurrentTick(), TransitObservedBus.activeRunId(this.getID()));",
        "journal actual source run at native pickup")
    sources["control"] = replace_once(sources["control"],
        'messageHandlers.put("addBusRun", this::addBusRun);',
        'messageHandlers.put("addBusRun", this::addBusRun);\n'
        '\t\tmessageHandlers.put("addObservedBusRuns", mets_r.mobility.TransitObservedBus::addRuns);',
        "observed bus control registration")
    sources["vehicle_context"] = replace_once(sources["vehicle_context"],
        "\t\t\tsortedArrivals.clear();\n\t\t}\n\t}\n\n\tprivate static int transferPriority",
        "\t\t\tsortedArrivals.clear();\n\t\t}\n\t\tTransitObservedBus.step();\n\t}\n\n\tprivate static int transferPriority",
        "observed service after physical arrivals at every native tick")
    sources["zone"] = replace_once(sources["zone"],
        "\tpublic int servePassengerByBus(ElectricBus b) {",
        "\tpublic void flushObservedBusRequests() {\n"
        "\t\tjava.util.ArrayList<Request> pending = new java.util.ArrayList<Request>();\n"
        "\t\tfor (Request p = this.toAddRequestForBus.poll(); p != null; p = this.toAddRequestForBus.poll()) pending.add(p);\n"
        "\t\tpending.sort((a,b) -> Integer.compare(a.getID(), b.getID()));\n"
        "\t\tfor (Request p : pending) this.addBusPass(p);\n\t}\n\n"
        "\tpublic int servePassengerByBus(ElectricBus b) {",
        "flush bus-only queue at observed stop events")
    sources["bus"] = replace_once(sources["bus"], "\tpublic int getPassNum() {", BUS_METHODS + "\n\tpublic int getPassNum() {",
                                  "off-lane observed bus lifecycle adapter")
    # No ordinary reachDest/road movement/charging path is entered by observed buses.
    sources["bus"] = replace_once(sources["bus"], "\tpublic void updateBatteryLevel() {",
        "\tpublic void updateBatteryLevel() {\n\t\tif (this.observedTransitSupply) { this.tickConsume = 0; return; }",
        "observed bus energy is unmodeled")
    sources["bus"] = replace_once(sources["bus"], "\tpublic void goCharging(int chargerType) {",
        "\tpublic void goCharging(int chargerType) {\n\t\tif (this.observedTransitSupply) throw new IllegalStateException(\"Observed bus charging is not modeled\");",
        "prevent observed supply charging side effects")
    sources["query"] = replace_once(sources["query"], '\t\t\t\t\trecord2.put("passengerCount", bus.getPassNum());',
        '\t\t\t\t\trecord2.put("passengerCount", bus.getPassNum());\n'
        '\t\t\t\t\trecord2.put("observedService", mets_r.mobility.TransitObservedBus.metadata(bus.getID()));',
        "observed supply identity and provenance query")
    sources["query"] = replace_once(sources["query"], '\t\t\t\t\trecord2.put("energyConsumed", bus.getTotalConsume());',
        '\t\t\t\t\trecord2.put("energyConsumed", bus.isObservedTransitSupply() ? null : bus.getTotalConsume());\n'
        '\t\t\t\t\tif (bus.isObservedTransitSupply()) record2.put("battery", null);',
        "avoid invented observed-bus energy measurements")
    sources["query"] = replace_once(sources["query"],
        "    private void addElectricVehicleFields(HashMap<String, Object> record, ElectricVehicle vehicle) {",
        "    private void addElectricVehicleFields(HashMap<String, Object> record, ElectricVehicle vehicle) {\n"
        "        if (vehicle instanceof ElectricBus && ((ElectricBus)vehicle).isObservedTransitSupply()) {\n"
        "            record.put(\"battery\", null); record.put(\"totalEnergyConsumed\", null);\n"
        "            record.put(\"tripNumber\", null);\n"
        "            record.put(\"observedService\", mets_r.mobility.TransitObservedBus.metadata(vehicle.getID())); return;\n"
        "        }",
        "generic observed vehicle queries preserve unmodeled energy")
    sources["query"] = replace_once(sources["query"], 'jsonObj.put("transitIntermodalVersion", 1);',
        'jsonObj.put("transitIntermodalVersion", 1);\n\t\tjsonObj.put("transitObservedBusVersion", 1);',
        "observed bus capability")
    return sources


BUS_METHODS = r'''
    private boolean observedTransitSupply = false;
    public boolean isObservedTransitSupply() { return this.observedTransitSupply; }
    public void beginObservedTransitRun(OneBusSchedule schedule, int capacity) {
        if (this.isOnRoad() || this.getPassNum() != 0)
            throw new IllegalStateException("Observed run requires an off-lane, empty bus");
        this.observedTransitSupply = true;
        this.updateSchedule(schedule);
        this.numSeat = capacity;
        this.setState(Vehicle.BUS_TRIP);
    }
    public void observedTransitArrival(int index) {
        if (!this.observedTransitSupply || this.isOnRoad()) throw new IllegalStateException("Not an observed bus");
        this.nextStop = index + 1;
        this.setOriginID(this.stopZones.get(index));
        this.setDestID(this.stopZones.get(index));
        this.dropOffPassenger(index);
    }
    public void observedTransitBoard(int index) {
        if (!this.observedTransitSupply || this.isOnRoad()) throw new IllegalStateException("Not an observed bus");
        this.nextStop = index + 1;
        Zone stop = ContextCreator.getZoneContext().get(this.stopZones.get(index));
        stop.flushObservedBusRequests();
        stop.servePassengerByBus(this);
    }
    public void endObservedTransitRun() {
        if (this.getPassNum() != 0) throw new IllegalStateException("Observed run ended with onboard passengers");
        this.routeID = -1;
        this.setState(Vehicle.PARKING);
        this.setSpeed(0);
    }
    public void positionObservedTransit(com.vividsolutions.jts.geom.Coordinate pose, double speed, double bearing) {
        this.setPreviousEpochCoord(this.getCurrentCoord());
        this.setCurrentCoord(pose);
        this.setSpeed(speed);
        this.setBearing(bearing);
    }
'''


SOURCE = r'''
package mets_r.mobility;

import java.util.*;
import com.google.gson.Gson;
import com.google.gson.reflect.TypeToken;
import com.vividsolutions.jts.geom.Coordinate;
import org.geotools.geometry.jts.JTS;
import org.json.simple.JSONObject;
import mets_r.ContextCreator;
import mets_r.GlobalVariables;
import mets_r.data.input.OneBusSchedule;
import mets_r.data.input.SumoXML;
import mets_r.facility.Road;

/** Exogenous observed supply; passengers and their capacity constraints are native. */
public final class TransitObservedBus {
    private static final TreeMap<String, TransitObservedBus> bySource = new TreeMap<>();
    private static final HashMap<Integer, TransitObservedBus> byBus = new HashMap<>();
    private static final HashMap<String, Run> byRun = new HashMap<>();
    private static final HashMap<Integer, String> requestRuns = new HashMap<>();
    private static long epoch = Long.MIN_VALUE;
    private static int lastTick = Integer.MIN_VALUE;
    private final ElectricBus bus;
    private final String sourceId;
    private final int capacity, maxGap;
    private final boolean transformed;
    private final ArrayList<Run> runs = new ArrayList<>();
    private final HashSet<String> runIds = new HashSet<>();
    private int runIndex = 0, stopIndex = 0, pointIndex = 0;
    private boolean began = false, arrived = false, positionAvailable = false;

    public static final class Input {
        public String sourceVehicleId;
        public Integer passengerCapacity, maxInterpolationGapTicks;
        public Boolean transformCoordinates;
        public ArrayList<RunInput> runs;
    }
    public static final class RunInput {
        public String sourceRunId, routeName, sourceKind;
        public ArrayList<Integer> stopZoneIds, arrivalTicks, departureTicks;
        public ArrayList<ArrayList<Double>> trajectory;
    }
    private static final class Point {
        final int tick;
        final Coordinate pose;
        final double x,y;
        Point(int tick, double x, double y, boolean transformed) throws Exception {
            this.tick=tick; this.x=x; this.y=y; this.pose=new Coordinate(x,y,0);
            if (transformed) JTS.transform(this.pose,this.pose,SumoXML.getData(GlobalVariables.NETWORK_FILE).transform);
            require(Double.isFinite(this.pose.x) && Double.isFinite(this.pose.y), "Transformed trajectory coordinates must be finite");
        }
    }
    private static final class Run {
        final String sourceRunId, routeName, sourceKind;
        final int[] arrivals, departures;
        final ArrayList<Point> points;
        final OneBusSchedule schedule;
        Run(String id,String routeName,String sourceKind,int[] arrivals,int[] departures,ArrayList<Point> points,OneBusSchedule schedule) {
            this.sourceRunId=id;this.routeName=routeName;this.arrivals=arrivals;this.departures=departures;
            this.points=points;this.schedule=schedule;this.sourceKind=sourceKind;
        }
        int start() {return this.arrivals[0];}
        int end() {return this.departures[this.departures.length-1];}
    }
    private TransitObservedBus(Input input, ArrayList<Run> validated) {
        this.sourceId=input.sourceVehicleId; this.capacity=input.passengerCapacity;
        this.maxGap=input.maxInterpolationGapTicks;this.transformed=input.transformCoordinates;
        Run first=validated.get(0);
        this.bus=new ElectricBus(first.schedule.routeID,first.schedule.stopZones,first.schedule.departureTime);
        // An observed bus never receives a native traffic-lane activity plan.
        this.bus.beginObservedTransitRun(first.schedule,this.capacity);
        this.bus.endObservedTransitRun();
        this.bus.positionObservedTransit(new Coordinate(first.points.get(0).pose),0,0);
        ContextCreator.getVehicleContext().add(this.bus);
        ContextCreator.getVehicleContext().registerBus(this.bus);
        this.append(validated);
    }
    private void append(ArrayList<Run> added) {
        for(Run run:added) {this.runs.add(run);this.runIds.add(run.sourceRunId);byRun.put(run.sourceRunId,run);}
    }
    private static void currentEpoch() {
        long next=ContextCreator.getRunEpoch();
        if(next!=epoch) {bySource.clear();byBus.clear();byRun.clear();requestRuns.clear();lastTick=Integer.MIN_VALUE;epoch=next;}
    }
    public static synchronized boolean validRequestBinding(String runId,int routeId,int origin,int destination) {
        currentEpoch();if(runId==null)return true;Run run=byRun.get(runId);
        if(run==null || run.schedule.routeID!=routeId)return false;
        int from=run.schedule.stopZones.indexOf(origin),to=run.schedule.stopZones.indexOf(destination);
        return from>=0 && to>from && run.departures[from]>=ContextCreator.getCurrentTick();
    }
    public static synchronized void bindRequest(int requestId,String runId) {
        currentEpoch();if(runId!=null)requestRuns.put(requestId,runId);
    }
    public static synchronized String activeRunId(int busId) {
        currentEpoch();TransitObservedBus service=byBus.get(busId);
        return service!=null && service.began ? service.runs.get(service.runIndex).sourceRunId : null;
    }
    public static synchronized boolean accepts(int busId,int requestId) {
        currentEpoch();String wanted=requestRuns.get(requestId);
        return wanted==null || wanted.equals(activeRunId(busId));
    }
    private static void require(boolean condition,String message) {
        if(!condition) throw new IllegalArgumentException(message);
    }
    private static ArrayList<Run> validate(Input input,TransitObservedBus existing) throws Exception {
        require(input!=null && input.sourceVehicleId!=null && !input.sourceVehicleId.trim().isEmpty()
                && input.sourceVehicleId.length()<=256,"sourceVehicleId is required (at most256 characters)");
        if(input.passengerCapacity==null) input.passengerCapacity=40;
        require(input.passengerCapacity>=1 && input.passengerCapacity<=200,"passengerCapacity must be1..200");
        require(input.maxInterpolationGapTicks!=null && input.maxInterpolationGapTicks>=1,"maxInterpolationGapTicks must be positive");
        require(input.transformCoordinates!=null,"transformCoordinates must explicitly identify coordinate basis");
        require(input.runs!=null && !input.runs.isEmpty() && input.runs.size()<=1000,"runs must contain1..1000 records");
        if(existing!=null) require(existing.capacity==input.passengerCapacity && existing.maxGap==input.maxInterpolationGapTicks
                && existing.transformed==input.transformCoordinates,"Cannot change an observed vehicle's creation settings");
        int previous=existing==null ? ContextCreator.getCurrentTick() : existing.runs.get(existing.runs.size()-1).end();
        HashSet<String> ids=new HashSet<>();if(existing!=null)ids.addAll(existing.runIds);
        ArrayList<Run> result=new ArrayList<>();
        for(RunInput raw:input.runs) {
            require(raw!=null && raw.sourceRunId!=null && !raw.sourceRunId.trim().isEmpty() && ids.add(raw.sourceRunId)
                    && !byRun.containsKey(raw.sourceRunId),"sourceRunId must be present and globally unique in this simulation");
            if(raw.sourceKind==null)raw.sourceKind="gps";
            require("gps".equals(raw.sourceKind) || "timetable".equals(raw.sourceKind),"sourceKind must be gps or timetable");
            int route=raw.routeName==null ? -1 : ContextCreator.bus_schedule.getRouteID(raw.routeName);
            require(route>=0,"Unknown observed route: "+raw.routeName);
            ArrayList<Integer> full=ContextCreator.bus_schedule.getStopZones(route);
            ArrayList<Integer> stops=raw.stopZoneIds==null ? new ArrayList<>(full) : new ArrayList<>(raw.stopZoneIds);
            require(stops.size()>=2 && new HashSet<>(stops).size()==stops.size(),"Observed run needs at least two unique ordered stops");
            require(raw.arrivalTicks!=null && raw.departureTicks!=null && stops.size()==raw.arrivalTicks.size()
                    && stops.size()==raw.departureTicks.size(),"One arrival and departure tick is required per observed stop");
            ArrayList<Road> roads=new ArrayList<>();int previousIndex=-1;
            int[] arrivals=new int[stops.size()], departures=new int[stops.size()];
            for(int i=0;i<stops.size();i++) {
                int original=full.indexOf(stops.get(i));
                require(original>previousIndex,"Observed stops must be an ordered subset of the named route");previousIndex=original;
                require(raw.arrivalTicks.get(i)!=null && raw.departureTicks.get(i)!=null,"Stop ticks cannot be null");
                arrivals[i]=raw.arrivalTicks.get(i);departures[i]=raw.departureTicks.get(i);
                require(arrivals[i]>=0 && departures[i]>=arrivals[i] && (i==0 || arrivals[i]>=departures[i-1]),"Stop times must be chronological with nonnegative dwell");
                Road road=ContextCreator.bus_schedule.getStopRoad(route,original);
                require(road!=null && ContextCreator.getZoneContext().get(stops.get(i))!=null,"Observed stop has no native zone/road");roads.add(road);
            }
            require(arrivals[0]>ContextCreator.getCurrentTick() && arrivals[0]>=previous,"Observed vehicle runs must be future and nonoverlapping");
            previous=departures[departures.length-1];
            require(raw.trajectory!=null && raw.trajectory.size()>=2 && raw.trajectory.size()<=100000,"A bounded observed trajectory is required");
            ArrayList<Point> points=new ArrayList<>();int last=-1;
            for(ArrayList<Double> point:raw.trajectory) {
                require(point!=null && point.size()==3,"Trajectory records are [tick,x,y]");
                for(Double number:point)require(number!=null && Double.isFinite(number),"Trajectory values must be finite");
                double t=point.get(0);require(t>=0 && t<=Integer.MAX_VALUE && t==Math.rint(t),"Trajectory ticks must be nonnegative integers");
                int tick=(int)t;require(tick>last,"Trajectory times must strictly increase");
                require(last<0 || tick-last<=input.maxInterpolationGapTicks,"Trajectory gap exceeds declared interpolation bound; split/exclude this run");last=tick;
                if(!input.transformCoordinates)require(Math.abs(point.get(1))<=180 && Math.abs(point.get(2))<=90,"Native coordinates must be longitude/latitude");
                points.add(new Point(tick,point.get(1),point.get(2),input.transformCoordinates));
            }
            require(points.get(0).tick<=arrivals[0] && points.get(points.size()-1).tick>=previous,"Stop service must be bounded by observed trajectory; no extrapolation");
            result.add(new Run(raw.sourceRunId,raw.routeName,raw.sourceKind,arrivals,departures,points,
                new OneBusSchedule(route,stops,new ArrayList<>(raw.departureTicks),roads)));
        }
        return result;
    }
    public static synchronized HashMap<String,Object> addRuns(JSONObject message) {
        currentEpoch();HashMap<String,Object> answer=new HashMap<>();ArrayList<Object> data=new ArrayList<>();
        try {
            require(message.containsKey("data"),"data is required");
            Collection<Input> inputs=new Gson().fromJson(message.get("data").toString(),new TypeToken<Collection<Input>>(){}.getType());
            require(inputs!=null && !inputs.isEmpty(),"At least one observed vehicle record is required");
            for(Input input:inputs) {
                HashMap<String,Object> row=new HashMap<>();
                row.put("sourceVehicleId",input==null?null:input.sourceVehicleId);
                try {
                    TransitObservedBus existing=input==null?null:bySource.get(input.sourceVehicleId);
                    ArrayList<Run> runs=validate(input,existing);
                    if(existing==null) {
                        existing=new TransitObservedBus(input,runs);bySource.put(input.sourceVehicleId,existing);byBus.put(existing.bus.getID(),existing);
                    } else existing.append(runs);
                    ArrayList<String> added=new ArrayList<>();for(Run run:runs)added.add(run.sourceRunId);
                    row.put("busId",existing.bus.getID());row.put("addedRunIds",added);row.put("status","ok");
                } catch(Exception error) {if(!(error instanceof IllegalArgumentException))error.printStackTrace();row.put("status","error");row.put("message",error.toString());}
                data.add(row);
            }
            answer.put("data",data);answer.put("status","ok");
        } catch(Exception error) {answer.put("status","error");answer.put("message",error.toString());}
        return answer;
    }
    public static synchronized void step() {
        currentEpoch();int tick=ContextCreator.getCurrentTick();if(tick==lastTick)return;
        if(tick<lastTick)throw new IllegalStateException("Observed replay clock moved backwards");lastTick=tick;
        for(TransitObservedBus service:bySource.values())service.advance(tick);
    }
    private void advance(int tick) {
        this.positionAvailable=false;
        while(this.runIndex<this.runs.size()) {
            Run run=this.runs.get(this.runIndex);
            if(tick<run.start())return;
            if(!this.began) {
                if(tick!=run.start())throw new IllegalStateException("Skipped observed run start tick");
                this.bus.beginObservedTransitRun(run.schedule,this.capacity);this.began=true;this.stopIndex=0;this.pointIndex=0;this.arrived=false;
            }
            while(this.stopIndex<run.arrivals.length) {
                if(tick<run.arrivals[this.stopIndex])break;
                if(!this.arrived) {
                    if(tick!=run.arrivals[this.stopIndex])throw new IllegalStateException("Skipped observed stop arrival tick");
                    this.bus.observedTransitArrival(this.stopIndex);this.arrived=true;
                }
                // Arrival, every dwell tick, and the final departure tick all board.
                this.bus.observedTransitBoard(this.stopIndex);
                if(tick<run.departures[this.stopIndex])break;
                if(tick!=run.departures[this.stopIndex])throw new IllegalStateException("Skipped observed stop departure tick");
                this.stopIndex++;this.arrived=false;
            }
            if(this.stopIndex==run.arrivals.length) {
                this.bus.endObservedTransitRun();this.began=false;this.runIndex++;
                // Preserve the last observed pose at completion; hide inactive buses.
                this.position(run,tick);this.positionAvailable=false;
                continue;
            }
            this.position(run,tick);return;
        }
    }
    private void position(Run run,int tick) {
        if(tick<run.points.get(0).tick || tick>run.points.get(run.points.size()-1).tick)return;
        while(this.pointIndex+1<run.points.size()-1 && run.points.get(this.pointIndex+1).tick<=tick)this.pointIndex++;
        Point a=run.points.get(this.pointIndex), b=run.points.get(this.pointIndex+1);
        double fraction=(double)(tick-a.tick)/(b.tick-a.tick);
        Coordinate pose=new Coordinate(a.pose.x+(b.pose.x-a.pose.x)*fraction,a.pose.y+(b.pose.y-a.pose.y)*fraction,0);
        double dx=b.x-a.x,dy=b.y-a.y;
        if (!this.transformed) {
            dx=Math.toRadians(dx)*6371008.8*Math.cos(Math.toRadians((a.y+b.y)/2));
            dy=Math.toRadians(dy)*6371008.8;
        }
        double speed=Math.hypot(dx,dy)/((b.tick-a.tick)*GlobalVariables.SIMULATION_STEP_SIZE);
        double bearing=(Math.toDegrees(Math.atan2(dx,dy))+360)%360;
        this.bus.positionObservedTransit(pose,speed,bearing);this.positionAvailable=true;
    }
    public static synchronized Map<String,Object> metadata(int busId) {
        currentEpoch();TransitObservedBus service=byBus.get(busId);if(service==null)return null;
        HashMap<String,Object> result=new HashMap<>();result.put("version",1);result.put("supplyMode","observed_replay");
        result.put("sourceVehicleId",service.sourceId);result.put("passengerCapacity",service.capacity);
        result.put("active",service.began);result.put("positionAvailable",service.positionAvailable);
        result.put("sourceRunId",service.began?service.runs.get(service.runIndex).sourceRunId:null);
        String kind=service.began?service.runs.get(service.runIndex).sourceKind:null;
        result.put("sourceKind",kind);result.put("motionModel","exogenous");
        result.put("positionSource",kind==null?null:"gps".equals(kind)?"bounded_observed_trajectory_interpolation":"timetable_route_interpolation");result.put("maxInterpolationGapTicks",service.maxGap);
        result.put("energyMode","not_modeled");result.put("runCount",service.runs.size());result.put("completedRuns",service.runIndex);
        return result;
    }
}
'''


def extend_probe(probe):
    if probe.count("        verifyIntermodal(unsafe);") != 1:
        raise RuntimeError("Unsupported observed probe call site")
    probe = probe.replace("        verifyIntermodal(unsafe);", "        verifyIntermodal(unsafe);\n        verifyObservedBus(unsafe);")
    return probe.replace("    static void verifyIntermodal(Unsafe unsafe)", PROBE + "\n    static void verifyIntermodal(Unsafe unsafe)", 1)


PROBE = r'''
    public static class ObservedProbeArrival extends Vehicle {
        Zone zone; Request edge, overflow;
        ObservedProbeArrival() {super(3,0);}
        @Override public void reachDest() {
            this.edge=observedRequest(985,9850,9852,985005,this.zone);
            this.overflow=observedRequest(985,9850,9852,985006,this.zone);
        }
    }
    public static class ObservedProbeLaneContext extends mets_r.facility.LaneContext {
        repast.simphony.space.projection.Projection projection;
        @Override public repast.simphony.space.projection.Projection getProjection(String name) { return this.projection; }
    }
    static JSONObject observedMessage(String vehicle,String id,String route,int start,int end) {
        String text="[{\"sourceVehicleId\":\""+vehicle+"\",\"passengerCapacity\":3,\"transformCoordinates\":false,\"maxInterpolationGapTicks\":10,\"runs\":[{\"sourceRunId\":\""+id+"\",\"routeName\":\""+route+"\",\"stopZoneIds\":["+(route.equals("observed-a")?"9850,9852":"9852,9850")+"],\"arrivalTicks\":["+start+","+end+"],\"departureTicks\":["+(start+10)+","+end+"],\"trajectory\":[["+start+",-86.8,33.5],["+(start+10)+",-86.79,33.5],["+end+",-86.78,33.5]]}]}]";
        JSONObject msg=new JSONObject();msg.put("data",text);return msg;
    }
    static Request observedRequest(int route,int origin,int destination,int id,Zone zone) {
        Request request=new Request(origin,destination,98500,98500,1);request.setID(id);
        request.setBusRoute(route);request.setMaxWaitingTime(1000);zone.insertBusPass(request);return request;
    }
    static void verifyObservedBus(Unsafe unsafe) throws Exception {
        Field context=ContextCreator.class.getDeclaredField("mainContext");context.setAccessible(true);Object oldContext=context.get(null);
        Field epoch=ContextCreator.class.getDeclaredField("runEpoch");epoch.setAccessible(true);long oldEpoch=epoch.getLong(null);
        BusSchedule oldSchedules=ContextCreator.bus_schedule;int oldInit=ContextCreator.initTick;
        try {
            epoch.setLong(null,oldEpoch+985);ContextCreator.initTick=(int)RepastEssentials.GetTickCount();
            ProbeZoneContext zones=(ProbeZoneContext)unsafe.allocateInstance(ProbeZoneContext.class);zones.zones=new HashMap<>();
            for(int id:new int[]{9850,9851,9852}) {
                Zone zone=(Zone)unsafe.allocateInstance(Zone.class);field(zone,"ID",id);
                field(zone,"requestInQueueForBus",new LinkedList<Request>());
                field(zone,"toAddRequestForBus",new java.util.concurrent.ConcurrentLinkedQueue<Request>());
                zone.setClosestRoad(98500,false);zone.setClosestRoad(98500,true);zones.zones.put(id,zone);
            }
            field(zones,"facilityDictionary",zones.zones);
            ProbeRoadContext roads=(ProbeRoadContext)unsafe.allocateInstance(ProbeRoadContext.class);roads.roads=new HashMap<>();roads.entering=new HashMap<>();
            field(roads,"enteringVehicleRoadIDs",new java.util.concurrent.ConcurrentHashMap<Integer,java.util.concurrent.ConcurrentHashMap<Integer,Boolean>>());
            Road road=road(98500,new Coordinate(-86.8,33.5,0),new Coordinate(-86.78,33.5,0),true);roads.roads.put(98500,road);
            HashMap<String,Object> contexts=new HashMap<>();contexts.put("ZoneContext",zones);contexts.put("RoadContext",roads);
            Object geography=Proxy.newProxyInstance(repast.simphony.space.gis.Geography.class.getClassLoader(),
                new Class[]{repast.simphony.space.gis.Geography.class},(proxy,method,args)->method.getName().equals("getCRS")?DefaultGeographicCRS.WGS84:null);
            ObservedProbeLaneContext lanes=(ObservedProbeLaneContext)unsafe.allocateInstance(ObservedProbeLaneContext.class);
            lanes.projection=(repast.simphony.space.projection.Projection)geography;contexts.put("LaneContext",lanes);
            context.set(null,Proxy.newProxyInstance(Context.class.getClassLoader(),new Class[]{Context.class},
                (proxy,method,args)->method.getName().equals("findContext")?contexts.get(args[0]):null));
            VehicleContext vehicles=new VehicleContext(true);contexts.put("VehicleContext",vehicles);
            BusSchedule schedules=(BusSchedule)unsafe.allocateInstance(BusSchedule.class);
            HashMap<String,Integer> ids=new HashMap<>();ids.put("observed-a",985);ids.put("observed-b",986);
            HashMap<Integer,String> names=new HashMap<>();names.put(985,"observed-a");names.put(986,"observed-b");
            HashMap<Integer,ArrayList<Integer>> stops=new HashMap<>();stops.put(985,new ArrayList<>(Arrays.asList(9850,9851,9852)));stops.put(986,new ArrayList<>(Arrays.asList(9852,9850)));
            HashMap<Integer,ArrayList<Road>> stopRoads=new HashMap<>();stopRoads.put(985,new ArrayList<>(Arrays.asList(road,road,road)));stopRoads.put(986,new ArrayList<>(Arrays.asList(road,road)));
            field(schedules,"routeIDs",new ArrayList<>(Arrays.asList(985,986)));field(schedules,"routeName2RouteID",ids);field(schedules,"routeID2RouteName",names);
            field(schedules,"toVisitZones",stops);field(schedules,"toVisitRoads",stopRoads);ContextCreator.bus_schedule=schedules;
            JSONObject first=observedMessage("vehicle-2025-17","source-run-a","observed-a",10,30);
            Map answer=mets_r.mobility.TransitObservedBus.addRuns(first);Map row=(Map)((List)answer.get("data")).get(0);
            check("ok".equals(row.get("status")),"observed bus creation: "+row);int id=((Number)row.get("busId")).intValue();
            ElectricBus bus=vehicles.getBus(id);check(bus!=null && bus.isObservedTransitSupply() && !bus.isOnRoad(),"one off-lane observed bus registered");
            Map duplicate=(Map)((List)mets_r.mobility.TransitObservedBus.addRuns(first).get("data")).get(0);
            check("error".equals(duplicate.get("status")),"duplicate source run rejected");
            Map overlap=(Map)((List)mets_r.mobility.TransitObservedBus.addRuns(observedMessage("vehicle-2025-17","overlap","observed-b",20,40)).get("data")).get(0);
            check("error".equals(overlap.get("status")),"physical vehicle overlap rejected");
            JSONObject gap=observedMessage("bad-gap","run","observed-a",10,30);gap.put("data",gap.get("data").toString().replace("\"maxInterpolationGapTicks\":10","\"maxInterpolationGapTicks\":5"));
            check("error".equals(((Map)((List)mets_r.mobility.TransitObservedBus.addRuns(gap).get("data")).get(0)).get("status")),"unbounded trajectory gap rejected before creation");
            check(vehicles.getBusIDList().size()==1,"failed records do not create buses");
            JSONObject second=observedMessage("vehicle-2025-17","source-run-b","observed-b",40,60);
            second.put("data",second.get("data").toString().replace("\"routeName\":\"observed-b\"","\"sourceKind\":\"timetable\",\"routeName\":\"observed-b\""));
            Map appended=(Map)((List)mets_r.mobility.TransitObservedBus.addRuns(second).get("data")).get(0);
            check(Integer.valueOf(id).equals(appended.get("busId")),"appended blocks preserve source vehicle identity");
            Map third=(Map)((List)mets_r.mobility.TransitObservedBus.addRuns(observedMessage("vehicle-2025-17","source-run-c","observed-a",70,90)).get("data")).get(0);
            check("ok".equals(third.get("status")),"later same-line run uploaded");
            check(mets_r.mobility.TransitObservedBus.validRequestBinding("source-run-c",985,9850,9852)
                    && !mets_r.mobility.TransitObservedBus.validRequestBinding("source-run-c",985,9850,9851)
                    && !mets_r.mobility.TransitObservedBus.validRequestBinding("source-run-c",986,9850,9852)
                    && !mets_r.mobility.TransitObservedBus.validRequestBinding("missing",985,9850,9852),"binding validates actual source run, route and observed stop subset");
            MessageClass.OriginDestNumMaxW boundPayload=new Gson().fromJson("{\"observedRunId\":\"source-run-c\"}",MessageClass.OriginDestNumMaxW.class);
            check("source-run-c".equals(boundPayload.observedRunId),"native request JSON parses source run binding");
            Zone origin=zones.get(9850);Request wrong=observedRequest(986,9850,9852,985001,origin);
            Request skipped=observedRequest(985,9850,9851,985002,origin);
            Request early=observedRequest(985,9850,9852,985003,origin);Request dwell=null,edge=null,overflow=null,late=null;
            mets_r.mobility.TransitObservedBus.bindRequest(early.getID(),"source-run-a");
            ControlMessageHandler control=(ControlMessageHandler)unsafe.allocateInstance(ControlMessageHandler.class);
            Method assign=ControlMessageHandler.class.getDeclaredMethod("assignRequestToBus",JSONObject.class);assign.setAccessible(true);
            JSONObject assignMessage=new JSONObject();assignMessage.put("data","[{\"busId\":"+id+",\"requestId\":"+early.getID()+"}]");
            Map assignment=(Map)((List)((Map)assign.invoke(control,assignMessage)).get("data")).get(0);
            check("error".equals(assignment.get("status")) && origin.getToAddBusRequestQueue().contains(early),"explicit observed bus assignment rejects before mutating the waiting queue");
            Request later=new Request(9850,9852,98500,98500,1);later.setID(985008);later.setBusRoute(985);
            mets_r.mobility.TransitObservedBus.bindRequest(later.getID(),"source-run-c");
            ObservedProbeArrival arriving=new ObservedProbeArrival();arriving.zone=origin;
            field(bus,"batteryLevel",0.0);
            for(int tick=1;tick<=91;tick++) {
                ContextCreator.initTick=(int)RepastEssentials.GetTickCount()-tick;
                if(tick==15)dwell=observedRequest(985,9850,9852,985004,origin);
                if(tick==20)vehicles.addArrivalVehicles(arriving);
                if(tick==21)late=observedRequest(985,9850,9852,985007,origin);
                // Actual global-transfer method is shared by both native schedulers.
                vehicles.executeGlobalTransfers();bus.updateBatteryLevel();
                if(tick==20){edge=arriving.edge;overflow=arriving.overflow;}
                if(tick==10) {
                    check(bus.getPassNum()==1,"arrival boards only matching actual-run destination");
                    check(!bus.servable(later) && !mets_r.mobility.TransitObservedBus.accepts(-1,later.getID()),"earlier same-line run and ordinary bus cannot board run-bound request");
                }
                if(tick==15)check(bus.getPassNum()==2,"arrival during dwell boards immediately");
                if(tick==20)check(bus.getPassNum()==3 && edge.pickupTime==20 && origin.getBusRequestQueue().contains(overflow),"same-tick physical arrival boards at final departure and capacity is enforced");
                if(tick==25) {
                    check(Math.abs(bus.getCurrentCoord().x+86.785)<1e-9,"bounded trajectory position changes inside native ticks");
                    Map meta=mets_r.mobility.TransitObservedBus.metadata(id);check(Boolean.TRUE.equals(meta.get("positionAvailable")),"active observed pose available");
                    check("gps".equals(meta.get("sourceKind")),"GPS source is explicit");
                    check(origin.getBusRequestQueue().contains(late) || origin.getToAddBusRequestQueue().contains(late),"post-departure passenger stays pending");
                }
                if(tick==35)check(!Boolean.TRUE.equals(mets_r.mobility.TransitObservedBus.metadata(id).get("positionAvailable")),"inter-run gap has no invented observed position");
                if(tick==40)check(bus.getRouteID()==986 && "timetable".equals(mets_r.mobility.TransitObservedBus.metadata(id).get("sourceKind")),"same vehicle transitions to its own labeled next block");
                if(tick==62) {origin.getBusRequestQueue().remove(overflow);origin.getBusRequestQueue().remove(late);origin.getToAddBusRequestQueue().remove(late);}
                if(tick==70)check(bus.servable(later),"selected later same-line source run accepts bound request");
                check(!bus.isOnRoad() && bus.getBatteryLevel()==0.0,"observed replay has no lane membership or fictitious charging");
            }
            List samples=(List)bus.getTransitMetrics().get("pickupSamples");check(samples.size()==3,"exactly three native pickups journaled");
            int[] expected={10,15,20};for(int i=0;i<3;i++) {Map sample=(Map)samples.get(i);
                check(Integer.valueOf(expected[i]).equals(sample.get("pickupTick")) && Integer.valueOf(30).equals(sample.get("completionTick")),"native bus lifecycle ticks agree with arrival/dwell/departure");}
            check("source-run-a".equals(((Map)samples.get(0)).get("observedRunId")),"native pickup journal records actual observed source run");
            check(origin.getBusRequestQueue().contains(wrong) && origin.getBusRequestQueue().contains(skipped),"wrong route and skipped destination remain pending");
            check(Integer.valueOf(3).equals(mets_r.mobility.TransitObservedBus.metadata(id).get("completedRuns")),"all uploaded source runs complete without automatic return");
            QueryMessageHandler query=(QueryMessageHandler)unsafe.allocateInstance(QueryMessageHandler.class);JSONObject q=new JSONObject();q.put("data","["+id+"]");
            Map queried=(Map)((List)query.getBus(q).get("data")).get(0);
            check(queried.get("battery")==null && queried.get("energyConsumed")==null && queried.get("observedService")!=null,"queries expose unmodeled energy and observed provenance");
            q.put("data","[{\"vehicleId\":"+id+",\"isPrivate\":false,\"transformCoordinates\":false}]");
            Map generic=(Map)((List)query.getVehicle(q).get("data")).get(0);
            check(generic.get("battery")==null && generic.get("totalEnergyConsumed")==null && generic.get("observedService")!=null,"generic position query cannot overwrite unmodeled energy");
        } finally {
            context.set(null,oldContext);ContextCreator.bus_schedule=oldSchedules;ContextCreator.initTick=oldInit;epoch.setLong(null,oldEpoch);
            mets_r.mobility.TransitObservedBus.metadata(-1);
        }
        System.out.println("TRANSIT_OBSERVED_BUS_VERIFIED=1");
    }
'''
