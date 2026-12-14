"use strict";

// Exercise the actual browser handlers with a minimal DOM, without a server.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const test = require("node:test");
const vm = require("node:vm");

const source = fs.readFileSync("demo/transit_dashboard/web/app.js", "utf8");

function forecastFixture() {
  const training = {window_start:"2022-07-01",window_end:"2023-06-30",history_days:365,
    first_observed_date:"2022-07-01",last_observed_date:"2023-06-30",observed_days:259,
    missing_active_days:1,excluded_calendar_days:105};
  return {status:"ready",model:{name:"Calendar ridge regression",target_scope:"Mapped eligible requests",
    features:["weekday","linear_trend"]},training,forecast_start:"2023-07-01",horizon_days:2,
    forecast:[{date:"2023-07-01",weekday_name:"Saturday",active:false,predicted_requests:0,baseline_requests:0},
      {date:"2023-07-02",weekday_name:"Sunday",active:false,predicted_requests:0,baseline_requests:0}],
    validation:{status:"ready",start_date:"2023-06-03",end_date:"2023-06-30",observed_days:20,
      training:{...training,last_observed_date:"2023-06-02"},
      metrics:{model:{mae:12.5,rmse:19.4,wape_pct:6.2},baseline:{mae:14,rmse:21,wape_pct:null}},
      predictions:[{date:"2023-06-05",actual_requests:200,predicted_requests:210,baseline_requests:220}]},
    warnings:["Only one historical year is available."]};
}

test("demand predictions distinguish final training from chronological holdout and preserve zero forecasts", () => {
  const run = dashboard(roads);
  run(`renderDemandForecast(${JSON.stringify(forecastFixture())});`);
  assert.equal(run('$("demandForecastResults").hidden'), false);
  assert.equal(run('$("calibrationPanel").hidden'), false);
  assert.match(run('$("demandForecastTraining").textContent'), /2022-07-01 to 2023-06-30.*excluded, not filled with zero/);
  assert.match(run('$("demandForecastValidation").textContent'), /2023-06-02, before the holdout begins/);
  assert.equal(run('$("demandForecastMetrics").children[0].children[1].children[0].children[1].textContent'), "12.5");
  assert.equal(run('$("demandForecastMetrics").children[0].children[1].children[1].children[3].textContent'), "Undefined (zero observed total)");
  assert.equal(run('$("demandForecastDays").children[0].children[1].children[0].children[2].textContent'), "0");
  assert.equal(run('$("demandForecastDays").children[0].children[1].children[0].children[4].textContent'), "Excluded weekday");
  assert.equal(run('$("demandForecastWarnings").children[0].textContent'), "Only one historical year is available.");
  assert.equal(run('fixtureDrawing.calls.filter(call=>call.method==="arc").length'), 4);
  run('renderDemandForecast({status:"unavailable",message:"No annual history"});');
  assert.equal(run('$("demandForecastResults").hidden'), true);
  assert.equal(run('$("demandForecastExport").hidden'), true);
  assert.equal(run('$("demandForecastStatus").textContent'), "No annual history");
});

test("forecast refresh sends selected windows and isolates failures from simulation controls", async () => {
  const run = dashboard(roads);
  run(`let forecastRequest; api=async(path)=>{forecastRequest=path;return ${JSON.stringify(forecastFixture())}};
    $("demandForecastStart").value="2023-07-01"; $("demandForecastHistory").value="365";
    $("demandForecastHorizon").value="2"; $("demandForecastHoldout").value="28"; running=true;`);
  await run('$("demandForecastRefresh").onclick()');
  assert.equal(run('forecastRequest'), "/api/demand_forecast?history_days=365&horizon_days=2&validation_days=28&forecast_start=2023-07-01");
  assert.equal(run('$("demandForecastExport").href'), run('forecastRequest'));
  assert.equal(run('running'), true);
  assert.equal(run('$("demandForecastRefresh").disabled'), false);
  run('api=async()=>{throw Error("No source available")};');
  await run('refreshDemandForecast()');
  assert.equal(run('$("demandForecastResults").hidden'), true);
  assert.equal(run('$("demandForecastExport").hidden'), true);
  assert.match(run('$("demandForecastStatus").textContent'), /No source available/);
  assert.equal(run('running'), true);
});

test("invalid forecast controls do not make a request and unavailable validation claims no accuracy", async () => {
  const run = dashboard(roads);
  run('let forecastCalls=0; api=async()=>{forecastCalls++;}; $("demandForecastHorizon").value="91";');
  await run('refreshDemandForecast()');
  assert.equal(run('forecastCalls'), 0);
  assert.match(run('$("demandForecastStatus").textContent'), /whole number from 1 to 90/);
  const fixture = forecastFixture(); fixture.validation = {status:"unavailable",reason:"Insufficient history"};
  run(`renderDemandForecast(${JSON.stringify(fixture)});`);
  assert.equal(run('$("demandForecastMetrics").hidden'), true);
  assert.match(run('$("demandForecastValidation").textContent'), /Insufficient history.*No forecast accuracy is established/);
});

test("changing the loaded historical cohort discards pending and displayed forecast results", async () => {
  const run = dashboard(roads);
  run(`state.lines=[]; state.demand_model={source:{sha256:"original"}};
    renderDemandForecast(${JSON.stringify(forecastFixture())});
    state.demand_model=null; renderApplication();`);
  assert.equal(run('$("demandForecastResults").hidden'), true);
  assert.match(run('$("demandForecastStatus").textContent'), /Historical demand changed/);
  run(`state.demand_model={source:{sha256:"original"}};
    api=async()=>{state.demand_model=null;return ${JSON.stringify(forecastFixture())}};`);
  await run('refreshDemandForecast()');
  assert.equal(run('$("demandForecastResults").hidden'), true);
  assert.equal(run('$("demandForecastExport").hidden'), true);
  assert.match(run('$("demandForecastStatus").textContent'), /changed during fitting/);
});

test("demand grids retain requested-passenger denominator and keep selection above cells", () => {
  const run = dashboard(roads);
  run(`state.demand={events:[{origin:"a",destination:"b",passengers:3},{origin:"b",destination:"a",passengers:1}]};
    plan={stops:[{id:"a",kind:"paratransit",x:0,y:0},{id:"b",kind:"paratransit",x:1000,y:0}],
      lines:[{id:"selected",stops:[],geometry:[[0,0],[10,10]]}]}; selectedLine="selected";
    $("demandGridMode").value="pickup"; $("demandGridSize").value="1000"; draw();`);
  assert.equal(run("currentDemandGrid().totalPassengers"), 4);
  assert.match(run('$("demandGridNote").textContent'), /4 original requested passengers.*Includes unserved demand/);
  assert.equal(run('fixtureDrawing.calls.filter(c=>c.method==="arc").length'), 0);
  assert.equal(run('fixtureDrawing.calls.filter(c=>c.method==="stroke").at(-1).color'), "#d62828");
});

test("weekday calibration separates administrative loss, fitted law and retrospective evidence", () => {
  const run = dashboard(roads);
  run(`state.patience_policy={family:"weibull",scale_seconds:900,shape:1,seed:42};
    renderWeekdayCalibration({kind:"weekday_effective_patience",fit_status:"qualified_fit",observed:{requests:100,
      passengers:110,served_passengers:60,service_rate:60/110,unserved_rate:50/110,
      waiting_reference:{values_seconds:[0,600,1800],counts:[2,5,3],mean_seconds:840}},
      patience_policy:{family:"weibull",scale_seconds:900,shape:1,seed:42},
      qualification:"Administrative loss proxy; pickup lateness differs from native wait",
      evaluation:{training:{service_rate:.55,target_service_rate:.545,service_absolute_gap:.005,waiting_wasserstein_seconds:120,passed:true},
        study:{service_rate:.5532051282051281,target_service_rate:.5511003776443987,service_absolute_gap:.0021047505607294514,waiting_wasserstein_seconds:266.50794615144946,passed:true}}});`);
  assert.equal(run('$("weekdayCalibrationPanel").hidden'), false);
  assert.match(run('$("weekdayPatienceNote").textContent'), /active in the current scenario.*kept waiting with no pickup.*realized unserved fraction also depends/);
  assert.match(run('$("weekdayCalibrationQualification").textContent'), /Administrative loss proxy/);
  assert.equal(run('$("weekdayCalibrationEvaluation").children[0].children[1].children[1].children[1].textContent'), "Pending");
  assert.deepEqual(JSON.parse(run('JSON.stringify($("weekdayCalibrationEvaluation").children[0].children[1].children[2].children.map(node=>node.textContent))')),
    ["Final baseline study", "55.11%", "55.32%", "0.21 percentage points", "4.44 min", "Passed"]);
  assert.ok(Math.abs(run('patienceProbability({family:"weibull",scale_seconds:900,shape:1},900)') - (1-Math.exp(-1))) < 1e-10);
});

test("weekday-only study controls use five-day mean and omit deliberately excluded weekends", () => {
  const run = dashboard(roads);
  run(`state.demand_model={generator_version:"annual_weekday_v2",weekday_only:true,active_weekdays:[0,1,2,3,4],
    weekday_profiles:Array.from({length:7},(_,weekday)=>({weekday,weekday_name:["Monday","Tuesday","Wednesday","Thursday","Friday","Saturday","Sunday"][weekday],
      active:weekday<5,profile_basis:weekday<5?"weekday_observed":"excluded_by_study_design",effective_mean_requests_per_day:weekday<5?100:0,effective_std_requests_per_day:10}))};
    $("meanDailyRequests").value="100"; $("demandMultiplier").value="1"; $("dailyDemandCv").value=".1"; $("annualDemandSeed").value="42"; renderDemandEstimate();`);
  assert.match(run('$("annualDemandEstimate").textContent'), /Monday-Friday.*five active weekdays/);
  assert.doesNotMatch(run('$("annualDemandEstimate").textContent'), /Monday-Sunday/);
  assert.match(run('$("annualDemandAssumption").textContent'), /Saturday and Sunday are excluded/);
  assert.equal(run('$("weekdayDemandTable").children[0].children[1].children.length'), 5);
  run('state.demand_model.weekday_only=false; state.demand_model.active_weekdays=[0,1,2,3,4,5,6]; renderDemandEstimate();');
  assert.match(run('$("annualDemandEstimate").textContent'), /Monday-Sunday/);
  assert.equal(run('$("weekdayDemandTable").children[0].children[1].children.length'), 7);
});

test("published weekday replay link is hidden until the fixed artifact is available", () => {
  const html = fs.readFileSync("demo/transit_dashboard/web/index.html", "utf8");
  assert.match(html, /id="latestReplayLink"[^>]*href="\/replay\.html\?latest=1"[^>]*hidden/);
  const run = dashboard(roads);
  run('renderLatestReplayStatus({available:false});');
  assert.equal(run('$("latestReplayLink").hidden'), true);
  run('renderLatestReplayStatus({available:true});');
  assert.equal(run('$("latestReplayLink").hidden'), false);
  run('state.city="Town12"; renderLatestReplayStatus({available:true});');
  assert.equal(run('$("latestReplayLink").hidden'), true);
});

test("broad lognormal patience budgets remain distinct from completed waiting", () => {
  const run = dashboard(roads);
  const values = JSON.parse(run('JSON.stringify(patienceBudgetQuantiles({family:"lognormal",median_seconds:900,sigma:3}))'));
  assert.equal(values[1].seconds, 900);
  assert.ok(values[0].seconds < 20);
  assert.ok(values[2].seconds > 42000);
  assert.ok(Math.abs(run('patienceProbability({family:"lognormal",median_seconds:900,sigma:3},900)') - .5) < 1e-6);
  run('renderWeekdayCalibration({kind:"weekday_effective_patience",observed:{waiting_reference:{}},patience_policy:{family:"lognormal",median_seconds:900,sigma:3}});');
  assert.match(run('$("weekdayPatienceNote").textContent'), /not the waiting-time distribution of completed passengers/);
  assert.match(run('$("weekdayWaitingNote").textContent'), /excludes unserved passengers.*does not describe latent patience/);
  assert.match(run('$("weekdayPatienceQuantiles").textContent'), /P10.*P50 = 15.*P90/);
});

test("waiting overlay is exact passenger-weighted CDF and prioritizes the study reference", () => {
  const run = dashboard(roads);
  run(`let cdf=weightedWaitingCdf({values_seconds:[600,0,600,3600],counts:[2,1,1,2]});`);
  assert.equal(run("cdf.total"), 6);
  assert.equal(run("cdf.points.length"), 3);
  assert.equal(run("cdf.at(599)"), 1/6);
  assert.equal(run("cdf.at(600)"), 4/6);
  run(`$("weekdayCdfExtent").value="120"; renderWeekdayCalibration({kind:"weekday_effective_patience",
    observed:{waiting_reference:{values_seconds:[0,600,3600],counts:[1,3,2]}},
    simulated_waiting_reference:{training:{values_seconds:[900],counts:[100]},
      study:{values_seconds:[0,600,1200],counts:[2,1,1],scope:"Native completed baseline"}},
    patience_policy:{family:"lognormal",median_seconds:900,sigma:3}});`);
  assert.equal(run('$("weekdayCdfSimulationLabel").textContent'), "Native baseline · study run");
  assert.match(run('$("weekdayWaitingOverlayNote").textContent'), /Observed: 6 completed passengers.*study run: 4 completed passengers/);
  assert.match(run('$("weekdayWaitingOverlayNote").textContent'), /Neither curve is a latent-patience distribution/);
  assert.ok(run('fixtureDrawing.calls.some(call=>call.method==="stroke" && call.color==="#247b69")'));
  assert.ok(run('fixtureDrawing.calls.some(call=>call.method==="stroke" && call.color==="#8253a2")'));
  run('delete weekdayCalibrationData.simulated_waiting_reference.study; renderWeekdayWaitingOverlay();');
  assert.equal(run('$("weekdayCdfSimulationLabel").textContent'), "Native baseline · training run (not study)");
  run('$("weekdayCdfExtent").value="all"; renderWeekdayWaitingOverlay();');
  assert.match(run('$("weekdayWaitingOverlayNote").textContent'), /full observed and simulated tails/);
});

test("current weekday model is discoverable while earlier inactive analysis stays collapsed", () => {
  const run = dashboard(roads);
  const summary = JSON.parse(fs.readFileSync("demo/transit_dashboard/baseline_data/observations/summary.json", "utf8"));
  run(`renderObservations(${JSON.stringify(summary)});`);
  assert.equal(run('$("observedLegacyRenegingPanel").open'), true);
  run(`renderWeekdayCalibration({kind:"weekday_effective_patience",observed:{waiting_reference:{},
    daily_operating_vehicle_ids:{days:260,mean:16.65,median:17,min:5,max:21},
    operating_vehicle_definition:"Mapped completed weekday vehicle IDs."},patience_policy:{family:"lognormal",median_seconds:1200,sigma:3}});`);
  assert.equal(run('$("observedPanel").hidden'), false);
  assert.equal(run('$("observedLegacyRenegingPanel").open'), false);
  assert.equal(run('$("weekdayCalibrationFacts").children.at(-1).children[1].textContent'), "16.65 / 17 / 21");
  assert.match(run('$("weekdaySupplyNote").textContent'), /not a concurrently available fleet/);
  assert.match(run('$("observedCoverage").textContent'), /denominator differs from the weekday calibration cohort/);
  const html = fs.readFileSync("demo/transit_dashboard/web/index.html", "utf8");
  assert.match(html, /href="\/api\/weekday_patience\.ipynb">Current documented weekday calibration notebook/);
  assert.match(html, /href="\/api\/reneging\.ipynb">Earlier inactive cancellation-proxy notebook/);
});

test("service-zone layer is off by default and never restores demand-center dots", async () => {
  const html = fs.readFileSync("demo/transit_dashboard/web/index.html", "utf8");
  const input = html.match(/<input[^>]*id="showServiceZones"[^>]*>/)[0];
  assert.doesNotMatch(input, /\bchecked\b/);
  const run = dashboard(roads);
  run(`plan={stops:[{id:"demand",kind:"paratransit",x:0,y:0}],
    lines:[{id:"selected",stops:[],geometry:[[0,0],[10,10]]}]}; selectedLine="selected";
    let zoneRequests=0;
    api=async(path)=>{zoneRequests++; if(path!=="/api/service_zones") throw Error(path);
      return {kind:"microtransit_service_zones",cells:[{bounds:[-20,-20,20,20],
        polygon:[[-20,-20],[20,-20],[20,20],[-20,20],[-20,-20]]}]};};`);
  await run('refreshServiceZones()');
  assert.equal(run('zoneRequests'), 0);
  await run('$("showServiceZones").checked=true; $("showServiceZones").onchange()');
  assert.equal(run('zoneRequests'), 1);
  assert.equal(run('$("serviceZonesLegend").hidden'), false);
  assert.match(run('$("serviceZonesNote").textContent'), /conceptual.*not road-travel/);
  run('fixtureDrawing.calls.length=0; draw();');
  assert.equal(run('fixtureDrawing.calls.filter(call=>call.method==="arc").length'), 0);
  const colors = JSON.parse(run('JSON.stringify(fixtureDrawing.calls.filter(call=>call.method==="stroke").map(call=>call.color))'));
  assert.equal(colors[0], "rgba(66, 121, 105, 0.32)");
  assert.equal(colors[1], "#bacbd0");
  assert.equal(colors.at(-1), "#d62828");
  await run('$("showServiceZones").checked=false; $("showServiceZones").onchange()');
  assert.equal(run('$("serviceZonesLegend").hidden'), true);
  run('fixtureDrawing.calls.length=0; draw();');
  assert.equal(run('fixtureDrawing.calls.filter(call=>call.color==="rgba(66, 121, 105, 0.32)").length'), 0);
  await run('$("showServiceZones").checked=true; $("showServiceZones").onchange()');
  assert.equal(run('zoneRequests'), 1);
  await run('state.stops=[{id:"demand",kind:"paratransit",x:10,y:0}]; refreshServiceZones()');
  assert.equal(run('zoneRequests'), 2);
});

test("service-zone request failures stay local and retry only after a new toggle", async () => {
  const run = dashboard(roads);
  run('let zoneRequests=0; api=async()=>{zoneRequests++;throw Error("fixture failure")}; $("showServiceZones").checked=true;');
  await run('refreshServiceZones()');
  await run('refreshServiceZones()');
  assert.equal(run('zoneRequests'), 1);
  assert.match(run('$("serviceZonesNote").textContent'), /unavailable.*fixture failure/);
  assert.equal(run('$("serviceZonesLegend").hidden'), true);
  await run('$("showServiceZones").onchange()');
  assert.equal(run('zoneRequests'), 2);
});

test("observed bus positions hide unavailable intervals and display only representative route geometry", () => {
  const run = dashboard(roads);
  run(`plan={stops:[],lines:[{id:"shown",name:"Shown",display_representative:true,stops:[],geometry:[[0,0],[10,10]]},
    {id:"hidden",name:"Hidden",display_representative:false,stops:[],geometry:[[20,20],[30,30]]}]};
    selectedLine="shown"; state.buses=[{busId:1,x:0,y:0,observedService:{positionAvailable:false}},
    {busId:2,x:10,y:10,observedService:{positionAvailable:true}}]; draw();`);
  assert.equal(run('fixtureDrawing.calls.filter(c=>c.method==="fillRect").length'), 1);
  assert.equal(run('fixtureDrawing.calls.filter(c=>c.method==="lineTo" && c.color===selectedRouteColor).length'), 1);
  assert.equal(run('fixtureDrawing.calls.filter(c=>c.method==="lineTo" && c.color==="#78939a").length'), 0);
  run('refreshEditors();');
  assert.equal(run('$("lineSelect").children.length'), 1);
  run('selectedLine="hidden"; refreshEditors();');
  assert.equal(run('$("lineSelect").children.length'), 2);
});

test("observed topology is locked while demand and fleet remain editable and apply skips resaving it", async () => {
  const run = dashboard(roads);
  run(`state.bus_supply_mode="observed_replay"; state.demand_model={}; renderControls();
       api=async()=>{throw Error("Unexpected scenario write")};`);
  assert.equal(run('$("updateStop").disabled'), true);
  assert.equal(run('$("newLine").disabled'), true);
  assert.equal(run('$("taxiCount").disabled'), false);
  assert.equal(run('$("demandMultiplier").disabled'), false);
  await run('savePlan()');
});

test("bus coverage and historical mileage do not present fallback identities as observations", () => {
  const run = dashboard(roads);
  run(`state.baseline={bus_supply:{timezone:"America/Chicago",gap_policy:"timetable",gps_vehicle_count:53,gps_runs:3531,
    timetable_fallback_runs:667,timetable_vehicle_count:57,raw_observation_summary:{observed_vehicle_count:53},
    daily:[{date:"2025-02-23",coverage_status:"unavailable",timetable_fallback_runs:667}]}}; renderBusSupply();`);
  assert.equal(run('$("busSupplyPanel").hidden'), false);
  assert.match(run('$("busSupplyNote").textContent'), /assumed 40 seats/);
  assert.match(run('$("busSupplyFacts").children[4].children[1].textContent'), /Modeled fallback resources/);
  const audit = JSON.parse(fs.readFileSync("demo/transit_dashboard/baseline_data/comparison/historical_gtfs_2023_week/mileage_breakdown.json", "utf8"));
  run(`renderMileageAudit(${JSON.stringify(audit)});`);
  assert.match(run('$("mileageAuditNote").textContent'), /Historical mileage audit.*cruising was zero/);
});

test("mileage audit matches the recorded comparison identity and exposes unclassified mileage", () => {
  const run = dashboard(roads);
  const comparison = pairedFixture();
  Object.assign(comparison, {created_at_utc:"2026-12-05T12:00:00Z",original_demand_sha256:"demand",
    source_hashes:{network:"network",runtime:"runtime"},
    connection_policy:{requires_microtransit_mileage_reduction:true}});
  comparison.definitions.microtransit_mileage_reduction = "Feeder miles must be shorter than direct microtransit; pickup deadhead remains measured.";
  const audit = JSON.parse(fs.readFileSync("demo/transit_dashboard/baseline_data/comparison/mileage_breakdown.json", "utf8"));
  audit.status = "verified_with_unclassified";
  audit.comparison_identity = Object.fromEntries(["created_at_utc","common_settings","strategies","source_hashes","original_demand_sha256"].map(key=>[key,comparison[key]]));
  audit.comparison_identity.source_hashes = {runtime:"runtime",network:"network"};
  audit.limitations = ["Unfinished trip logs omit some horizon mileage."];
  for (const scenario of Object.values(audit.scenarios)) {
    scenario.no_cruising_observed = null; scenario.no_cruising_logged = true;
    scenario.reconciliation.complete = false;
    scenario.categories.push({key:"unclassified",label:"Unclassified horizon mileage",distance_miles:5});
  }
  run(`renderMileageAudit(${JSON.stringify(audit)});`);
  assert.match(run('$("mileageAuditNote").textContent'), /separate recorded comparison/);
  run(`renderComparison(${JSON.stringify(comparison)});`);
  assert.match(run('$("mileageAuditNote").textContent'), /this recorded comparison/);
  assert.match(run('$("mileageAuditNote").textContent'), /unclassified mileage.*whole-run zero claim/);
  assert.doesNotMatch(run('$("mileageAuditNote").textContent'), /cruising was zero/);
  assert.match(run('$("comparisonSettings").textContent'), /α = 1.0.*first-mile \+ last-mile.*< 1.0/);
  assert.equal(run('$("comparisonLimits").children.some(node=>node.textContent.includes("pickup deadhead"))'), true);
  assert.equal(run('$("mileageAuditTable").children[0].children[1].children.at(-1).children[0].textContent'), "Unclassified horizon mileage");
  run('renderComparison({...comparisonData,created_at_utc:"different-run"});');
  assert.match(run('$("mileageAuditNote").textContent'), /does not match/);
});

test("only selected-route stops are drawn, labelled and selectable", () => {
  const run = dashboard(roads);
  run(`plan = {stops:[{id:"a",name:"Shown A",x:0,y:0},{id:"b",name:"Hidden B",x:20,y:0},
       {id:"zone",name:"Hidden zone",kind:"paratransit",x:0,y:10}],
       lines:[{id:"one",stops:["a"]},{id:"two",stops:["b"]}]};
       selectedLine="one"; view={x:0,y:0,scale:1}; draw();`);
  assert.equal(run('visibleMapStops().map(s=>s.id).join(",")'), "a");
  assert.equal(run('fixtureDrawing.calls.filter(c=>c.method==="arc").length'), 1);
  assert.equal(run('fixtureDrawing.calls.filter(c=>c.method==="fillText").map(c=>c.args[0]).join(",")'), "Shown A");
  run('selectedLine="two";');
  assert.equal(run('visibleMapStops().map(s=>s.id).join(",")'), "b");
  // A click on the now-hidden A marker must not select it.
  run('$("addMode").checked=false; selectedStop="";');
  clickMap(run);
  assert.equal(run('selectedStop'), "");
});

test("observed summaries distinguish source fleet and a proxy from simulation calibration", () => {
  const run = dashboard(roads);
  const summary = JSON.parse(fs.readFileSync("demo/transit_dashboard/baseline_data/observations/summary.json", "utf8"));
  summary.reneging = JSON.parse(fs.readFileSync("demo/transit_dashboard/baseline_data/observations/reneging_fit.json", "utf8"));
  run(`state.city="Birmingham"; renderObservations(${JSON.stringify(summary)});`);
  assert.equal(run('$("observedPanel").hidden'), false);
  assert.equal(run('$("observedFacts").children[0].children[1].textContent'), 48);
  assert.match(run('$("observedCoverage").textContent'), /69 missing days/);
  assert.match(run('$("observedWaitNote").textContent'), /not measured passenger waiting/);
  assert.match(run('$("observedRenegingNote").textContent'), /151 proxy events.*not enabled in the simulation/);
  assert.equal(run('$("observedWaitHistogram").children.length'), 8);
  run(`state.city="Town12"; renderObservations(observedData);`);
  assert.equal(run('$("observedPanel").hidden'), true);
});

function dashboard(roads, initialState) {
  const nodes = new Map();
  const drawing = new Proxy(
    { calls: [], measureText: (text) => ({ width: String(text).length * 7 }) },
    {
      get(target, key) {
        if (key in target) return target[key];
        return (...args) =>
          target.calls.push({
            method: key,
            args,
            color: target.strokeStyle,
          });
      },
    },
  );
  function element() {
    return {
      value: "",
      textContent: "",
      clientWidth: 100,
      clientHeight: 100,
      scrollTop: 0,
      children: [],
      attributes: {},
      getContext: () => drawing,
      replaceChildren(...children) {
        this.children = children;
      },
      append(...children) {
        this.children.push(...children);
      },
      setAttribute(name, value) {
        this.attributes[name] = value;
      },
      focus() {},
      addEventListener() {},
      setPointerCapture() {},
    };
  }
  const context = vm.createContext({
    document: {
      addEventListener() {},
      getElementById(id) {
        if (!nodes.has(id)) nodes.set(id, element());
        return nodes.get(id);
      },
      createElement: element,
      createTextNode: (text) => ({ textContent: text }),
    },
    window: { devicePixelRatio: 1, addEventListener() {} },
    setTimeout: () => 1,
    clearTimeout() {},
    updatePreviewImage: (image, source) => {
      image.src = source;
    },
    // Leave bootstrap pending; test fixtures supply state without network I/O.
    fetch: initialState
      ? async (path) => ({
          ok: true,
          json: async () => path === "/api/state" ? initialState : { roads },
        })
      : () => new Promise(() => {}),
    fixtureRoads: roads,
    fixtureDrawing: drawing,
  });
  vm.runInContext(fs.readFileSync("demo/transit_dashboard/web/demand-grid.js", "utf8"), context);
  vm.runInContext(source, context);
  vm.runInContext(
    `state = {deployment_started: false, buses: []};
     plan = {stops: [], lines: []};
     roads = fixtureRoads;
     roadIndex = new Map(roads.map((road) => [road.id, road]));
     $("addMode").checked = true;`,
    context,
  );
  return (code) => vm.runInContext(code, context);
}

function clickMap(run) {
  run(`canvas.onpointerdown({pointerId: 1, offsetX: 50, offsetY: 50});
       canvas.onpointerup({offsetX: 50, offsetY: 50});`);
}

const roads = [
  {
    id: "no-incoming",
    shape: [
      [0, -10],
      [0, 10],
    ],
    stop_eligible: false,
  },
  {
    id: "no-outgoing",
    shape: [
      [1, -10],
      [1, 10],
    ],
    stop_eligible: false,
  },
  {
    id: "connected",
    shape: [
      [4, -10],
      [4, 10],
    ],
    stop_eligible: true,
  },
];

test("map snapping skips closer ineligible roads", () => {
  const run = dashboard(roads);
  clickMap(run);
  assert.equal(run("plan.stops.length"), 1);
  assert.equal(run("plan.stops[0].road_id"), "connected");
  assert.equal(run("plan.stops[0].x"), 4);
  assert.equal(run("plan.stops[0].y"), 0);
  assert.equal(run("roads.length"), 3); // Other roads remain available for drawing.
});

test("no eligible road leaves the plan unchanged and explains why", () => {
  const run = dashboard(roads.slice(0, 2));
  clickMap(run);
  assert.equal(run("plan.stops.length"), 0);
  assert.match(run('$("notice").textContent'), /both incoming and outgoing/);
  assert.equal(run('$("notice").className'), "error");
});

test("manual road IDs follow the same eligibility rule", () => {
  const run = dashboard(roads);
  for (const road of roads.slice(0, 2)) {
    run(`$("stopRoad").value = ${JSON.stringify(road.id)};`);
    assert.throws(
      () => run('stopFromFields("stop-1")'),
      /both incoming and outgoing/,
    );
  }
  run(
    '$("stopRoad").value = "connected"; $("stopX").value = "4"; $("stopY").value = "0";',
  );
  assert.equal(run('stopFromFields("stop-1").road_id'), "connected");
});

function referencePlan(run) {
  run(`plan = {
    stops: [
      {id: "stop-1", name: "First", road_id: "connected", x: 4, y: 0},
      {id: "stop-2", name: "Second", road_id: "connected", x: 4, y: 5}
    ],
    lines: [{id: "source-route", name: "Reference", stops: ["stop-1", "stop-2"],
      buses: 2, headway_seconds: 600, runs: 12,
      route_links: ["connected", "no-incoming"]}]
  }; refreshEditors();`);
}

test("reference roads render as separate segments without invented connections", () => {
  const run = dashboard(roads);
  referencePlan(run);
  run("fixtureDrawing.calls.length = 0; draw();");
  const path = JSON.parse(
    run(`JSON.stringify(fixtureDrawing.calls.filter(
    (c) => c.color === selectedRouteColor && ["moveTo", "lineTo"].includes(c.method)
  ))`),
  );
  assert.deepEqual(
    path.map((c) => c.method),
    ["moveTo", "lineTo", "moveTo", "lineTo"],
  );
  assert.deepEqual(
    path.map((c) => c.args),
    [
      [54, 60],
      [54, 40],
      [50, 60],
      [50, 40],
    ],
  );
});

test("selecting a route immediately paints it red above other routes", () => {
  const run = dashboard(roads);
  referencePlan(run);
  run(`plan.lines.push({...plan.lines[0],id:"other-route",name:"Other route",route_links:["no-incoming"]});
    refreshEditors(); fixtureDrawing.calls.length=0;
    $("lineSelect").value="other-route"; $("lineSelect").onchange();`);
  const strokes=JSON.parse(run(`JSON.stringify(fixtureDrawing.calls.filter(c=>
    c.method==="stroke" && [selectedRouteColor,"#78939a"].includes(c.color)).map(c=>c.color))`));
  assert.deepEqual(strokes,["#78939a","#d62828"]);
  assert.match(run('$("selectedRouteLabel").textContent'), /Other route/);
  run(`fixtureDrawing.calls.length=0; $("lineSelect").value="source-route"; $("lineSelect").onchange();`);
  assert.equal(run('selectedLine'), "source-route");
  assert.equal(run('fixtureDrawing.calls.filter(c=>c.method==="moveTo" && c.color===selectedRouteColor).length'), 2);
  assert.match(run('$("selectedRouteLabel").textContent'), /Reference/);
});

test("imported service retains its timetable and locks stop-order changes", async () => {
  const run=dashboard(roads);
  referencePlan(run);
  run(`plan.lines[0].schedule=[{trip_id:"service-1",departure_seconds:[0,300]}];
    fillLine(); $("lineName").value="New route name";`);
  await run('$("updateLine").onclick()');
  assert.equal(run('plan.lines[0].schedule[0].trip_id'), "service-1");
  assert.equal(run('plan.lines[0].headway_seconds'), 600);
  assert.equal(run('orderButtons.every(item=>item.button.disabled)'), true);
  assert.equal(run('$("lineStopPicker").disabled'), true);
  run('orderButtons[1].button.onclick(); $("lineStopPicker").value="new-stop"; $("lineStopPicker").onchange();');
  assert.deepEqual(JSON.parse(run('JSON.stringify(draftOrder)')), ["stop-1","stop-2"]);
});

test("renaming a stop preserves its reference route; moving it clears the route", async () => {
  const run = dashboard(roads);
  referencePlan(run);
  run('$("stopName").value = "Renamed";');
  await run('$("updateStop").onclick();');
  assert.equal(run("plan.stops[0].name"), "Renamed");
  assert.equal(run("plan.lines[0].route_links.length"), 2);
  run('$("stopY").value = "2";');
  await run('$("updateStop").onclick();');
  assert.equal(run("plan.stops[0].y"), 2);
  assert.equal(run("plan.lines[0].route_links"), undefined);
});

test("line rename preserves operating settings; custom stop reordering clears its reference path", async () => {
  const run = dashboard(roads);
  referencePlan(run);
  run('$("lineName").value = "Renamed route";');
  await run('$("updateLine").onclick();');
  assert.equal(run("plan.lines[0].name"), "Renamed route");
  assert.equal(run("plan.lines[0].headway_seconds"), 600);
  assert.equal(run("plan.lines[0].buses"), 2);
  assert.equal(run("plan.lines[0].runs"), 12);
  assert.equal(run("plan.lines[0].route_links.length"), 2);
  run("draftOrder.reverse();");
  await run('$("updateLine").onclick();');
  assert.equal(run("plan.lines[0].stops[0]"), "stop-2");
  assert.equal(run("plan.lines[0].route_links"), undefined);
});

test("removing a route stop clears its reference path", () => {
  const run = dashboard(roads);
  referencePlan(run);
  run('$("removeStop").onclick();');
  assert.equal(run("plan.stops.length"), 1);
  assert.equal(run("plan.lines[0].route_links"), undefined);
});

test("hundreds of taxis draw at simulator positions and skip missing coordinates", () => {
  const run = dashboard(roads);
  run(`state.taxis = {taxis: Array.from({length: 300}, (_, i) =>
    ({taxiId: i, x: i, y: 2 * i, state: 6}))};
    state.taxis.taxis.push({taxiId: 999}, {taxiId: 998, x: null, y: null});
    state.buses = [{busId: 500, x: 10, y: 20}];
    fixtureDrawing.calls.length = 0; draw();`);
  const points = JSON.parse(
    run(`JSON.stringify(fixtureDrawing.calls.filter(
    (c) => c.method === "arc"
  ).map((c) => c.args))`),
  );
  assert.equal(points.length, 300);
  assert.deepEqual(points[0].slice(0, 3), [50, 50, 3.5]);
  assert.deepEqual(points[299].slice(0, 3), [349, -548, 3.5]);
  assert.equal(
    run('fixtureDrawing.calls.filter((c) => c.method === "fillRect").length'),
    1,
  );
});

test("fleet summary separates observed taxis from the owned six-seat experiment fleet", () => {
  const run = dashboard(roads);
  run(`state = {mode: "live", demand: {mode: "events", events: []}, buses: [],
    microtransit: {fleet_size: 1},
    taxis: {taxis: [{taxiId: 1, state: 6, x: 10, y: 10},
                   {taxiId: 2, state: 1, x: 20, y: 20},
                   {taxiId: 3, state: 0}], availableTaxiSummary: {"1": 1}}};
    renderState();`);
  assert.match(run('$("fleetSummary").textContent'), /3 observed taxis \(2 mapped\)/);
  assert.match(run('$("fleetSummary").textContent'), /Experiment microtransit vehicles registered: 1 \(6 seats each\)/);
  assert.match(run('$("fleetSummary").textContent'), /1 available/);
  assert.match(run('$("fleetSummary").textContent'), /1 picking up/);
  assert.match(run('$("fleetSummary").textContent'), /1 carrying passengers/);
  assert.match(run('$("metricNote").textContent'), /only microtransit vehicles created for this experiment; other native taxis/);
  run('state.microtransit.fleet_size = 0; renderState();');
  assert.match(run('$("fleetSummary").textContent'), /3 observed taxis.*Experiment microtransit vehicles registered: 0/);
});

function eighteenStops(run) {
  run(`plan = {stops: Array.from({length: 18}, (_, i) =>
    ({id: "s" + i, name: "Stop " + (i + 1), road_id: "connected", x: i, y: i})), lines: []};
    plan.lines = [{id: "line-1", name: "Birmingham", stops: plan.stops.map((s) => s.id)}];
    state = {...state, stops: plan.stops, lines: plan.lines, step_size: 0.2,
      demand: {mode: "uniform", interval_seconds: 60, bus_passengers_per_od: 1,
        taxi_passengers_per_od: 1, max_wait_seconds: 600}};
    fillDemandFields(); refreshEditors();`);
}

test("legacy uniform scenarios retain an accurate read-only demand summary", () => {
  const run = dashboard(roads);
  eighteenStops(run);
  assert.equal(run("uniformDemandTotals(state.demand, state).requests"), 459);
  run(`state.seconds=1230; state.demand_started=true; state.demand_batches=21;
    state.metrics={generated_requests:9639,generated_passengers:9639}; renderState();`);
  assert.match(run('$("demandLabel").textContent'), /21 batches.*459.*9,639/);
  assert.equal(run('$("generatedRequests").textContent'), "9,639");
  assert.equal(run('$("annualDemandFields").hidden'), true);
  assert.equal(run('$("applyDemandModel").hidden'), true);
});

test("legacy demand counts distinct shared pairs and fractional parties correctly", () => {
  const run = dashboard(roads);
  eighteenStops(run);
  run(`plan.lines.push({...plan.lines[0],id:"other"}); state.demand.bus_passengers_per_od=1.25;
    state.demand.taxi_passengers_per_od=0;`);
  assert.equal(run("uniformDemandTotals(state.demand,state).requests"), 153);
  assert.equal(run("uniformDemandTotals(state.demand,state).passengers"), 191.25);
  run("state.demand.bus_passengers_per_od=0.25; state.demand.taxi_passengers_per_od=0.1;");
  assert.equal(run("uniformDemandTotals(state.demand,state).requests"), 68.85);
});

function annualStudy(run) {
  eighteenStops(run);
  run(`state.demand={mode:"events",events:[]}; state.microtransit_capacity=6;
    state.simulation_seed=42; state.simulation_seed_editable=true;
    state.demand_model={base_mean_requests_per_day:200,mean_requests_per_day:200,multiplier:1,daily_cv:0.25,seed:42,
      profile_source:"Annual completed-trip observations",training_day_count:240,
      generated_requests:1400,generated_passengers:1490};
    fillDemandFields(); fillSimulationSeed(); renderState();`);
}

test("annual controls show daily mean and variability without implying observed weekends", () => {
  const run = dashboard(roads);
  annualStudy(run);
  assert.equal(Number(run('$("meanDailyRequests").value')), 200);
  assert.equal(Number(run('$("dailyDemandCv").value')), 0.25);
  assert.match(run('$("annualDemandEstimate").textContent'), /200 requests per day.*approximate daily standard deviation 50 requests/);
  assert.equal(run('$("demandMultiplierValue").textContent'), "1.00\u00d7");
  assert.match(run('$("annualProfile").textContent'), /240 source days/);
  assert.match(run('$("annualDemandAssumption").textContent'), /not an observed weekend replay/);
  assert.match(run('$("demandLabel").textContent'), /1,400 generated microtransit requests.*1,490 passengers/);
  run('$("meanDailyRequests").value="150"; $("dailyDemandCv").value="0.4"; renderState();');
  assert.equal(run('$("meanDailyRequests").value'), "150");
  assert.match(run('$("annualDemandEstimate").textContent'), /standard deviation 60 requests/);
});

test("generating an annual experiment saves the plan then sends only model parameters", async () => {
  const run = dashboard(roads);
  annualStudy(run);
  run(`$("meanDailyRequests").value="120"; $("demandMultiplier").value="1.5";
    $("dailyDemandCv").value="0.5"; $("annualDemandSeed").value="0";
    modelCalls=[]; api=async(path,body)=>{modelCalls.push({path,body});
      if(path==="/api/scenario")return {...state,stops:body.stops,lines:body.lines};
      if(path==="/api/demand_model")return {...state,demand_model:{...state.demand_model,...body,
        mean_requests_per_day:body.base_mean_requests_per_day*body.multiplier,
        generated_requests:841,generated_passengers:900}};
      throw Error("Unexpected API request");};`);
  await run('$("applyDemandModel").onclick()');
  assert.deepEqual(JSON.parse(run('JSON.stringify(modelCalls.map(call=>call.path))')),
    ["/api/scenario","/api/demand_model"]);
  assert.deepEqual(JSON.parse(run('JSON.stringify(modelCalls[1].body)')),
    {base_mean_requests_per_day:120,multiplier:1.5,daily_cv:0.5,seed:0});
  assert.equal(Number(run('$("meanDailyRequests").value')), 120);
  assert.equal(run('state.demand_model.mean_requests_per_day'), 180);
  assert.equal(run('state.demand_model.generated_requests'), 841);
  assert.match(run('$("demandLabel").textContent'), /841 generated microtransit requests/);
  assert.equal(run('busy'), false);
});

test("annual controls reject out-of-range values and lock after deployment", async () => {
  const run = dashboard(roads);
  annualStudy(run);
  run('modelCalls=[]; api=async(path)=>{modelCalls.push(path);return state;};');
  for (const [field,value] of [["meanDailyRequests",""],["meanDailyRequests","5001"],
    ["meanDailyRequests","-1"],["dailyDemandCv","3.1"],["dailyDemandCv","-0.1"],
    ["annualDemandSeed","0.5"],["annualDemandSeed","4294967296"],
    ["demandMultiplier","-0.05"],["demandMultiplier","3.05"]]) {
    run(`fillDemandFields(); $("${field}").value=${JSON.stringify(value)};`);
    await run('$("applyDemandModel").onclick()');
    assert.equal(run('modelCalls.length'), 0);
    assert.equal(run('$("notice").className'), "error");
  }
  run('fillDemandFields(); state.deployment_started=true; renderControls();');
  for (const id of ["meanDailyRequests","demandMultiplier","dailyDemandCv","annualDemandSeed","applyDemandModel"])
    assert.equal(run(`$("${id}").disabled`), true);
  await run('$("applyDemandModel").onclick()');
  assert.equal(run('modelCalls.length'), 0);
});

test("demand multiplier previews scaled volume without changing the base or active demand", async () => {
  const run=dashboard(roads);
  annualStudy(run);
  run('$("demandMultiplier").value="1.5"; $("demandMultiplier").oninput();');
  assert.equal(Number(run('$("meanDailyRequests").value')),200);
  assert.match(run('$("annualDemandEstimate").textContent'), /300 requests per day.*standard deviation 75 requests/);
  assert.equal(run('state.demand_model.mean_requests_per_day'),200);
  assert.equal(run('$("demandMultiplierValue").textContent'),"1.50\u00d7");
  run('renderState();');
  assert.equal(run('$("demandMultiplier").value'),"1.5");
  run('$("demandMultiplier").value="0"; $("demandMultiplier").oninput();');
  assert.match(run('$("annualDemandEstimate").textContent'), /0 requests per day.*standard deviation 0 requests/);
  run('$("meanDailyRequests").value="2500"; $("demandMultiplier").value="3"; modelCalls=[]; api=async(path)=>{modelCalls.push(path);return state;};');
  await run('$("applyDemandModel").onclick()');
  assert.equal(run('modelCalls.length'),0);
  assert.match(run('$("notice").textContent'), /scaled mean from 0 to 5000/);
});

test("higher nominal demand can retain lower realized counts with an explicit sampling caveat", async () => {
  const run=dashboard(roads);
  annualStudy(run);
  assert.equal(run('$("annualDemandSamplingNote").hidden'),false);
  assert.match(run('$("annualDemandSamplingNote").textContent'),/expected mean, not the exact sampled total/);
  assert.match(run('$("annualDemandSamplingNote").textContent'),/Identical settings and seed repeat/);
  assert.match(run('$("annualDemandSamplingNote").textContent'),/higher multiplier can produce fewer requests even with the same seed/);
  assert.match(run('$("annualDemandSamplingNote").textContent'),/Compare multiple demand seeds/);
  run(`$("demandMultiplier").value="1.5"; api=async(path,body)=>{
    if(path==="/api/scenario")return {...state,stops:body.stops,lines:body.lines};
    if(path==="/api/demand_model")return {...state,demand_model:{...state.demand_model,...body,
      mean_requests_per_day:body.base_mean_requests_per_day*body.multiplier,generated_requests:1356}};
    throw Error("Unexpected API request");};`);
  await run('$("applyDemandModel").onclick()');
  assert.equal(run('state.demand_model.mean_requests_per_day'),300);
  assert.equal(run('state.demand_model.generated_requests'),1356);
  assert.match(run('$("annualDemandEstimate").textContent'),/300 requests per day/);
  assert.match(run('$("demandLabel").textContent'),/1,356 generated microtransit requests/);
  run('state.demand_model=null; renderDemandEstimate();');
  assert.equal(run('$("annualDemandSamplingNote").hidden'),true);
  assert.equal(run('$("annualDemandSamplingNote").textContent'),"");
});

test("weekday model reports applied weekday moments, observed zeros and missing-date fallback distinctly", () => {
  const run=dashboard(roads);
  annualStudy(run);
  run(`state.demand_model={...state.demand_model,generator_version:"annual_weekday_v2",daily_cv:0.2,
    daily_cv_max:4.5,calendar_assumption:"Missing source dates are excluded; observed zero days remain zero.",
    warnings:["Sunday uses pooled fallback."],
    weekday_profiles:["Monday","Tuesday","Wednesday","Thursday","Friday","Saturday","Sunday"].map((name,i)=>({
      weekday:i,weekday_name:name,training_day_count:i===6?0:4,positive_demand_day_count:i===5||i===6?0:4,
      missing_source_day_count:i===6?52:48,profile_basis:i===6?"pooled_fallback_no_observed_days":"weekday_observed",
      empirical_mean_requests_per_day:i===5?0:100+i*10,empirical_std_requests_per_day:i===5?0:20,
      effective_mean_requests_per_day:i===5?0:200+i*20,effective_std_requests_per_day:i===5?0:40,
      warnings:i===6?["No Sunday source dates; not observed zero."]:[]}))};
    fillDemandFields();renderState();`);
  assert.equal(run('Number($("dailyDemandCv").max)'),4.5);
  assert.match(run('$("annualDemandEstimate").textContent'),/averaged equally across Monday-Sunday/);
  assert.match(run('$("annualDemandEstimate").textContent'),/Within-weekday variability.*40 requests RMS standard deviation/);
  assert.match(run('$("annualDemandSamplingNote").textContent'),/fixed seed and CV.*cannot reduce sampled full-day counts/);
  assert.doesNotMatch(run('$("annualDemandSamplingNote").textContent'),/higher multiplier can produce fewer/);
  assert.match(run('$("annualDemandAssumption").textContent'),/observed zero days remain zero.*Sunday uses pooled fallback/);
  assert.equal(run('$("weekdayDemandTable").hidden'),false);
  assert.equal(run('$("weekdayDemandTable").children[0].children[1].children.length'),7);
  assert.equal(run('$("weekdayDemandTable").children[0].children[1].children[5].children[1].textContent'),"0");
  assert.match(run('$("weekdayDemandTable").children[0].children[1].children[5].children[4].textContent'),/Observed zero eligible demand/);
  assert.match(run('$("weekdayDemandTable").children[0].children[1].children[6].children[4].textContent'),/Pooled fallback: no observed dates.*52 missing source dates.*not observed zero/);
  run('$("dailyDemandCv").value="4.5";renderDemandEstimate();');
  assert.equal(run('validDemandModel(demandModelFromFields())'),true);
  run('$("dailyDemandCv").value="0";renderDemandEstimate();');
  assert.match(run('$("annualDemandEstimate").textContent'),/CV 0 keeps weekday differences/);
  // Draft previews do not relabel the last applied weekday profile as new demand.
  assert.equal(run('$("weekdayDemandTable").children[0].children[1].children[0].children[2].textContent'),"40");
  run('state.demand_model=null;renderDemandEstimate();');
  assert.equal(run('$("weekdayDemandTable").hidden'),true);
  assert.equal(run('$("weekdayDemandTable").children.length'),0);
});

test("simulation seed is applied independently and explicit retries reach the server", async () => {
  const run=dashboard(roads);
  annualStudy(run);
  run(`seedCalls=[]; api=async(path,body)=>{seedCalls.push({path,body});return {...state,simulation_seed:body.seed};};
    $("simulationSeed").value="17";`);
  await run('$("applySimulationSeed").onclick()');
  assert.deepEqual(JSON.parse(run('JSON.stringify(seedCalls)')),[{path:"/api/simulation_seed",body:{seed:17}}]);
  assert.equal(run('state.demand_model.seed'),42);
  assert.equal(Number(run('$("simulationSeed").value')),17);
  await run('$("applySimulationSeed").onclick()');
  assert.equal(run('seedCalls.length'),2);
  assert.equal(run('seedCalls[1].body.seed'),17);
  run('$("simulationSeed").value="18"; renderState();');
  assert.equal(run('$("simulationSeed").value'),"18");
});

test("simulation seed validates text and respects attached or deployed session locks", async () => {
  const run=dashboard(roads);
  annualStudy(run);
  run('seedCalls=[]; api=async(path)=>{seedCalls.push(path);return state;};');
  for(const seed of ["","-1","1.5","1e3","2147483648","not a seed"]) {
    run(`$("simulationSeed").value=${JSON.stringify(seed)};`);
    await run('$("applySimulationSeed").onclick()');
    assert.equal(run('seedCalls.length'),0);
    assert.match(run('$("notice").textContent'), /integer simulation seed/);
  }
  for(const setting of ["state.simulation_seed_editable=false", "state.simulation_seed_editable=true; state.deployment_started=true"]) {
    run(`${setting}; $("simulationSeed").value="7"; renderControls();`);
    assert.equal(run('$("simulationSeed").disabled'),true);
    assert.equal(run('$("applySimulationSeed").disabled'),true);
    await run('$("applySimulationSeed").onclick()');
    assert.equal(run('seedCalls.length'),0);
  }
});

test("deploy first applies an edited simulation seed then saves and deploys the plan", async () => {
  const run=dashboard(roads);
  annualStudy(run);
  run(`$("simulationSeed").value="0"; $("taxiCount").value="12"; deployCalls=[];
    api=async(path,body)=>{deployCalls.push({path,body});
      if(path==="/api/simulation_seed")return {...state,simulation_seed:body.seed};
      if(path==="/api/scenario")return {...state,...body};
      if(path==="/api/deploy")return {...state,deployment_started:true,deployed:true};
      throw Error("Unexpected request");};`);
  await run('$("deploy").onclick()');
  assert.deepEqual(JSON.parse(run('JSON.stringify(deployCalls.map(call=>call.path))')),
    ["/api/simulation_seed","/api/scenario","/api/deploy"]);
  assert.equal(run('deployCalls[0].body.seed'),0);
  assert.equal(run('deployCalls[2].body.taxi_count'),12);
  assert.equal(run('$("simulationSeed").disabled'),true);
});

test("microtransit metrics use native measurements with explicit units, excluding legacy bus totals", () => {
  const run=dashboard(roads);
  annualStudy(run);
  run(`state.mode="live"; state.metrics={total_vehicle_mileage_miles:125.125,served_passengers:24,
    service_rate_percent:80,average_waiting_time_seconds:150,total_deadhead_mileage_miles:40.5,
    total_vacant_time_seconds:5400,total_energy_kwh:33.375,completed_passengers:999,
    service_percent:99,mean_pending_wait_seconds:9999}; renderState();`);
  assert.equal(run('$("vehicleMileage").textContent'),"125.13");
  assert.equal(run('$("completed").textContent'),"24");
  assert.equal(run('$("score").textContent'),"80%");
  assert.equal(run('$("wait").textContent'),"2.5");
  assert.equal(run('$("deadheadMileage").textContent'),"40.5");
  assert.equal(run('$("vacantTime").textContent'),"1.5");
  assert.equal(run('$("totalEnergy").textContent'),"33.38");
  assert.match(run('$("metricNote").textContent'), /fixed-route buses are excluded/i);
  run(`state.metrics={total_vehicle_mileage_miles:0,served_passengers:0,service_rate_percent:0,
    average_waiting_time_seconds:0,total_deadhead_mileage_miles:0,total_vacant_time_seconds:0,total_energy_kwh:0}; renderState();`);
  for(const id of ["vehicleMileage","completed","wait","deadheadMileage","vacantTime","totalEnergy"])
    assert.equal(run(`$("${id}").textContent`),"0");
  assert.equal(run('$("score").textContent'),"0%");
});

test("preview and unavailable native metrics stay unavailable rather than using pending wait", () => {
  const run=dashboard(roads);
  annualStudy(run);
  for(const mode of ["preview","live"]) {
    run(`state.mode=${JSON.stringify(mode)}; state.metrics={completed_passengers:99,mean_pending_wait_seconds:33,service_percent:90}; renderState();`);
    for(const id of ["vehicleMileage","completed","score","wait","deadheadMileage","vacantTime","totalEnergy"])
      assert.equal(run(`$("${id}").textContent`),"\u2014");
  }
  run('state.mode="preview"; state.metrics={served_passengers:5,average_waiting_time_seconds:40,total_energy_kwh:3}; renderState();');
  assert.equal(run('$("completed").textContent'),"\u2014");
  assert.equal(run('$("wait").textContent'),"\u2014");
  assert.equal(run('$("totalEnergy").textContent'),"\u2014");
});

test("calibration stays pending for loaded inputs and follows explicit run validation", () => {
  const run=dashboard(roads);
  annualStudy(run);
  run('state.baseline={status:"loading"}; renderState();');
  assert.match(run('$("calibrationStatus").textContent'), /still loading/);
  run('state.baseline.status="ready"; state.calibration={title:"Source inputs ready"}; renderState();');
  assert.match(run('$("calibrationStatus").textContent'), /Calibration pending.*no validated calibration profile/);
  assert.equal(run('$("calibrationStatus").attributes["data-status"]'),"pending_targets");
  run('state.calibration_run={status:"running",message:"Seed 17 is in progress"}; renderState();');
  assert.match(run('$("calibrationStatus").textContent'), /in progress.*Seed 17/);
  run('state.calibration_run={status:"unvalidated",message:"Waiting-time target is not met"}; renderState();');
  assert.match(run('$("calibrationStatus").textContent'), /unvalidated.*not met/);
  run('state.calibration_run={status:"unvalidated",reference_status:"calibrated",message:"Simulation period differs"}; renderState();');
  assert.match(run('$("calibrationStatus").textContent'), /Calibrated reference; this scenario has changed.*Simulation period differs/);
  run(`state.calibration_run={status:"calibrated",message:"All required runs passed",
    checks:[{label:"Pickup wait",target:5,simulated:4.9,passed:true,note:"Validated target"}]}; renderState();`);
  assert.match(run('$("calibrationStatus").textContent'), /checks passed/);
  assert.equal(run('$("calibrationRunChecks").hidden'),false);
  assert.equal(run('$("calibrationRunChecks").children[0].children[1].children[0].children[3].textContent'),"Passed");
});

test("interface exposes empirical controls and six-seat microtransit without raw editors", () => {
  const html=fs.readFileSync("demo/transit_dashboard/web/index.html","utf8");
  const ids=new Set([...html.matchAll(/id="([^"]+)"/g)].map(match=>match[1]));
  for(const match of source.matchAll(/\$\("([^"]+)"\)/g))
    assert.ok(ids.has(match[1]), `Missing DOM node ${match[1]}`);
  for(const id of ["demandInterval","busDemand","taxiDemand","demandSeed","maxWait",
    "demandFile","lineBuses","lineHeadway","lineRuns","scheduleTable"])
    assert.doesNotMatch(html,new RegExp(`id="${id}"`));
  assert.match(html,/Within-weekday variability \(CV\)/);
  assert.match(html,/6 passenger seats per vehicle/);
  assert.match(html,/Microtransit fleet/);
  assert.match(html, /href="\/api\/requests\.csv">Picked-up requests CSV/);
});

test("empty sampled batches still appear in the active summary", () => {
  const run = dashboard(roads);
  eighteenStops(run);
  run(`state.demand.bus_passengers_per_od = 0.001; state.demand.taxi_passengers_per_od = 0;
    state.demand_started = true; state.demand_batches = 2;
    state.metrics = {generated_requests: 0, generated_passengers: 0}; renderState();`);
  assert.match(
    run('$("demandLabel").textContent'),
    /2 batches; sampled 0 requests \/ 0 passengers/,
  );
});

test("CARLA tab uses read-only previews and keeps the network view accessible", async () => {
  const run = dashboard(roads);
  eighteenStops(run);
  run(`state.city = "Town12"; renderState();
    cameraCalls = []; previewDelays = [];
    setTimeout = (callback, delay) => { previewDelays.push(delay); return 1; };
    fetch = async (path, options) => {
      cameraCalls.push({path, options});
      return {ok:true, json:async()=>({available:true,frame:17,selected_vehicle:7,
        image:"data:image/jpeg;base64,test",message:"Live frame"})};
    }; setWorkspaceTab("carla");`);
  // Wait for the shared asynchronous handler to finish its mocked HTTP read.
  await run("Promise.resolve().then(()=>Promise.resolve())");
  assert.equal(run('$("carlaTab").hidden'), false);
  assert.equal(run('$("networkPanel").hidden'), true);
  assert.equal(run('$("carlaPanel").hidden'), false);
  assert.equal(run('$("networkFitControls").hidden'), true);
  assert.match(run('$("carlaFrame").textContent'), /17.*Following bus 7/);
  assert.equal(run('$("carlaImage").src'), "data:image/jpeg;base64,test");
  assert.equal(run("cameraCalls[0].path"), "/api/carla");
  assert.equal(run("cameraCalls[0].options.method"), undefined);
  assert.equal(run("previewDelays[0]"), 5000);
  run('$("carlaTab").onkeydown({key:"ArrowLeft",preventDefault(){}})');
  assert.equal(run('$("networkPanel").hidden'), false);
  assert.equal(run('$("networkTab").attributes["aria-selected"]'), "true");
});

test("startup uses the demo refresh interval without overwriting later step edits", async () => {
  for (const interval of [5, 30]) {
    const run = dashboard(roads, {
      city: interval === 5 ? "Town12" : "Birmingham",
      mode: "preview", stops: [], lines: [], buses: [],
      refresh_interval_seconds: interval,
      demand: {mode: "events", events: []},
    });
    await new Promise(setImmediate);
    assert.equal(run('$("stepSeconds").value'), interval);
    run('$("stepSeconds").value = 12; renderState();');
    assert.equal(run('$("stepSeconds").value'), 12);
  }
});

test("six bus cameras retain paused frames and discard images when selection changes", () => {
  const run = dashboard(roads);
  run(`preview = {available:true, selected_vehicle:7, bus_cameras:{vehicle_id:7, generation:1,
    views:["front_left", "front", "front_right", "rear_left", "rear", "rear_right"].map(id =>
      ({id, label:id.replaceAll("_", " "), frame:12, image:"data:image/jpeg;base64," + id}))}};
    renderBusCameras(preview);`);
  assert.equal(run('$("busCameraGrid").children.length'), 6);
  assert.equal(run('busCameraNodes.get("rear").image.alt'), "Bus 7: rear");
  run(`previousImage = busCameraNodes.get("front").image;
    preview.bus_cameras.views.forEach(view => delete view.image);
    renderBusCameras(preview);`);
  assert.equal(run('busCameraNodes.get("front").image === previousImage'), true);
  assert.equal(run('busCameraNodes.get("front").image.src'), "data:image/jpeg;base64,front");
  run(`preview.selected_vehicle = 9; preview.bus_cameras.vehicle_id = 9;
    preview.bus_cameras.generation = 2;
    preview.bus_cameras.views.forEach(view => view.frame = null);
    renderBusCameras(preview);`);
  assert.equal(run('busCameraNodes.get("front").image === previousImage'), false);
  assert.equal(run('busCameraNodes.get("front").image.hidden'), true);
  assert.match(run('$("busCameraTitle").textContent'), /Bus 9/);
  run('renderBusCameras({available:true, selected_vehicle:null})');
  assert.equal(run('$("busCameraGrid").children.length'), 0);
  assert.match(run('$("busCameraMessage").textContent'), /Select a bus/);
});

test("CARLA polling forwards the multi-camera cursor and ignores a retired selection", async () => {
  const run = dashboard(roads);
  run(`state.city="Town12"; workspaceTab="carla"; cameraCalls=[];
    api=async path => {cameraCalls.push(path); return {available:true,frame:12,
      cursor:"12|1|front:12,rear:11",bus_cameras:{vehicle_id:7,generation:1,views:[]}};};`);
  await run("refreshCarlaPreview()");
  await run("refreshCarlaPreview()");
  assert.equal(run("cameraCalls[1]"), "/api/carla?after=12%7C1%7Cfront%3A12%2Crear%3A11");
  run(`api=()=>new Promise(resolve=>finishCamera=resolve);
    pendingCamera=refreshCarlaPreview();
    ++carlaSelectionRevision;
    renderBusCameras({available:true, selected_vehicle:9});
    finishCamera({available:true,selected_vehicle:7,
      bus_cameras:{vehicle_id:7,generation:1,views:[{id:"front", label:"Front", frame:12,image:"old"}]}});`);
  await run("pendingCamera");
  assert.equal(run('$("busCameraGrid").children.length'), 0);
  assert.doesNotMatch(run('$("busCameraTitle").textContent'), /Bus 7/);
});

test("completed CARLA advances fetch a new frame immediately", async () => {
  const run = dashboard(roads);
  eighteenStops(run);
  run(`state.city = "Town12"; workspaceTab = "carla";
    $("stepSeconds").value = 5; stepCalls = [];
    fetch = async (path, options) => {
      stepCalls.push({path, options});
      return {ok:true, json:async()=>path === "/api/step"
        ? {...state, seconds:5} : {available:true,frame:18,message:"Live frame"}};
    };`);
  await run("advance()");
  assert.equal(run("JSON.parse(stepCalls[0].options.body).seconds"), 5);
  assert.equal(run("stepCalls[1].path"), "/api/carla");
  assert.match(run('$("carlaFrame").textContent'), /18/);
});

function liveProgressStudy(run) {
  eighteenStops(run);
  run(`state.mode="live"; state.city="Birmingham"; state.tick=0; state.seconds=0;
    state.deployed=true; state.deployment_started=true; state.selected_vehicle=9;
    state.refresh_interval_seconds=30; state.taxis={taxis:[{taxiId:1,x:4,y:0}]};
    $("stepSeconds").value=300; timers=[]; cleared=[]; progressCalls=[];
    setTimeout=(callback,delay)=>{const token={callback,delay};timers.push(token);return token;};
    clearTimeout=token=>cleared.push(token);
    api=(path,body)=>{progressCalls.push({path,body});
      if(path==="/api/step")return new Promise((resolve,reject)=>{finishStep=resolve;failStep=reject;});
      if(path==="/api/progress")return new Promise((resolve,reject)=>{finishProgress=resolve;failProgress=reject;});
      throw Error("Unexpected endpoint "+path);};
    pendingAdvance=advance();`);
}

test("long live advances render real intermediate snapshots before the step resolves", async () => {
  const run=dashboard(roads);
  liveProgressStudy(run);
  assert.equal(run('progressCalls.length'),1);
  assert.equal(run('progressCalls[0].path'),"/api/step");
  assert.equal(run('timers[0].delay'),750);
  run('poll=timers.shift().callback();');
  assert.equal(run('progressCalls[1].path'),"/api/progress");
  assert.equal(run('progressCalls[1].body'),undefined);
  assert.equal(run('timers.length'),0); // No second read while one is in flight.
  run(`finishProgress({partial_state:true,progress_revision:1,tick:150,seconds:30,
    selected_vehicle:7,buses:[{busId:9,x:40,y:8}],taxis:{taxis:[{taxiId:1,x:15,y:5}]},
    metrics:{generated_requests:1},history:[]});`);
  await run('poll');
  assert.equal(run('state.tick'),150);
  assert.equal(run('state.taxis.taxis[0].x'),15);
  assert.equal(run('state.selected_vehicle'),9);
  assert.equal(run('advanceProgress.active'),true);
  assert.equal(run('timers.length'),1);
  assert.match(run('$("fleetSummary").textContent'),/completed simulator snapshots.*30 simulation seconds/);
  assert.equal(run('fixtureDrawing.calls.some(call=>call.method==="arc" && call.args[2]===3.5 && call.args[0]===screen([15,5])[0])'),true);
  run('finishStep({partial_state:true,tick:1500,seconds:300,taxis:{taxis:[{taxiId:1,x:80,y:10}]}});');
  await run('pendingAdvance');
  assert.equal(run('state.tick'),1500);
  assert.equal(run('state.taxis.taxis[0].x'),80);
  assert.equal(run('advanceProgress'),null);
  assert.equal(run('progressCalls.filter(call=>call.path==="/api/step").length'),1);
});

test("progress rejects unavailable, old and repeated frames and ignores late replies after completion", async () => {
  const run=dashboard(roads);
  liveProgressStudy(run);
  for(const update of [
    {available:false},
    {partial_state:true,progress_revision:2,tick:150,seconds:30,taxis:{taxis:[{taxiId:1,x:15,y:5}]}},
    {partial_state:true,progress_revision:3,tick:100,seconds:20,taxis:{taxis:[{taxiId:1,x:-1,y:5}]}},
    {partial_state:true,progress_revision:2,tick:200,seconds:40,taxis:{taxis:[{taxiId:1,x:-2,y:5}]}},
  ]) {
    run(`poll=timers.shift().callback(); finishProgress(${JSON.stringify(update)});`);
    await run('poll');
  }
  assert.equal(run('state.tick'),150);
  assert.equal(run('state.taxis.taxis[0].x'),15);
  run(`poll=timers.shift().callback();
    finishStep({partial_state:true,tick:1500,seconds:300,taxis:{taxis:[{taxiId:1,x:80,y:10}]}});`);
  await run('pendingAdvance');
  run('finishProgress({partial_state:true,progress_revision:99,tick:2000,seconds:400,taxis:{taxis:[{taxiId:1,x:-99,y:0}]}});');
  await run('poll');
  assert.equal(run('state.tick'),1500);
  assert.equal(run('state.taxis.taxis[0].x'),80);
  assert.equal(run('timers.length'),0);
});

test("a paused run keeps its current-step snapshots and polling failures never duplicate native steps", async () => {
  const run=dashboard(roads);
  liveProgressStudy(run);
  run('running=true; $("run").onclick(); poll=timers.shift().callback(); failProgress(Error("temporary read failure"));');
  await run('poll');
  assert.equal(run('running'),false);
  assert.equal(run('advanceProgress.active'),true);
  assert.equal(run('timers.length'),1);
  run(`poll=timers.shift().callback(); finishProgress({partial_state:true,progress_revision:1,
    tick:150,seconds:30,taxis:{taxis:[{taxiId:1,x:22,y:1}]}});`);
  await run('poll');
  assert.equal(run('state.taxis.taxis[0].x'),22);
  run('failStep(Error("native step failed"));');
  await assert.rejects(run('pendingAdvance'),/native step failed/);
  assert.equal(run('advanceProgress'),null);
  assert.equal(run('progressCalls.filter(call=>call.path==="/api/step").length'),1);
});

test("Birmingham does not expose a CARLA tab", () => {
  const run = dashboard(roads);
  eighteenStops(run);
  run('state.city="Birmingham"; renderState(); setWorkspaceTab("carla");');
  assert.equal(run('$("carlaTab").hidden'), true);
  assert.equal(run('$("networkPanel").hidden'), false);
});

test("reorder buttons update draft order and lock after deployment", () => {
  const run = dashboard(roads);
  referencePlan(run);
  assert.equal(run("orderButtons[0].button.disabled"), true); // First cannot move up.
  run('$("lineStops").scrollTop = 45; orderButtons[1].button.onclick();');
  assert.equal(run("draftOrder[0]"), "stop-2");
  assert.equal(run('$("lineStops").scrollTop'), 45);
  assert.equal(run("plan.lines[0].stops[0]"), "stop-1"); // Update line commits it.
  run("state.deployment_started = true; renderControls();");
  assert.equal(run("orderButtons.every(({button}) => button.disabled)"), true);
  run("orderButtons[1].button.onclick();");
  assert.equal(run("draftOrder[0]"), "stop-2");
});

test("route and stop tabs switch with mouse and keyboard", () => {
  const run = dashboard(roads);
  run('$("stopsTab").onclick();');
  assert.equal(run('$("stopsPanel").hidden'), false);
  assert.equal(run('$("routesPanel").hidden'), true);
  assert.equal(run('$("stopsTab").attributes["aria-selected"]'), "true");
  run('$("stopsTab").onkeydown({key: "ArrowLeft", preventDefault() {}});');
  assert.equal(run('$("routesPanel").hidden'), false);
  assert.equal(run('$("routesTab").tabIndex'), 0);
});

test("dense map labels keep the selected stop and preserve every marker", () => {
  const run = dashboard(roads);
  eighteenStops(run);
  run('selectedStop = "s5"; fixtureDrawing.calls.length = 0; draw();');
  const labels = JSON.parse(
    run(`JSON.stringify(fixtureDrawing.calls.filter(
    (c) => c.method === "fillText"
  ).map((c) => c.args[0]))`),
  );
  assert.equal(labels[0], "Stop 6");
  assert.ok(labels.length < 18);
  assert.equal(
    run('fixtureDrawing.calls.filter((c) => c.method === "arc").length'),
    18,
  );
});

function stopStudy(run) {
  referencePlan(run);
  run(`state = {...state, city:"Town12", mode:"preview", stops:plan.stops, lines:plan.lines,
    demand:{mode:"events",events:[]}, stop_selection:{candidates:[]}};
    siteCandidate = {name:"Candidate 1",stop_id:"stop-1",stop_name:"First",
      baseline:{x:4,y:0,road_id:"connected"},candidate:{x:4,y:8,road_id:"connected"},
      metrics:{relocation_m:8,road_snap_m:2,road_end_distance_m:2,nearest_stop_m:3},
      baseline_metrics:{relocation_m:0,road_snap_m:0,road_end_distance_m:10,nearest_stop_m:5},
      checks:[{label:"Bus route continuity",status:"pass",detail:"Directed paths exist."}],eligible:true};
    siteCalls = [];
    api = async (path, body) => {
      siteCalls.push({path, body:JSON.parse(JSON.stringify(body || {}))});
      if (path === "/api/scenario") return {...state,stops:JSON.parse(JSON.stringify(body.stops)),
        lines:body.lines.map(line=>({...line,route_links:["connected"]}))};
      if (path === "/api/stop_site") return {...state,stop_selection:{candidates:[siteCandidate]}};
      if (path.startsWith("/api/carla")) return {available:false,frame:null,message:"Live session required"};
      throw Error("Unexpected request " + path);
    }; renderState();`);
}

test("candidate inspection sends edited coordinates without moving the original stop", async () => {
  const run = dashboard(roads);
  stopStudy(run);
  run('$("stopX").value="6"; $("stopY").value="8"; $("stopRoad").value="connected";');
  await run('$("inspectSite").onclick()');
  assert.equal(run('siteCalls[0].path'), "/api/scenario");
  assert.equal(run('siteCalls[0].body.stops[0].y'), 0);
  assert.equal(run('siteCalls[1].path'), "/api/stop_site");
  assert.deepEqual(JSON.parse(run('JSON.stringify(siteCalls[1].body)')),
    {stop_id:"stop-1",x:6,y:8,road_id:"connected"});
  assert.equal(run('plan.stops[0].y'), 0);
  assert.equal(run('$("siteCandidates").children.length'), 1);
  assert.equal(run('$("siteCandidates").children[0].children.at(-1).disabled'), false);
  assert.equal(run('$("siteCandidates").children[0].children.at(-2).disabled'), false);
});

test("applying a candidate saves the location and displays the rebuilt server route", async () => {
  const run = dashboard(roads);
  stopStudy(run);
  run('state.stop_selection.candidates=[siteCandidate]; renderCandidates();');
  await run('$("siteCandidates").children[0].children.at(-1).onclick()');
  assert.equal(run('siteCalls[0].path'), "/api/scenario");
  assert.equal(run('siteCalls[0].body.stops[0].y'), 8);
  assert.equal(run('siteCalls[0].body.lines[0].route_links'), undefined);
  assert.equal(run('plan.stops[0].y'), 8);
  assert.deepEqual(JSON.parse(run('JSON.stringify(plan.lines[0].route_links)')), ["connected"]);
  assert.equal(run('workspaceTab'), "network");
  assert.match(run('$("notice").textContent'), /Candidate applied/);
});

test("a rejected candidate application restores the previous draft geometry", async () => {
  const run = dashboard(roads);
  stopStudy(run);
  run(`state.stop_selection.candidates=[siteCandidate]; renderCandidates();
    api=async()=>{throw Error("No directed path");};`);
  await run('$("siteCandidates").children[0].children.at(-1).onclick()');
  assert.equal(run('plan.stops[0].y'), 0);
  assert.equal(run('plan.lines[0].route_links.length'), 2);
  assert.match(run('$("notice").textContent'), /No directed path/);
  assert.equal(run('$("notice").className'), "error");
  assert.equal(run('busy'), false);
});

test("candidate actions remain locked after deployment and ineligible sites cannot be applied", () => {
  const run = dashboard(roads);
  stopStudy(run);
  run('siteCandidate.eligible=false; state.stop_selection.candidates=[siteCandidate]; renderCandidates();');
  assert.equal(run('$("siteCandidates").children[0].children.at(-1).disabled'), true);
  assert.equal(run('$("siteCandidates").children[0].children.at(-2).disabled'), false);
  run('siteCandidate.eligible=true; state.deployment_started=true; renderControls();');
  assert.equal(run('$("siteCandidates").children[0].children.at(-1).disabled'), true);
  assert.equal(run('$("siteCandidates").children[0].children.at(-2).disabled'), true);
  assert.equal(run('$("candidateMode").disabled'), true);
  assert.equal(run('$("inspectSite").disabled'), true);
});

test("map candidate picking evaluates the selected stop rather than adding a stop", async () => {
  const run = dashboard(roads);
  stopStudy(run);
  run('$("candidateMode").checked=true; $("candidateMode").onchange();');
  assert.equal(run('$("addMode").checked'), false);
  clickMap(run);
  await new Promise(setImmediate);
  assert.equal(run('plan.stops.length'), 2);
  assert.equal(run('siteCalls[1].path'), "/api/stop_site");
  assert.deepEqual(JSON.parse(run('JSON.stringify(siteCalls[1].body)')),
    {stop_id:"stop-1",x:0,y:0,road_id:null});
});

test("stop inspection frames are identified separately from a route overview", async () => {
  const run = dashboard(roads);
  stopStudy(run);
  run(`workspaceTab="carla"; api=async()=>({available:true,frame:2,selected_vehicle:null,
    stop_site:{stop_id:"stop-1"},message:"Stop-location inspection",image:"candidate-frame"});`);
  await run('refreshCarlaPreview()');
  assert.match(run('$("carlaFrame").textContent'), /[Ii]nspection/);
  assert.equal(run('$("carlaImage").src'), "candidate-frame");
});

function weeklyStudy(run) {
  referencePlan(run);
  run(`plan.lines=Array.from({length:18},(_,i)=>({...plan.lines[0],id:"pattern-"+i,
      route_id:String(i),schedule:[{trip_id:"trip-"+i,departure_seconds:[i*600,i*600+300]}]}));
    state={...state,city:"Birmingham",mode:"preview",seconds:0,stops:plan.stops,lines:plan.lines,
      deployed:true,deployment_started:true,at_horizon:false,simulation_horizon_seconds:604800,
      remaining_seconds:604800,microtransit_capacity:6,
      demand_model:{mean_requests_per_day:200,daily_cv:0.25,seed:42,generated_requests:1400},
      demand:{mode:"events",events:[{time_seconds:0,passengers:2},{time_seconds:86400,passengers:1}]},
      baseline:{status:"ready",service_date:"2023-06-05",start_time:"00:00:00",
        end_date:"2023-06-12",end_time:"00:00:00",duration_seconds:604800,
        fixed_transit:{route_count:18,daily_service:[{date:"2023-06-10",scheduled_runs:493},
          {date:"2023-06-11",scheduled_runs:0}]},observed:{retained_rows:2}}};
    renderState();`);
}

test("weekly timetable clocks keep calendar dates across midnight and local DST dates", () => {
  const run = dashboard(roads);
  weeklyStudy(run);
  assert.equal(run("serviceClock(86400)"), "2023-06-06 00:00:00");
  assert.equal(run("serviceClock(604800)"), "2023-06-12 00:00:00");
  run('state.baseline.start_time="23:30:00";');
  assert.equal(run("serviceClock(1800)"), "2023-06-06 00:00:00");
  run('state.baseline.service_date="2023-03-11"; state.baseline.start_time="00:00:00";');
  assert.equal(run("serviceClock(2*86400)"), "2023-03-13 00:00:00");
  run('state.baseline.service_date="2023-12-31";');
  assert.equal(run("serviceClock(86400)"), "2024-01-01 00:00:00");
  run('state.baseline=null;');
  assert.equal(run("serviceClock(25*3600)"), "25:00:00");
});

test("weekly baseline presents representative routes and empirical demand facts", () => {
  const run = dashboard(roads);
  weeklyStudy(run);
  assert.match(run('$("applicationSummary").textContent'), /18 transit routes.*one representative stop pattern per route/);
  assert.equal(run('$("baselineFacts").children[0].children[0].textContent'), "Transit routes");
  assert.equal(String(run('$("baselineFacts").children[0].children[1].textContent')), "18");
  assert.equal(run('$("baselineFacts").children[1].children[1].textContent'), "200");
  assert.equal(run('$("baselineFacts").children[2].children[1].textContent'), "6 seats");
  assert.equal(run('$("baselineFacts").children[3].children[1].textContent'), "7 days");
  run('state.seconds=86400; renderState();');
  assert.match(run('$("clock").textContent'), /Day 2.*00:00:00/);
  assert.match(run('$("clockLabel").textContent'), /2023-06-06.*local service time/);
});

test("compact weekly step responses retain imported timetables and demand events", async () => {
  const run = dashboard(roads);
  weeklyStudy(run);
  run(`originalLines=state.lines; originalDemand=state.demand; originalBaseline=state.baseline;
    $("stepSeconds").value=3600; compactCalls=[];
    api=async(path,body)=>{compactCalls.push({path,body});return {partial_state:true,seconds:3600,
      remaining_seconds:601200,at_horizon:false,metrics:{generated_requests:1,generated_passengers:2},
      stops:state.stops.map(stop=>({...stop,waiting:2}))};};`);
  await run("advance()");
  assert.equal(run("compactCalls.length"), 1);
  assert.equal(run("compactCalls[0].body.compact"), true);
  assert.equal(run("state.lines===originalLines"), true);
  assert.equal(run("state.demand===originalDemand"), true);
  assert.equal(run("state.baseline===originalBaseline"), true);
  assert.equal(run("plan.lines[0].schedule[0].trip_id"), "trip-0");
  assert.equal(run("plan.stops[0].waiting"), 2);
  assert.equal(run("state.demand.events.length"), 2);
  assert.equal(run('$("generatedRequests").textContent'), "1");
  assert.match(run('$("periodProgress").textContent'), /1 of 168 hours elapsed/);
});

test("running to the weekly horizon stops without another step or delay", async () => {
  const run = dashboard(roads);
  weeklyStudy(run);
  run(`state.seconds=604790; state.remaining_seconds=10; $("stepSeconds").value=3600;
    horizonCalls=[]; scheduledDelays=[];
    setTimeout=(callback,delay)=>{scheduledDelays.push(delay);return 1;};
    api=async(path,body)=>{horizonCalls.push({path,body});return {partial_state:true,seconds:604800,
      remaining_seconds:0,at_horizon:true,metrics:{generated_requests:2,generated_passengers:3}};};`);
  await run('$("run").onclick()');
  assert.equal(run("horizonCalls.length"), 1);
  assert.equal(run("horizonCalls[0].path"), "/api/step");
  assert.equal(run("scheduledDelays.length"), 0);
  assert.equal(run("running"), false);
  assert.equal(run("busy"), false);
  assert.equal(run('$("step").disabled'), true);
  assert.equal(run('$("run").disabled'), true);
  assert.equal(run('$("clock").textContent'), "Period complete");
  assert.match(run('$("clockLabel").textContent'), /2023-06-12/);
  assert.match(run('$("periodProgress").textContent'), /unfinished passengers are not counted as completed/);
});

test("weekly coverage renders absent source records separately from observed zero", () => {
  const run = dashboard(roads);
  weeklyStudy(run);
  run(`state.calibration={replay:{daily:[
      {date:"2023-06-10",raw_source_rows:0,raw_source_requests:0,source_requests:null,
        planned_passengers:0,coverage:"no_source_rows"},
      {date:"2023-06-11",raw_source_rows:0,raw_source_requests:0,source_requests:null,
        planned_passengers:0,coverage:"no_source_rows"},
      {date:"2023-06-09",raw_source_rows:5,raw_source_requests:0,source_requests:0,
        planned_passengers:0,coverage:"records_present"}],hourly:[
      {hour_label:"2023-06-10 08:00",hour:8,raw_source_requests:0,source_requests:null,planned_passengers:0,due_requests:0},
      {hour_label:"2023-06-11 08:00",hour:8,raw_source_requests:0,source_requests:null,planned_passengers:0,due_requests:0}]}};
    renderState(); dailyRows=$("calibrationDaily").children[0].children[1].children;
    hourlyRows=$("calibrationHourly").children[0].children[1].children;`);
  assert.equal(String(run("dailyRows[0].children[1].textContent")), "0");
  assert.equal(run("dailyRows[0].children[3].textContent"), "\u2014");
  assert.equal(String(run("dailyRows[2].children[3].textContent")), "0");
  assert.match(run("dailyRows[1].children[5].textContent"), /coverage unknown/);
  assert.equal(run("hourlyRows[0].children[0].textContent"), "2023-06-10 08:00");
  assert.equal(run("hourlyRows[1].children[0].textContent"), "2023-06-11 08:00");
  assert.equal(run("hourlyRows[1].children[2].textContent"), "—");
});

function intermodalStudy(run) {
  annualStudy(run);
  run(`state.service_strategy={mode:"intermodal",detour_ratio_limit:1.5,feeder_distance_ratio_limit:0.5,
    feeder_fleet_policy:"shared",feeder_reuse_radius_miles:5,
    transfer_buffer_seconds:60,max_bus_wait_seconds:null,connection_selection:"distance_only",access_speed_mps:8.33};
    fillServiceStrategy(); renderState(); strategyCalls=[];
    api=async(path,body)=>{strategyCalls.push({path,body});
      if(path==="/api/service_strategy") return {...state,service_strategy:{...body}};
      if(path==="/api/scenario") return {...state,...body};
      if(path==="/api/deploy") return {...state,deployment_started:true,deployed:true};
      throw Error("Unexpected endpoint "+path);};`);
}

test("reactive feeder controls preserve drafts, submit reuse policy, and identify the direct initial pool", async () => {
  const run=dashboard(roads);
  intermodalStudy(run);
  assert.equal(run('$("feederFleetPolicy").value'),"shared");
  run('$("feederFleetPolicy").value="reactive_bus_stop"; $("feederFleetPolicy").onchange(); renderState();');
  assert.equal(run('$("feederFleetPolicy").value'),"reactive_bus_stop");
  assert.equal(run('state.service_strategy.feeder_fleet_policy'),"shared");
  assert.equal(run('$("taxiCountLabel").textContent'),"Initial direct/fallback fleet");
  assert.match(run('$("feederFleetNote").textContent'),/separate six-seat feeder pool.*Reuse an available feeder taxi within 5 miles of pickup; when none qualifies, create one/);
  assert.match(run('$("feederFleetNote").textContent'),/After dropoff, feeder taxis park and remain available for later feeder requests/);
  assert.doesNotMatch(run('$("feederFleetNote").textContent'),/retires|retired after|serves one leg/);
  await run('applyServiceStrategy()');
  assert.equal(run('strategyCalls[0].body.feeder_fleet_policy'),"reactive_bus_stop");
  run('$("serviceStrategy").value="door_to_door"; renderServiceStrategyControls();');
  assert.equal(run('$("feederFleetPolicy").disabled'),true);
  assert.equal(run('$("taxiCountLabel").textContent'),"Microtransit fleet");
  assert.match(run('$("feederFleetNote").textContent'),/door-to-door baseline uses the initial shared fleet/);
  run('$("serviceStrategy").value="intermodal"; $("feederFleetPolicy").value="invalid";');
  await assert.rejects(run('applyServiceStrategy()'),/distance ratio/);
});

test("missing live fleet policy retains historical shared behavior without inventing a reactive default", () => {
  const run=dashboard(roads);
  intermodalStudy(run);
  run('delete state.service_strategy.feeder_fleet_policy; fillServiceStrategy();');
  assert.equal(run('$("feederFleetPolicy").value'),"shared");
  assert.match(run('$("feederFleetNote").textContent'),/share the initial six-seat fleet/);
});

test("feeder reuse radius defaults to five miles, preserves drafts, validates boundaries and locks by policy", async () => {
  const run=dashboard(roads);
  intermodalStudy(run);
  const html=fs.readFileSync("demo/transit_dashboard/web/index.html","utf8");
  const input=html.match(/<input[^>]*id="feederReuseRadius"[^>]*>/)[0];
  assert.match(input,/type="number".*min="0".*max="100".*value="5"/);
  assert.equal(Number(run('$("feederReuseRadius").value')),5);
  assert.equal(run('$("feederReuseRadius").disabled'),true); // Shared fleet.
  run('$("feederFleetPolicy").value="reactive_bus_stop"; $("feederFleetPolicy").onchange();');
  assert.equal(run('$("feederReuseRadius").disabled'),false);
  assert.match(run('$("feederReuseRadiusNote").textContent'),/within 5 miles of pickup, measured in projected map distance/);
  run('$("feederReuseRadius").value="3.5"; $("feederReuseRadius").oninput(); renderState();');
  assert.equal(run('$("feederReuseRadius").value'),"3.5");
  assert.equal(run('state.service_strategy.feeder_reuse_radius_miles'),5);
  await run('applyServiceStrategy()');
  assert.equal(run('strategyCalls[0].body.feeder_reuse_radius_miles'),3.5);
  for(const value of ["","-0.1","100.1","Infinity","NaN"]) {
    run(`fillServiceStrategy(); $("feederReuseRadius").value=${JSON.stringify(value)};`);
    await assert.rejects(run('applyServiceStrategy()'),/reuse radius from 0 to 100 miles/);
  }
  assert.equal(run('strategyCalls.length'),1);
  for(const value of [0,100]) {
    run(`$("feederReuseRadius").value="${value}";`);
    await run('applyServiceStrategy()');
    assert.equal(run('state.service_strategy.feeder_reuse_radius_miles'),value);
  }
  run('state.deployment_started=true; renderControls();');
  assert.equal(run('$("feederReuseRadius").disabled'),true);
});

test("loaded unlimited feeder reuse is explicit and survives unrelated edits until a finite radius is entered", async () => {
  const run=dashboard(roads);
  intermodalStudy(run);
  run('state.service_strategy.feeder_fleet_policy="reactive_bus_stop"; state.service_strategy.feeder_reuse_radius_miles=null; fillServiceStrategy();');
  assert.equal(run('$("feederReuseRadius").value'),"");
  assert.match(run('$("feederReuseRadiusNote").textContent'),/without a distance limit \(legacy unlimited reuse\)/);
  assert.equal(run('serviceStrategyFromFields().feeder_reuse_radius_miles'),null);
  run('$("detourRatio").value="1.6";');
  await run('applyServiceStrategy()');
  assert.equal(run('strategyCalls[0].body.feeder_reuse_radius_miles'),null);
  run('$("feederReuseRadius").value="5";');
  await run('applyServiceStrategy()');
  assert.equal(run('state.service_strategy.feeder_reuse_radius_miles'),5);
  run('$("feederReuseRadius").value="";');
  await assert.rejects(run('applyServiceStrategy()'),/reuse radius from 0 to 100 miles/);
  run('delete state.service_strategy.feeder_reuse_radius_miles; fillServiceStrategy();');
  assert.equal(run('serviceStrategyFromFields().feeder_reuse_radius_miles'),null);
});

test("fleet lifecycle counts distinguish cumulative reactive creation from current and peak active supply", () => {
  const run=dashboard(roads);
  intermodalStudy(run);
  run(`state.mode="live"; state.microtransit={fleet_size:25,initial_pool_size:20,created_vehicle_count:5,
    total_registered_vehicle_count:25,active_vehicle_count:24,retired_vehicle_count:1,peak_active_vehicle_count:25}; renderState();`);
  assert.match(run('$("fleetSummary").textContent'),/vehicles registered: 25/);
  assert.match(run('$("fleetLifecycleSummary").textContent'),/Initial pool: 20.*Reactive feeder taxis created: 5.*Active vehicles: 24.*Peak active vehicles: 25.*Retired vehicles: 1/);
  assert.match(run('$("fleetLifecycleSummary").textContent'),/created counts include only additional reactive taxis/);
  run('state.mode="preview"; renderState();');
  assert.equal(run('$("fleetLifecycleSummary").textContent'),"");
});

test("service controls reflect launcher settings, preserve draft edits, and lock after deployment", async () => {
  const run=dashboard(roads);
  intermodalStudy(run);
  assert.equal(run('$("serviceStrategyPanel").hidden'),false);
  assert.equal(run('$("serviceStrategy").value'),"intermodal");
  assert.equal(Number(run('$("transferBuffer").value')),60);
  assert.equal(Number(run('$("feederRatio").value')),0.5);
  assert.equal(run('$("feederRatioValue").textContent'),"0.5");
  run('$("detourRatio").value="1.7"; renderState();');
  assert.equal(run('$("detourRatio").value'),"1.7");
  run('$("serviceStrategy").value="door_to_door"; $("serviceStrategy").onchange();');
  assert.equal(run('$("detourRatio").disabled'),true);
  assert.equal(run('$("feederRatio").disabled'),true);
  assert.equal(run('$("applyServiceStrategy").disabled'),false);
  run('$("serviceStrategy").value="intermodal"; $("serviceStrategy").onchange();');
  assert.equal(run('$("detourRatio").disabled'),false);
  assert.equal(run('$("feederRatio").disabled'),false);
  run('state.deployment_started=true; renderControls();');
  for(const id of ["serviceStrategy","feederFleetPolicy","feederReuseRadius","feederRatio","detourRatio","transferBuffer","applyServiceStrategy"])
    assert.equal(run(`$("${id}").disabled`),true);
  await run('$("applyServiceStrategy").onclick()');
  assert.equal(run('strategyCalls.length'),0);
  assert.match(run('$("notice").textContent'),/undeployed scenario/);
});

test("service settings validate before transport and preserve the access-speed model", async () => {
  const run=dashboard(roads);
  intermodalStudy(run);
  for(const [id,value] of [["detourRatio",""],["detourRatio","0.99"],["detourRatio","10.1"],
    ["feederRatio",""],["feederRatio","-0.01"],["feederRatio","1.01"],["feederRatio","Infinity"],
    ["transferBuffer","-1"],["transferBuffer","601"]]) {
    run(`fillServiceStrategy(); $("${id}").value=${JSON.stringify(value)};`);
    await assert.rejects(run('applyServiceStrategy()'),/distance ratio from 1 to 10/);
  }
  assert.equal(run('strategyCalls.length'),0);
  run('fillServiceStrategy(); $("detourRatio").value="1.8";');
  await run('$("applyServiceStrategy").onclick()');
  assert.deepEqual(JSON.parse(run('JSON.stringify(strategyCalls[0])')),
    {path:"/api/service_strategy",body:{mode:"intermodal",detour_ratio_limit:1.8,
      feeder_fleet_policy:"shared",feeder_reuse_radius_miles:5,
      feeder_distance_ratio_limit:0.5,transfer_buffer_seconds:60,max_bus_wait_seconds:null,
      connection_selection:"distance_only",access_speed_mps:8.33}});
  assert.equal(run('state.service_strategy.detour_ratio_limit'),1.8);
});

test("new service controls explain distance-only matching and waiting without a bus timeout", () => {
  const run=dashboard(roads);
  intermodalStudy(run);
  const html=fs.readFileSync("demo/transit_dashboard/web/index.html","utf8");
  assert.doesNotMatch(html,/id="maxBusWait"/);
  assert.match(run('$("serviceStrategyNote").textContent'),/shortest first-mile plus last-mile road distance/);
  assert.match(run('$("serviceStrategyNote").textContent'),/does not screen departure times or use earlier departures to break ties/);
  assert.match(run('$("serviceStrategyNote").textContent'),/next bus.*must also meet the distance budget/);
  assert.match(run('$("serviceStrategyNote").textContent'),/no qualifying bus remains before the horizon.*recovery taxi/);
  assert.match(run('$("serviceWaitPolicy").textContent'),/next qualifying bus.*selected line and ordered stop pair, without a bus-wait timeout/);
  assert.match(run('$("serviceWaitPolicy").textContent'),/study horizon and available service still apply/);
  assert.equal(run('serviceStrategyFromFields().max_bus_wait_seconds'),null);
  assert.equal(run('serviceStrategyFromFields().connection_selection'),"distance_only");
  run('$("serviceStrategy").value="door_to_door"; renderServiceStrategyControls();');
  assert.equal(run('$("serviceWaitPolicy").hidden'),true);
});

test("explicit legacy launcher settings remain visible and survive unrelated UI edits", async () => {
  const run=dashboard(roads);
  intermodalStudy(run);
  run('state.service_strategy.connection_selection="timetable_feasible"; state.service_strategy.max_bus_wait_seconds=1800; fillServiceStrategy();');
  assert.match(run('$("serviceStrategyNote").textContent'),/legacy timetable-feasible selection policy/);
  assert.match(run('$("serviceWaitPolicy").textContent'),/bus-wait limit of 1,800 seconds/);
  await run('applyServiceStrategy()');
  assert.equal(run('strategyCalls.length'),0);
  run('$("feederRatio").value="0.25";');
  await run('applyServiceStrategy()');
  assert.equal(run('strategyCalls[0].body.connection_selection'),"timetable_feasible");
  assert.equal(run('strategyCalls[0].body.max_bus_wait_seconds'),1800);
  run('state.service_strategy.max_bus_wait_seconds=0;');
  await assert.rejects(run('applyServiceStrategy()'),/legacy bus-wait limit/);
});

test("feeder alpha preserves draft values and accepts the zero and one boundary rules", async () => {
  const run=dashboard(roads);
  intermodalStudy(run);
  const html=fs.readFileSync("demo/transit_dashboard/web/index.html","utf8");
  const slider=html.match(/<input[^>]*id="feederRatio"[^>]*>/)[0];
  assert.match(slider,/type="range".*min="0".*max="1".*step="0.05".*value="0.5"/);
  await run('applyServiceStrategy()');
  assert.equal(run('strategyCalls.length'),0);
  run('$("feederRatio").value="0.35"; $("feederRatio").oninput(); renderState();');
  assert.equal(run('$("feederRatio").value'),"0.35");
  assert.equal(run('$("feederRatioValue").textContent'),"0.35");
  assert.match(run('$("feederRatioRule").textContent'),/< 0.35 × direct microtransit/);
  assert.equal(run('state.service_strategy.feeder_distance_ratio_limit'),0.5);
  await run('applyServiceStrategy()');
  assert.equal(run('strategyCalls[0].body.feeder_distance_ratio_limit'),0.35);
  run('$("feederRatio").value="0"; $("feederRatio").oninput();');
  assert.match(run('$("feederRatioRule").textContent'),/α = 0 disables bus connections/);
  await run('applyServiceStrategy()');
  assert.equal(run('state.service_strategy.feeder_distance_ratio_limit'),0);
  run('fillServiceStrategy();');
  assert.equal(Number(run('$("feederRatio").value')),0);
  run('$("feederRatio").value="1"; $("feederRatio").oninput();');
  assert.equal(run('$("feederRatioValue").textContent'),"1.0");
  assert.match(run('$("feederRatioRule").textContent'),/previous strict saving rule/);
  await run('applyServiceStrategy()');
  assert.equal(run('state.service_strategy.feeder_distance_ratio_limit'),1);
});

test("deploy applies edited service settings before native service creation", async () => {
  const run=dashboard(roads);
  intermodalStudy(run);
  run('$("detourRatio").value="2"; $("feederRatio").value="0.25"; $("taxiCount").value="12";');
  await run('$("deploy").onclick()');
  assert.deepEqual(JSON.parse(run('JSON.stringify(strategyCalls.map(call=>call.path))')),
    ["/api/scenario","/api/service_strategy","/api/deploy"]);
  assert.equal(run('strategyCalls[1].body.detour_ratio_limit'),2);
  assert.equal(run('strategyCalls[1].body.feeder_distance_ratio_limit'),0.25);
  assert.equal(run('strategyCalls[2].body.taxi_count'),12);
  assert.equal(run('$("serviceStrategy").disabled'),true);
});

test("untouched launcher alpha keeps its exact precision even when the range thumb rounds", async () => {
  const run=dashboard(roads);
  intermodalStudy(run);
  run(`let roundedThumb="0.5";
    Object.defineProperty($("feederRatio"),"value",{configurable:true,get:()=>roundedThumb,
      set:value=>{roundedThumb=String(Math.round(Number(value)*20)/20);}});
    state.service_strategy.feeder_distance_ratio_limit=0.333; fillServiceStrategy();`);
  assert.equal(run('$("feederRatio").value'),"0.35");
  assert.equal(run('$("feederRatioValue").textContent'),"0.333");
  assert.equal(run('serviceStrategyFromFields().feeder_distance_ratio_limit'),0.333);
  await run('applyServiceStrategy()');
  assert.equal(run('strategyCalls.length'),0);
  run('$("feederRatio").oninput();');
  await run('applyServiceStrategy()');
  assert.equal(run('strategyCalls[0].body.feeder_distance_ratio_limit'),0.35);
});

test("uniform and mixed demand hide incompatible strategy controls and retain normal deployment", async () => {
  for(const demand of [
    {mode:"uniform",interval_seconds:60,bus_passengers_per_od:1,taxi_passengers_per_od:1,seed:42},
    {mode:"events",events:[{mode:"taxi",time_seconds:10,passengers:1},{mode:"bus",time_seconds:20,passengers:1}]},
  ]) {
    const run=dashboard(roads);
    intermodalStudy(run);
    run(`state.city="Town12"; state.service_strategy.mode="door_to_door";
      state.demand=${JSON.stringify(demand)}; fillServiceStrategy(); renderState();`);
    assert.equal(run('$("serviceStrategyPanel").hidden'),true);
    assert.equal(run('$("serviceStrategyUnavailable").hidden'),false);
    assert.equal(run('$("serviceStrategy").disabled'),true);
    assert.match(run('$("serviceStrategyUnavailable").textContent'),/require individual door-to-door microtransit requests/);
    await assert.rejects(run('applyServiceStrategy()'),/individual door-to-door microtransit requests/);
    run('$("taxiCount").value="3";');
    await run('$("deploy").onclick()');
    assert.deepEqual(JSON.parse(run('JSON.stringify(strategyCalls.map(call=>call.path))')),
      ["/api/scenario","/api/deploy"]);
    assert.equal(run('state.deployed'),true);
  }
});

test("taxi event strategies work in any city and explain missing timetables", () => {
  const run=dashboard(roads);
  intermodalStudy(run);
  run('state.city="Town12"; state.demand.events=[{mode:"taxi",time_seconds:10,passengers:1}]; renderState();');
  assert.equal(run('$("serviceStrategyPanel").hidden'),false);
  assert.equal(run('$("serviceStrategyUnavailable").hidden'),true);
  assert.equal(run('$("serviceStrategy").disabled'),false);
  assert.match(run('$("serviceStrategyNote").textContent'),/No fixed-route timetable.*every request will use direct microtransit fallback/);
  run('plan.lines[0].schedule=[{departure_seconds:[0,60]}]; renderServiceStrategyControls();');
  assert.doesNotMatch(run('$("serviceStrategyNote").textContent'),/No fixed-route timetable/);
});

test("journey outcomes count original completed passengers while vehicle costs remain microtransit-only", () => {
  const run=dashboard(roads);
  intermodalStudy(run);
  run(`state.mode="live"; state.metrics={served_passengers:12,service_rate_percent:120,
    average_waiting_time_seconds:50,total_vehicle_mileage_miles:30,total_deadhead_mileage_miles:12,
    total_vacant_time_seconds:7200,total_energy_kwh:18};
    state.journeys={available:true,served_passengers:4,service_rate_percent:40,
      average_waiting_time_seconds:600,average_journey_time_seconds:2100,
      planned_intermodal_requests:5,completed_intermodal_requests:2,direct_fallback_requests:3,
      recovery_requests:1,incomplete_requests:6};
    state.performance={snapshot:{simulated_seconds:300,advance_wall_seconds:5,
      simulation_seconds_per_wall_second:60}}; renderState();`);
  assert.equal(run('$("completed").textContent'),"4");
  assert.equal(run('$("score").textContent'),"40%");
  assert.equal(run('$("wait").textContent'),"10");
  assert.equal(run('$("vehicleMileage").textContent'),"30");
  assert.equal(run('$("deadheadMileage").textContent'),"12");
  assert.equal(run('$("vacantTime").textContent'),"2");
  assert.equal(run('$("totalEnergy").textContent'),"18");
  assert.match(run('$("metricNote").textContent'),/transfer buffers and controller delay/);
  assert.equal(run('$("journeyFacts").children[5].children[1].textContent'),"35 min");
  assert.match(run('$("simulationSpeed").textContent'),/300 simulation seconds in 5 wall seconds.*60/);
  run('state.journeys.available=false; state.mode="preview"; renderState();');
  assert.equal(run('$("completed").textContent'),"\u2014");
  assert.equal(run('$("journeyFacts").children[1].children[1].textContent'),"\u2014");
  assert.equal(run('$("journeyFacts").children[5].children[1].textContent'),"\u2014");
  assert.match(run('$("journeyNote").textContent'),/planned passenger journeys only/);
});

test("recent journey selection highlights only its bus line without changing the plan", () => {
  const run=dashboard(roads);
  intermodalStudy(run);
  run(`plan.lines.push({...plan.lines[0],id:"connecting-line",name:"Connecting line"});
    originalPlan=JSON.stringify(plan);
    renderJourneys({available:true,recent_journeys:Array.from({length:6},(_,i)=>({
      journey_id:i+1,stage:"on_bus",passengers:2,line_id:"connecting-line",
      line_name:"Connecting line",detour_ratio:1.2}))});`);
  assert.equal(run('$("recentJourneys").children.length'),5);
  assert.match(run('$("recentJourneys").children[0].children[0].textContent'),/Journey 6.*on bus/);
  run('$("recentJourneys").children[0].children[1].onclick();');
  assert.equal(run('selectedLine'),"connecting-line");
  assert.equal(run('$("lineSelect").value'),"connecting-line");
  assert.equal(run('workspaceTab'),"network");
  assert.equal(run('JSON.stringify(plan)===originalPlan'),true);
});

function pairedFixture() {
  return {schema_version:1,kind:"transit_paired_comparison",status:"completed_native_comparison",
    common_settings:{service_date:"2023-06-05",start_time:"07:00:00",duration_seconds:7200,
      taxi_count:12,microtransit_capacity:6,simulation_seed:42,demand_seed:7,demand_multiplier:1},
    strategies:{baseline:{mode:"door_to_door"},intermodal:{mode:"intermodal",detour_ratio_limit:1.5,
      transfer_buffer_seconds:60,max_bus_wait_seconds:1800}},
    metrics:[{metric:"average_waiting_time_seconds",label:"Average passenger wait",unit:"min",
      baseline:10,intermodal:12,difference:2,percent_change:20},
      {metric:"served_passengers",label:"Served passengers",unit:"passengers",
        baseline:0,intermodal:2,difference:2,percent_change:null}],
    outcomes:{baseline:{generated_requests:10,completed_requests:0,incomplete_requests:10},
      intermodal:{generated_requests:10,completed_requests:2,incomplete_requests:8}},
    definitions:{waiting:"All waits for completed journeys",vehicle_scope:"Microtransit vehicles only"},
    limitations:["This is one paired seed, not an estimated treatment effect."]};
}

test("historical comparisons remain shared and warn when the current feeder supply policy changed", () => {
  const run=dashboard(roads), fixture=pairedFixture();
  fixture.strategies.intermodal.connection_selection="distance_only";
  fixture.strategies.intermodal.max_bus_wait_seconds=null;
  intermodalStudy(run);
  run(`state.service_strategy.feeder_fleet_policy="reactive_bus_stop"; fillServiceStrategy();
    feederComparison=${JSON.stringify(fixture)}; originalFeederComparison=JSON.stringify(feederComparison);
    renderComparison(feederComparison);`);
  assert.match(run('$("comparisonSettings").textContent'),/Recorded connecting feeder fleet: shared initial fleet, with no per-leg taxi creation/);
  assert.match(run('$("comparisonStatus").textContent'),/feeder-fleet policy differs.*saved results do not evaluate the current policy/);
  assert.equal(run('JSON.stringify(feederComparison)===originalFeederComparison'),true);
  run('feederComparison.strategies.intermodal.feeder_fleet_policy="reactive_bus_stop"; feederComparison.strategies.intermodal.feeder_reuse_radius_miles=5; renderComparison(feederComparison);');
  assert.match(run('$("comparisonSettings").textContent'),/Initial direct\/fallback fleet: 12/);
  assert.match(run('$("comparisonSettings").textContent'),/reuse a separate six-seat feeder pool.*only when no available feeder meets the recorded reuse rule.*park it after dropoff/);
  assert.doesNotMatch(run('$("comparisonStatus").textContent'),/saved results do not evaluate the current policy/);
  assert.throws(()=>run('renderComparison({...feederComparison,strategies:{...feederComparison.strategies,intermodal:{...feederComparison.strategies.intermodal,feeder_fleet_policy:"invalid"}}})'),/feeder fleet policy is unsupported/);
  assert.equal(run('comparisonData===feederComparison'),true);
});

test("saved reactive reuse missing a radius stays unlimited and warns against the current five-mile policy", () => {
  const run=dashboard(roads), fixture=pairedFixture();
  Object.assign(fixture.strategies.intermodal,{connection_selection:"distance_only",max_bus_wait_seconds:null,
    feeder_fleet_policy:"reactive_bus_stop"});
  intermodalStudy(run);
  run(`state.service_strategy.feeder_fleet_policy="reactive_bus_stop"; fillServiceStrategy();
    reuseFixture=${JSON.stringify(fixture)}; reuseBefore=JSON.stringify(reuseFixture); renderComparison(reuseFixture);`);
  assert.match(run('$("comparisonSettings").textContent'),/Recorded feeder reuse radius: unlimited \(legacy policy\)/);
  assert.doesNotMatch(run('$("comparisonSettings").textContent'),/Recorded feeder reuse radius: 5 miles/);
  assert.match(run('$("comparisonStatus").textContent'),/recorded feeder reuse radius differs.*do not evaluate the current reuse limit/);
  assert.equal(run('JSON.stringify(reuseFixture)===reuseBefore'),true);
  run('reuseFixture.strategies.intermodal.feeder_reuse_radius_miles=5; renderComparison(reuseFixture);');
  assert.match(run('$("comparisonSettings").textContent'),/Recorded feeder reuse radius: 5 miles from pickup, measured in projected map distance/);
  assert.doesNotMatch(run('$("comparisonStatus").textContent'),/current reuse limit/);
  run('reuseFixture.strategies.intermodal.feeder_reuse_radius_miles=null; renderComparison(reuseFixture);');
  assert.match(run('$("comparisonSettings").textContent'),/Recorded feeder reuse radius: unlimited/);
  for(const value of [-1,101,"5",true])
    assert.throws(()=>run(`renderComparison({...reuseFixture,strategies:{...reuseFixture.strategies,intermodal:{...reuseFixture.strategies.intermodal,feeder_reuse_radius_miles:${JSON.stringify(value)}}}})`),/Recorded feeder reuse radius/);
  assert.equal(run('comparisonData===reuseFixture'),true);
});

test("saved alpha-0.5 results retain legacy timetable selection and their recorded wait cap", () => {
  const run=dashboard(roads), fixture=pairedFixture();
  fixture.strategies.intermodal.feeder_distance_ratio_limit=0.5;
  intermodalStudy(run);
  run(`legacyPolicyFixture=${JSON.stringify(fixture)}; legacyPolicyBefore=JSON.stringify(legacyPolicyFixture); renderComparison(legacyPolicyFixture);`);
  assert.match(run('$("comparisonSettings").textContent'),/Recorded selection: timetable-feasible \(legacy policy, with departure-time screening\)/);
  assert.match(run('$("comparisonSettings").textContent'),/Recorded maximum bus wait: 1,800 s/);
  assert.doesNotMatch(run('$("comparisonSettings").textContent'),/Recorded selection: distance only|Recorded bus wait: no timeout/);
  assert.match(run('$("comparisonStatus").textContent'),/saved results do not evaluate the current policy/);
  assert.equal(run('JSON.stringify(legacyPolicyFixture)===legacyPolicyBefore'),true);
});

test("new recorded selection and null wait are distinct from missing historical wait metadata", () => {
  const run=dashboard(roads), fixture=pairedFixture();
  fixture.strategies.intermodal.connection_selection="distance_only";
  fixture.strategies.intermodal.max_bus_wait_seconds=null;
  intermodalStudy(run);
  run(`currentPolicyFixture=${JSON.stringify(fixture)}; renderComparison(currentPolicyFixture);`);
  assert.match(run('$("comparisonSettings").textContent'),/Recorded selection: distance only, without initial departure-time screening or an earlier-departure tie-break/);
  assert.match(run('$("comparisonSettings").textContent'),/Recorded bus wait: no timeout; next qualifying same-line\/stop-pair bus/);
  run('currentPolicyFixture.common_settings.patience_policy={family:"lognormal",median_seconds:1200,sigma:3}; renderComparison(currentPolicyFixture);');
  assert.match(run('$("comparisonSettings").textContent'),/no separate bus-stage timeout; shared original-journey patience still applies/);
  assert.doesNotMatch(run('$("comparisonSettings").textContent'),/Recorded bus wait: no timeout/);
  assert.doesNotMatch(run('$("comparisonStatus").textContent'),/saved results do not evaluate the current policy/);
  run('delete currentPolicyFixture.strategies.intermodal.max_bus_wait_seconds; renderComparison(currentPolicyFixture);');
  assert.match(run('$("comparisonSettings").textContent'),/Recorded bus-wait limit: unavailable/);
  assert.doesNotMatch(run('$("comparisonSettings").textContent'),/Recorded bus wait: no timeout/);
});

test("recorded connection metadata supports policy fields and rejects invalid values without replacing evidence", () => {
  const run=dashboard(roads), fixture=pairedFixture();
  delete fixture.strategies.intermodal.max_bus_wait_seconds;
  fixture.connection_policy={connection_selection:"distance_only",max_bus_wait_seconds:null};
  run(`policyFixture=${JSON.stringify(fixture)}; renderComparison(policyFixture);`);
  assert.match(run('$("comparisonSettings").textContent'),/Recorded selection: distance only/);
  assert.match(run('$("comparisonSettings").textContent'),/Recorded bus wait: no timeout/);
  assert.throws(()=>run('renderComparison({...policyFixture,connection_policy:{connection_selection:"unknown",max_bus_wait_seconds:null}})'),/selection policy is unsupported/);
  assert.throws(()=>run('renderComparison({...policyFixture,connection_policy:{connection_selection:"distance_only",max_bus_wait_seconds:0}})'),/Recorded bus-wait limit/);
  assert.equal(run('comparisonData===policyFixture'),true);
});

test("saved comparison alpha uses explicit values or the recorded legacy rule, never the live default", () => {
  const run=dashboard(roads), original=pairedFixture();
  run(`savedAlphaFixture=${JSON.stringify(original)};`);
  run('renderComparison(savedAlphaFixture);');
  assert.match(run('$("comparisonSettings").textContent'),/α was not recorded/);
  run('savedAlphaFixture.connection_policy={requires_microtransit_mileage_reduction:true}; savedBefore=JSON.stringify(savedAlphaFixture); renderComparison(savedAlphaFixture);');
  assert.match(run('$("comparisonSettings").textContent'),/α = 1.0.*< 1.0 × direct/);
  assert.doesNotMatch(run('$("comparisonSettings").textContent'),/α = 0.5/);
  assert.equal(run('JSON.stringify(savedAlphaFixture)===savedBefore'),true);
  run('savedAlphaFixture.connection_policy.feeder_distance_ratio_limit=0.3; renderComparison(savedAlphaFixture);');
  assert.match(run('$("comparisonSettings").textContent'),/α = 0.3.*< 0.3 × direct/);
  run('savedAlphaFixture.connection_policy.feeder_distance_ratio_limit=0.333; renderComparison(savedAlphaFixture);');
  assert.match(run('$("comparisonSettings").textContent'),/α = 0.333.*< 0.333 × direct/);
  run('savedAlphaFixture.strategies.intermodal.feeder_distance_ratio_limit=0.75; renderComparison(savedAlphaFixture);');
  assert.match(run('$("comparisonSettings").textContent'),/α = 0.75.*< 0.75 × direct/);
  run('savedAlphaFixture.strategies.intermodal.feeder_distance_ratio_limit=0; renderComparison(savedAlphaFixture);');
  assert.match(run('$("comparisonSettings").textContent'),/α = 0.0.*α = 0 permits no bus connections/);
  assert.throws(()=>run('renderComparison({...savedAlphaFixture,strategies:{...savedAlphaFixture.strategies,intermodal:{...savedAlphaFixture.strategies.intermodal,feeder_distance_ratio_limit:1.1}}})'),/Recorded feeder distance ratio/);
});

test("paired comparison keeps published units, zero and missing values, and identifies the actual study horizon", () => {
  const run=dashboard(roads);
  run(`renderComparison(${JSON.stringify(pairedFixture())});
    comparisonRows=$("comparisonMetrics").children[0].children[1].children;`);
  assert.match(run('$("comparisonStatus").textContent'),/short study window/);
  assert.match(run('$("comparisonSettings").textContent'),/2023-06-05 07:00:00; 2 hours/);
  assert.match(run('$("comparisonSettings").textContent'),/12.*6 seats.*Simulation seed 42; demand seed 7.*ratio 1.5/);
  assert.equal(run('comparisonRows[0].children[1].textContent'),"10 min");
  assert.equal(run('comparisonRows[0].children[2].textContent'),"12 min");
  assert.equal(run('comparisonRows[0].children[3].textContent'),"2 min");
  assert.equal(run('comparisonRows[1].children[1].textContent'),"0 passengers");
  assert.equal(run('comparisonRows[1].children[4].textContent'),"\u2014");
  assert.equal(run('$("comparisonLimits").children.length'),3);
  assert.throws(()=>run('renderComparison({...comparisonData,status:"preview"})'),/completed native/);
  assert.throws(()=>run('renderComparison({...comparisonData,metrics:[{label:"Invalid",unit:"min",baseline:NaN}]})'),/completed native/);
  assert.equal(run('comparisonData.metrics[0].baseline'),10); // A rejected file does not replace valid evidence.
  run('renderComparison({...comparisonData,interpretation:"Diagnostic only: bus charging disrupted the timetable.",findings:["No compatible bus arrived during failed transfer waits."]});');
  assert.match(run('$("comparisonStatus").textContent'),/Diagnostic only: bus charging/);
  assert.equal(run('$("comparisonLimits").children[0].textContent'),"No compatible bus arrived during failed transfer waits.");
});

test("saved comparison refreshes its mileage audit while local JSON remains loadable", async () => {
  const run=dashboard(roads);
  annualStudy(run);
  run(`comparisonFixture=${JSON.stringify(pairedFixture())}; comparisonCalls=[];
    mileageFixture={status:"verified_with_unclassified",scenarios:{
      baseline:{categories:[{key:"unclassified",label:"Unclassified",distance_miles:12}],reconciliation:{complete:false}},
      intermodal:{categories:[{key:"unclassified",label:"Unclassified",distance_miles:13}],reconciliation:{complete:false}}},
      limitations:["Freshly loaded mileage evidence"]};
    mileageAuditData={status:"unavailable"};
    api=async(path)=>{comparisonCalls.push(path);return path==="/api/mileage_audit"?mileageFixture:comparisonFixture;};`);
  await run('$("loadComparison").onclick()');
  assert.deepEqual(JSON.parse(run('JSON.stringify(comparisonCalls)')),["/api/comparison","/api/mileage_audit"]);
  assert.equal(run('mileageAuditData===mileageFixture'),true);
  assert.equal(run('$("mileageAuditPanel").hidden'),false);
  assert.match(run('$("mileageAuditNote").textContent'),/Freshly loaded mileage evidence/);
  run('comparisonFixture.common_settings.duration_seconds=604800; comparisonInput={value:"comparison.json",files:[{text:async()=>JSON.stringify(comparisonFixture)}]};');
  await run('$("comparisonFile").onchange({target:comparisonInput})');
  assert.match(run('$("comparisonStatus").textContent'),/week-length or longer/);
  assert.match(run('$("comparisonSettings").textContent'),/168 hours/);
  assert.equal(run('comparisonInput.value'),"");
  run('renderComparison({status:"unavailable"});');
  assert.match(run('$("comparisonStatus").textContent'),/Showing the previously loaded comparison/);
  assert.match(run('$("comparisonSettings").textContent'),/168 hours/);
});

test("continuous runs yield to the UI without inserting a quarter-second delay", async () => {
  const run=dashboard(roads);
  weeklyStudy(run);
  run(`$("stepSeconds").value=300; runDelays=[]; completedSteps=0;
    setTimeout=(callback,delay)=>{runDelays.push(delay);callback();return 1;};
    api=async()=>{completedSteps++;return {partial_state:true,seconds:300*completedSteps,
      at_horizon:completedSteps===2};};`);
  await run('$("run").onclick()');
  assert.equal(run('completedSteps'),2);
  assert.deepEqual(JSON.parse(run('JSON.stringify(runDelays)')),[0]);
});

test("forecast benchmarks retain every method and disclose losing windows", () => {
  const run = dashboard(roads);
  const data = JSON.parse(fs.readFileSync("demo/transit_dashboard/baseline_data/weekday/demand_forecast.json", "utf8"));
  run(`renderDemandForecast(${JSON.stringify(data)});`);
  assert.equal(run('$("demandForecastMetrics").children[0].children[1].children.length'), 5);
  assert.equal(run('$("demandForecastBacktest").children[0].children[1].children.length'), 5);
  assert.equal(run('$("demandForecastFolds").children[0].children[1].children.length'), 6);
  assert.match(run('$("demandForecastBacktestNote").textContent'), /wins 4\/6 windows and loses 2/);
});

test("published OD validation remains labeled as a fixed historical request population", () => {
  const run = dashboard(roads);
  run(`renderForecastOd({kind:"forecast_od_holdout",holdout_start:"2023-06-03",holdout_end:"2023-06-30",
    holdout_observed_days:20,training_end:"2023-06-02",grid:{cell_size_m:2750}});`);
  assert.equal(run('$("forecastOdPanel").hidden'), false);
  assert.match(run('$("forecastOdNote").textContent'), /2023-06-03.*20 observed weekdays.*through 2023-06-02.*2.75 km.*recorded requests/);
  assert.equal(run('$("forecastOdImage").src'), "/api/demand_forecast/od.png");
  run('renderForecastOd({status:"unavailable"});');
  assert.equal(run('$("forecastOdPanel").hidden'), true);
});

test("recovered schedules lock source topology while preserving demand and fleet controls", () => {
  const run = dashboard(roads);
  annualStudy(run);
  run(`state.bus_supply_mode="recovered_schedule"; state.deployment_started=false;
    state.baseline={bus_supply:{mode:"recovered_schedule",timezone:"America/Chicago",recovery:{source_runs:12,recovered_runs:10,excluded_runs:2,modeled_bus_count:3}}};
    renderControls(); renderBusSupply();`);
  assert.equal(run('$("lineName").disabled'), true);
  assert.equal(run('$("taxiCount").disabled'), false);
  assert.equal(run('$("applyDemandModel").disabled'), false);
  assert.equal(run('$("savePlan").textContent'), "Export experiment");
  assert.match(run('$("busSupplyNote").textContent'), /Native buses drive the roads.*unvalidated/);
});
