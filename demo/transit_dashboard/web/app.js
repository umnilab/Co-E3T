"use strict";

/*
 * Transit dashboard browser entry point.
 *
 * This file owns plan editing, controls, and the two Canvas visualizations.
 * Requests go through server.py to utils.transit.TransitService, which calls
 * METS-R's control/query APIs in live mode. The browser draws returned snapshots;
 * the simulator owns vehicle movement and passenger service.
 */

// Shared UI state ------------------------------------------------------------
// state: latest server reply; plan: stops and lines used by the local editor.
// roads: network geometry loaded at startup; view: map center and pixels/meter.
// busy guards action() calls; running determines whether to request another step.
const $ = (id) => document.getElementById(id);
const selectedRouteColor = "#d62828";
let state,
  plan,
  roads = [],
  roadIndex = new Map(),
  view = { x: 0, y: 0, scale: 1 },
  busy = false,
  running = false;
let advanceProgress = null;
let observedData = null;
let demandForecastData = null, demandForecastPending = false, demandForecastSource = null;
let comparisonData = null;
let mileageAuditData = null;
let initialFeederRatio = null;
let serviceZoneData = null, serviceZoneKey = null, serviceZonePending = null,
  serviceZoneErrorKey = null, serviceZoneRequest = 0;
// draftOrder is committed by Update line; dirty marks plan edits to send later.
let selectedStop = "",
  selectedLine = "",
  draftOrder = [],
  dirty = false,
  orderButtons = [];
const canvas = $("map"),
  ctx = canvas.getContext("2d");

// HTTP requests and shared UI helpers ----------------------------------------
// Report operation results in the page's accessible status banner.
function notice(message, error = false) {
  $("notice").textContent = message;
  $("notice").className = error ? "error" : "";
}

// Use GET without a body, or POST JSON to the dashboard's Python server.
async function api(path, body) {
  const response = await fetch(
    path,
    body === undefined
      ? {}
      : {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(body),
        },
  );
  const result = await response.json();
  if (!response.ok) {
    // A failed deployment may have changed SIM; show its returned state first.
    if (result.state) {
      state = result.state;
      renderState();
    }
    throw Error(result.error || response.statusText);
  }
  return result;
}

// Guard operations against overlapping clicks and restore controls on failure.
async function action(callback) {
  if (busy) return;
  busy = true;
  renderControls();
  try {
    await callback();
  } catch (error) {
    running = false;
    notice(error.message, true);
  } finally {
    busy = false;
    renderControls();
  }
}

// Build option labels as text so user-entered names are never interpreted as HTML.
function option(value, label) {
  const node = document.createElement("option");
  node.value = value;
  node.textContent = label;
  return node;
}

// Save a browser-side JSON file; experiment/score exports use server endpoints.
function download(value, filename) {
  const a = document.createElement("a");
  a.href = URL.createObjectURL(
    new Blob([JSON.stringify(value, null, 2)], { type: "application/json" }),
  );
  a.download = filename;
  a.click();
  setTimeout(() => URL.revokeObjectURL(a.href), 1000);
}

// Plan editor ----------------------------------------------------------------
// Edits update the displayed plan; savePlan() sends it to the backend before use.
function setEditorTab(tab, focus = false) {
  for (const name of ["routes", "stops"]) {
    const active = name === tab;
    $(`${name}Tab`).setAttribute("aria-selected", String(active));
    $(`${name}Tab`).tabIndex = active ? 0 : -1;
    $(`${name}Panel`).hidden = !active;
  }
  if (focus) $(`${tab}Tab`).focus();
}

for (const name of ["routes", "stops"]) {
  $(`${name}Tab`).onclick = () => setEditorTab(name);
  $(`${name}Tab`).onkeydown = (event) => {
    if (!["ArrowLeft", "ArrowRight", "Home", "End"].includes(event.key)) return;
    event.preventDefault();
    const next =
      event.key === "Home"
        ? "routes"
        : event.key === "End"
          ? "stops"
          : name === "routes"
            ? "stops"
            : "routes";
    setEditorTab(next, true);
  };
}

function markDirty() {
  dirty = true;
  renderDemandEstimate();
  draw();
  notice("Plan changed. Apply the plan when your stops and lines are ready.");
}

// Rebuild selectors after edits, retaining selections when their IDs still exist.
function refreshEditors() {
  $("stopCount").textContent = plan.stops.length;
  $("lineCount").textContent = plan.lines.filter((line) => line.display_representative !== false).length;
  $("lineCount").title = `${plan.lines.length} service patterns retained`;
  $("stopSelect").replaceChildren(
    ...plan.stops.map((s) => option(s.id, `${s.name} \u00b7 ${s.id}`)),
  );
  selectedStop = plan.stops.some((s) => s.id === selectedStop)
    ? selectedStop
    : plan.stops[0]?.id;
  $("stopSelect").value = selectedStop || "";
  fillStop();
  $("lineSelect").replaceChildren(
    ...plan.lines.filter((l) => l.display_representative !== false || l.id === selectedLine).map((l) => option(l.id, l.name)),
  );
  selectedLine = plan.lines.some((l) => l.id === selectedLine)
    ? selectedLine
    : plan.lines.find((line) => line.display_representative !== false)?.id;
  $("lineSelect").value = selectedLine || "";
  fillLine();
  renderDemandEstimate();
  draw();
}

// Populate the stop form from the selected stop and highlight it on the map.
function fillStop() {
  const s = plan.stops.find((s) => s.id === selectedStop);
  if (!s) return;
  $("stopName").value = s.name;
  $("stopRoad").value = s.road_id;
  $("stopX").value = s.x;
  $("stopY").value = s.y;
  draw();
}

// Populate the line form and start a separate draft of its ordered stop IDs.
function fillLine() {
  const line = plan.lines.find((l) => l.id === selectedLine);
  $("lineName").value = line?.name || "";
  draftOrder = [...(line?.stops || [])];
  $("selectedRouteLabel").textContent = line ? `Selected: ${line.name}` : "Select a route";
  $("routeServiceNote").textContent = line?.supply_mode === "observed_replay"
    ? "GPS-supported stops follow observed arrival and departure times. Missing collection periods use the labeled fallback policy. The selected route is highlighted in red."
    : line?.supply_mode === "recovered_schedule"
    ? "Stop schedules are recovered from GPS observations. Simulated buses follow roads and timetable targets; they may run late."
    : line?.schedule
    ? "Fixed service follows the imported timetable. The selected route is highlighted in red."
    : "The selected route is highlighted in red. Service settings are retained with the plan.";
  renderOrder();
  renderControls();
  draw();
}

// Render the draft stop order and offer only stops that are not already in it.
function renderOrder() {
  const scroll = $("lineStops").scrollTop;
  orderButtons = [];
  const stopName = (id) =>
    plan.stops.find((stop) => stop.id === id)?.name || id;
  $("lineOrderCount").textContent = `${draftOrder.length} stops`;
  $("lineEndpoints").textContent = draftOrder.length
    ? `${stopName(draftOrder[0])} \u2192 ${stopName(draftOrder[draftOrder.length - 1])}`
    : "Add stops in travel order";
  $("lineStopPicker").replaceChildren(
    option("", "Add a stop\u2026"),
    ...plan.stops
      .filter((s) => !draftOrder.includes(s.id))
      .map((s) => option(s.id, s.name)),
  );
  $("lineStops").replaceChildren(
    ...draftOrder.map((id, index) => {
      const li = document.createElement("li");
      const number = document.createElement("span");
      number.className = "order-number";
      number.textContent = index + 1;
      const name = document.createElement("button");
      name.id = `order-stop-${index}`;
      name.className = "order-stop-name";
      name.textContent = stopName(id);
      name.title = `View ${stopName(id)}`;
      name.onclick = () => {
        selectedStop = id;
        $("stopSelect").value = id;
        fillStop();
        setEditorTab("stops");
      };
      const actions = document.createElement("span");
      actions.className = "order-actions";
      for (const [symbol, label, delta] of [
        ["\u2191", "Move up", -1],
        ["\u2193", "Move down", 1],
        ["\u00d7", "Remove", 0],
      ]) {
        const button = document.createElement("button");
        button.textContent = symbol;
        button.title = `${label}: ${stopName(id)}`;
        button.setAttribute("aria-label", button.title);
        const boundary =
          delta !== 0 &&
          (index + delta < 0 || index + delta >= draftOrder.length);
        orderButtons.push({ button, boundary });
        button.onclick = () => {
          if (busy || state.deployment_started || boundary || plan.lines.find((line) => line.id === selectedLine)?.schedule) return;
          if (delta) {
            [draftOrder[index], draftOrder[index + delta]] = [
              draftOrder[index + delta],
              draftOrder[index],
            ];
          } else {
            draftOrder.splice(index, 1);
          }
          renderOrder();
          const next = Math.min(
            Math.max(0, index + delta),
            draftOrder.length - 1,
          );
          if (next >= 0) $(`order-stop-${next}`).focus({ preventScroll: true });
        };
        actions.append(button);
      }
      li.append(number, name, actions);
      return li;
    }),
  );
  if (!draftOrder.length) {
    const empty = document.createElement("li");
    empty.className = "order-empty";
    empty.textContent = "No stops yet. Choose a stop above to begin.";
    $("lineStops").append(empty);
  }
  $("lineStops").scrollTop = scroll;
  updateOrderControls();
}

function updateOrderControls() {
  const imported = Boolean(plan?.lines?.find((line) => line.id === selectedLine)?.schedule || fixedHistoricalBusSupply());
  for (const { button, boundary } of orderButtons) {
    button.disabled = busy || state.deployment_started || imported || boundary;
  }
}

// Selector changes choose what to edit; Update stop/line commits form changes.
$("stopSelect").onchange = () => {
  selectedStop = $("stopSelect").value;
  fillStop();
};
$("lineSelect").onchange = () => {
  selectedLine = $("lineSelect").value;
  fillLine();
};
$("lineStopPicker").onchange = () => {
  if (busy || state.deployment_started || plan.lines.find((line) => line.id === selectedLine)?.schedule) return;
  if ($("lineStopPicker").value) draftOrder.push($("lineStopPicker").value);
  renderOrder();
};

// Manual additions/edits use the same road eligibility rule as map snapping.
function stopFromFields(id) {
  const road = roads.find((r) => r.id === $("stopRoad").value.trim());
  if (!road)
    throw Error("Choose an existing road on the map or enter a valid road ID.");
  if (!road.stop_eligible)
    throw Error("Choose a road with both incoming and outgoing connections.");
  const x = Number($("stopX").value),
    y = Number($("stopY").value);
  if (!Number.isFinite(x) || !Number.isFinite(y))
    throw Error("Enter finite stop coordinates.");
  return { id, name: $("stopName").value.trim() || id, road_id: road.id, x, y };
}

// Generate planner IDs locally; simulator zone/vehicle IDs arrive from the server.
function nextId(prefix, rows) {
  let i = 1;
  while (rows.some((s) => s.id === `${prefix}-${i}`)) i++;
  return `${prefix}-${i}`;
}

// Stop and line buttons change the local plan and refresh dependent editor lists.
// A reference route belongs to its original stop locations/order. Geometry edits
// drop that overlay; renaming stops or changing the schedule keeps it intact.
function clearReferencePaths(stopId) {
  for (const line of plan.lines) {
    if (line.stops.includes(stopId)) delete line.route_links;
  }
}

$("updateStop").onclick = () =>
  action(async () => {
    const i = plan.stops.findIndex((s) => s.id === selectedStop);
    if (i < 0) throw Error("Select a stop first");
    const previous = plan.stops[i];
    const updated = stopFromFields(selectedStop);
    if (["road_id", "x", "y"].some((key) => previous[key] !== updated[key]))
      clearReferencePaths(selectedStop);
    plan.stops[i] = {...previous, ...updated};
    markDirty();
    refreshEditors();
  });
$("newStop").onclick = () =>
  action(async () => {
    selectedStop = nextId("stop", plan.stops);
    plan.stops.push(stopFromFields(selectedStop));
    markDirty();
    refreshEditors();
  });
$("removeStop").onclick = () => {
  if (state.deployment_started) return;
  clearReferencePaths(selectedStop);
  plan.stops = plan.stops.filter((s) => s.id !== selectedStop);
  plan.lines.forEach(
    (l) => (l.stops = l.stops.filter((id) => id !== selectedStop)),
  );
  markDirty();
  refreshEditors();
};
$("updateLine").onclick = () =>
  action(async () => {
    const line = plan.lines.find((l) => l.id === selectedLine);
    if (!line) throw Error("Create a line first");
    if (line.schedule && JSON.stringify(line.stops) !== JSON.stringify(draftOrder))
      throw Error("This route uses an imported timetable; keep its stop order when editing the route.");
    if (JSON.stringify(line.stops) !== JSON.stringify(draftOrder))
      delete line.route_links;
    Object.assign(line, {
      name: $("lineName").value || line.id,
      stops: [...draftOrder],
    });
    markDirty();
    refreshEditors();
  });
$("newLine").onclick = () => {
  selectedLine = nextId("line", plan.lines);
  plan.lines.push({
    id: selectedLine,
    name: "New line",
    stops: [],
    buses: 2,
    headway_seconds: 600,
    runs: 12,
  });
  markDirty();
  refreshEditors();
};
$("removeLine").onclick = () => {
  plan.lines = plan.lines.filter((l) => l.id !== selectedLine);
  markDirty();
  refreshEditors();
};

// Plan synchronization and JSON import/export --------------------------------
// /api/scenario validates the plan; /api/deploy creates its service in METS-R.
async function savePlan() {
  if (fixedHistoricalBusSupply()) return;
  if (dirty || !state.deployment_started) {
    state = await api("/api/scenario", plan);
    dirty = false;
  }
}

// Saving downloads the current plan; loading replaces it with validated content.
function fixedHistoricalBusSupply() {
  return ["observed_replay", "recovered_schedule"].includes(state?.bus_supply_mode);
}

$("savePlan").onclick = () => fixedHistoricalBusSupply()
  ? action(async () => download(await api("/api/export"), state.bus_supply_mode === "recovered_schedule" ? "recovered-transit-experiment.json" : "observed-transit-experiment.json"))
  : download(plan, "transit-plan.json");
$("planFile").onchange = (event) =>
  action(async () => {
    const file = event.target.files[0];
    if (!file) return;
    const value = JSON.parse(await file.text());
    state = await api("/api/scenario", value);
    plan = { stops: state.stops, lines: state.lines };
    dirty = false;
    refreshEditors();
    renderState();
    notice("Plan loaded. Review its stop positions before applying.");
    event.target.value = "";
  });

// Demand configuration -------------------------------------------------------
// The backend expands uniform OD demand or schedules uploaded passenger events.
// Count each forward bus OD only once, even when multiple lines serve it, just
// like TransitService._bus_pairs(). Fractional passenger counts are rounded
// stochastically by the backend using its private seeded generator. A positive
// sampled count creates one request, so sub-unit rates also reduce requests.
function uniformDemandTotals(demand, scenario) {
  const ids = new Set(scenario.stops.map((stop) => stop.id));
  const pairs = new Set();
  for (const line of scenario.lines) {
    const stops = line.stops.filter((id) => ids.has(id));
    stops.forEach((origin, index) => {
      for (const destination of stops.slice(index + 1)) {
        if (origin !== destination)
          pairs.add(JSON.stringify([origin, destination]));
      }
    });
  }
  const bus = Number(demand.bus_passengers_per_od);
  const taxi = Number(demand.taxi_passengers_per_od);
  const interval = Number(demand.interval_seconds);
  const seed = Number(demand.seed ?? 42);
  if (
    ![bus, taxi].every((n) => Number.isFinite(n) && n >= 0 && n <= 100) ||
    !Number.isFinite(interval) ||
    interval < (state?.step_size || 0.2) ||
    !Number.isInteger(seed) ||
    seed < 0 ||
    seed > 4294967295
  )
    return null;
  const taxiPairs = ids.size * (ids.size - 1);
  const busRequests = Math.min(bus, 1) * pairs.size;
  const taxiRequests = Math.min(taxi, 1) * taxiPairs;
  return {
    busPairs: pairs.size,
    taxiPairs,
    busRequests,
    taxiRequests,
    requests: busRequests + taxiRequests,
    passengers: pairs.size * bus + taxiPairs * taxi,
    interval,
    seed,
    sampled: !Number.isInteger(bus) || !Number.isInteger(taxi),
  };
}

// Keep small fractional rates visible without displaying floating-point noise.
const demandRate = (value) =>
  value.toLocaleString(undefined, { maximumSignificantDigits: 6 });

function demandModelFromFields() {
  const number = (id) => ($(id).value === "" ? NaN : Number($(id).value));
  return {base_mean_requests_per_day: number("meanDailyRequests"), multiplier: number("demandMultiplier"),
    daily_cv: number("dailyDemandCv"), seed: number("annualDemandSeed")};
}

// Load controls only on startup or explicit application. Ordinary refreshes
// preserve the user's unapplied demand experiment.
function fillDemandFields() {
  const model = state.demand_model;
  $("meanDailyRequests").value = model?.base_mean_requests_per_day ?? model?.mean_requests_per_day ?? "";
  $("demandMultiplier").value = model?.multiplier ?? 1;
  $("dailyDemandCv").value = model?.daily_cv ?? "";
  $("dailyDemandCv").max = model?.daily_cv_max ?? 3;
  $("annualDemandSeed").value = model?.seed ?? 42;
}

function validDemandModel(model) {
  return Number.isFinite(model.base_mean_requests_per_day) && model.base_mean_requests_per_day >= 0 && model.base_mean_requests_per_day <= 5000
    && Number.isFinite(model.multiplier) && model.multiplier >= 0 && model.multiplier <= 3
    && model.base_mean_requests_per_day * model.multiplier <= 5000
    && Number.isFinite(model.daily_cv) && model.daily_cv >= 0 && model.daily_cv <= (state?.demand_model?.daily_cv_max ?? 3)
    && Number.isInteger(model.seed) && model.seed >= 0 && model.seed <= 4294967295;
}

function renderDemandEstimate() {
  const model = state?.demand_model;
  const weekdayModel = model?.generator_version === "annual_weekday_v2";
  const weekdayOnly = weekdayModel && model.weekday_only === true;
  const activeWeekdays = weekdayOnly ? model.active_weekdays || [0, 1, 2, 3, 4] : model?.active_weekdays || [0, 1, 2, 3, 4, 5, 6];
  const weekdayScope = weekdayOnly ? "Monday-Friday (five active weekdays; weekends excluded)" : "Monday-Sunday";
  $("meanDailyScope").textContent = `Average across ${weekdayOnly ? "Monday-Friday" : "Monday-Sunday"} before the multiplier`;
  const draft = demandModelFromFields();
  const effectiveMean = draft.base_mean_requests_per_day * draft.multiplier;
  $("demandMultiplierValue").textContent = `${Number.isFinite(draft.multiplier) ? draft.multiplier.toFixed(2) : "\u2014"}\u00d7`;
  $("annualDemandFields").hidden = !model;
  $("applyDemandModel").hidden = !model;
  $("annualProfile").textContent = model
    ? `${model.profile_source || "Annual empirical demand profile"}${model.training_day_count == null ? "" : ` \u00b7 ${show(model.training_day_count)} source days`}`
    : "An annual empirical profile is not loaded for this scenario. The plan retains its existing demand.";
  $("annualDemandEstimate").textContent = model && validDemandModel(draft)
    ? weekdayModel
      ? `Expected demand: ${show(effectiveMean, 2)} requests per day averaged equally across ${weekdayScope} (${show(draft.base_mean_requests_per_day, 2)} \u00d7 ${show(draft.multiplier, 2)}). Within-weekday variability: CV ${show(draft.daily_cv, 3)}, or ${show(effectiveMean * draft.daily_cv, 2)} requests RMS standard deviation around the weekday means. CV 0 keeps weekday differences; fractional integer rounding can still vary counts.`
      : `Expected demand: ${show(effectiveMean, 2)} requests per day (${show(draft.base_mean_requests_per_day, 2)} \u00d7 ${show(draft.multiplier, 2)}); approximate daily standard deviation ${show(effectiveMean * draft.daily_cv, 2)} requests. Integer rounding can add small variation.`
    : model ? `Use a base mean and scaled mean from 0 to 5000 requests/day, a multiplier from 0 to 3, variability from 0 to ${model.daily_cv_max ?? 3}, and an integer demand seed from 0 to 4294967295.` : "";
  $("annualDemandSamplingNote").hidden = !model;
  $("annualDemandSamplingNote").textContent = model
    ? weekdayModel
      ? "The multiplier scales expected weekday means. Identical profile, dates, settings and seed repeat the sample. At fixed seed and CV, increasing the multiplier cannot reduce sampled full-day counts. Changing CV or seed creates a different sample; compare multiple demand seeds. The table shows the applied model; Generate demand applies edits."
      : "The multiplier scales the expected mean, not the exact sampled total. Identical settings and seed repeat the sample. Changing parameters can resample later days, so a higher multiplier can produce fewer requests even with the same seed. Compare multiple demand seeds."
    : "";
  $("annualDemandAssumption").textContent = model
    ? weekdayModel
      ? [model.calendar_assumption || "Each weekday uses its observed dates and trip profile; missing dates are not zeros. Weekdays with no source dates use an explicit pooled fallback.", ...(weekdayOnly ? ["Saturday and Sunday are excluded by this study's design and receive no generated demand. Mean and CV describe the five active weekdays only."] : []), ...(model.warnings || [])].join(" ")
      : "The annual profile supplies trip locations, time of day and party sizes for every simulated day. Weekend demand is generated from the observed-day profile; it is not an observed weekend replay."
    : "";
  const profiles = weekdayModel && Array.isArray(model.weekday_profiles) ? model.weekday_profiles.filter(day =>
    !weekdayOnly || day.active !== false && activeWeekdays.includes(day.weekday) && day.profile_basis !== "excluded_by_study_design") : [];
  $("weekdayDemandTable").hidden = !profiles.length;
  if (profiles.length) {
    tableInto("weekdayDemandTable", ["Weekday", "Applied mean/day", "Applied std/day", "Observed days", "Coverage"],
      [...profiles].sort((a, b) => a.weekday - b.weekday).map((day) => {
        const basis = day.profile_basis === "weekday_observed"
          ? day.empirical_mean_requests_per_day === 0 ? "Observed zero eligible demand" : "Weekday observations"
          : day.profile_basis === "pooled_fallback_no_observed_days" ? "Pooled fallback: no observed dates" : "Legacy pooled fallback";
        return [day.weekday_name, show(day.effective_mean_requests_per_day, 2),
          show(day.effective_std_requests_per_day, 2),
          `${day.training_day_count ?? 0} (${day.positive_demand_day_count ?? 0} with demand)`,
          [basis, `${day.missing_source_day_count ?? 0} missing source dates`, ...(day.warnings || [])].join("; ")];
      }));
  } else $("weekdayDemandTable").replaceChildren();
}

for (const id of ["meanDailyRequests", "demandMultiplier", "dailyDemandCv", "annualDemandSeed"])
  $(id).oninput = renderDemandEstimate;

$("applyDemandModel").onclick = () => action(async () => {
  if (state.deployment_started || !state.demand_model)
    throw Error("Generate an annual demand experiment before applying the plan.");
  const settings = demandModelFromFields();
  if (!validDemandModel(settings))
    throw Error(`Use a base mean and scaled mean from 0 to 5000 requests/day, a multiplier from 0 to 3, variability from 0 to ${state.demand_model.daily_cv_max ?? 3}, and an integer demand seed from 0 to 4294967295.`);
  await savePlan();
  state = await api("/api/demand_model", settings);
  fillDemandFields();
  renderState();
  notice("Microtransit demand generated from the annual profile. Apply the plan to run this experiment.");
});

function fillSimulationSeed() {
  $("simulationSeed").value = state.simulation_seed ?? 42;
}

function supportsJourneyStrategy() {
  return Boolean(state?.service_strategy && state.demand?.mode === "events" &&
    Array.isArray(state.demand.events) && state.demand.events.every((event) => event.mode === "taxi"));
}

function fillServiceStrategy() {
  const settings = state.service_strategy;
  if (!settings) { renderServiceStrategyControls(); return; }
  $("serviceStrategy").value = settings.mode;
  $("feederFleetPolicy").value = feederFleetPolicy(settings);
  $("feederReuseRadius").value = settings.feeder_reuse_radius_miles ?? "";
  $("feederRatio").value = settings.feeder_distance_ratio_limit ?? 0.5;
  // A range input rounds arbitrary CLI values to its 0.05 step. Retain the
  // exact loaded value until the user actually moves the slider.
  initialFeederRatio = {value: settings.feeder_distance_ratio_limit ?? 0.5,
    field: String($("feederRatio").value)};
  $("detourRatio").value = settings.detour_ratio_limit;
  $("transferBuffer").value = settings.transfer_buffer_seconds;
  renderServiceStrategyControls();
}

function connectionSelection(settings, historical = false) {
  return settings?.connection_selection ??
    (historical || Number.isFinite(settings?.max_bus_wait_seconds) ? "timetable_feasible" : "distance_only");
}

function feederFleetPolicy(settings) {
  // Missing metadata belongs to the historical shared-fleet behavior. The
  // dashboard launcher supplies the new default explicitly.
  return settings?.feeder_fleet_policy ?? "shared";
}

function serviceStrategyFromFields() {
  const number = (id) => String($(id).value).trim() === "" ? NaN : Number($(id).value);
  return {...state.service_strategy, mode: $("serviceStrategy").value,
    feeder_fleet_policy: $("feederFleetPolicy").value,
    feeder_reuse_radius_miles: feederReuseRadiusFromField(),
    feeder_distance_ratio_limit: feederRatioFromField(),
    detour_ratio_limit: number("detourRatio"), transfer_buffer_seconds: number("transferBuffer"),
    connection_selection: connectionSelection(state.service_strategy),
    max_bus_wait_seconds: state.service_strategy.max_bus_wait_seconds ?? null};
}

function feederReuseRadiusFromField() {
  const field = String($("feederReuseRadius").value).trim();
  // An explicitly loaded legacy unlimited policy remains unlimited until the
  // user enters a number. Clearing a finite value must not disable its limit.
  if (field === "") return state?.service_strategy?.feeder_reuse_radius_miles == null ? null : NaN;
  return Number(field);
}

function feederRatioFromField() {
  const field = String($("feederRatio").value);
  if (initialFeederRatio && field === initialFeederRatio.field) return initialFeederRatio.value;
  return field.trim() === "" ? NaN : Number(field);
}

function renderServiceStrategyControls() {
  const available = supportsJourneyStrategy();
  $("serviceStrategyPanel").hidden = !available;
  $("serviceStrategyUnavailable").hidden = available || !state?.service_strategy;
  $("serviceStrategyUnavailable").textContent = state?.demand?.mode === "uniform"
    ? "Connecting-service settings require individual door-to-door microtransit requests. This scenario uses uniform bus and microtransit demand and retains its existing service behavior."
    : "Connecting-service settings require individual door-to-door microtransit requests. This scenario includes other passenger demand, which retains its existing service behavior.";
  const locked = busy || state?.deployment_started || !available;
  const intermodal = $("serviceStrategy").value === "intermodal";
  for (const id of ["serviceStrategy", "applyServiceStrategy"]) $(id).disabled = locked;
  for (const id of ["feederFleetPolicy", "feederRatio", "detourRatio", "transferBuffer"]) $(id).disabled = locked || !intermodal;
  const reactive = intermodal && $("feederFleetPolicy").value === "reactive_bus_stop";
  $("feederReuseRadius").disabled = locked || !reactive;
  const reuseRadius = feederReuseRadiusFromField();
  const reuseText = reuseRadius === null ? "without a distance limit (legacy unlimited reuse)"
    : Number.isFinite(reuseRadius) && reuseRadius >= 0 && reuseRadius <= 100 ? `within ${show(reuseRadius, 3)} miles of pickup`
      : "within the configured reuse radius";
  $("feederReuseRadiusNote").textContent = !reactive
    ? "The reuse radius applies only to the separate reactive feeder pool."
    : `Reuse an available feeder ${reuseText}, measured in projected map distance. If none qualifies, create a taxi at the nearest bus stop using native directed approach distance.`;
  $("taxiCountLabel").textContent = reactive ? "Initial direct/fallback fleet" : "Microtransit fleet";
  $("feederFleetNote").textContent = !intermodal
    ? "The door-to-door baseline uses the initial shared fleet. Connecting feeder settings apply only to the connecting scenario."
    : reactive
      ? `The initial fleet serves direct trips and direct fallbacks. First-mile, last-mile and transfer-recovery legs use a separate six-seat feeder pool, initially empty. Reuse an available feeder taxi ${reuseText}; when none qualifies, create one at the bus stop with the shortest native directed approach distance to pickup. A pickup already at a bus stop uses that same stop for creation. After dropoff, feeder taxis park and remain available for later feeder requests. Vehicles are not staged ahead of passenger readiness; there is no fixed feeder-fleet size limit, so total supply can grow beyond the initial fleet.`
      : "Direct trips, first-mile, last-mile and recovery legs share the initial six-seat fleet. Available taxis are dispatched from their current locations and remain available for later jobs; no taxi is created for each feeder leg.";
  const alpha = feederRatioFromField();
  const alphaText = Number.isFinite(alpha) && alpha >= 0 && alpha <= 1 ? formatFeederRatio(alpha) : "—";
  $("feederRatioValue").textContent = alphaText;
  $("feederRatioRule").textContent = `Strict rule: first-mile + last-mile microtransit distance < ${alphaText} × direct microtransit distance. Bus mileage is excluded.`
    + (alpha === 0 ? " α = 0 disables bus connections." : alpha === 1 ? " α = 1.0 retains the previous strict saving rule." : "");
  const selection = connectionSelection(state?.service_strategy);
  const waitLimit = state?.service_strategy?.max_bus_wait_seconds;
  $("serviceWaitPolicy").hidden = !intermodal;
  $("serviceWaitPolicy").textContent = waitLimit == null
    ? "After the first mile and transfer buffer, wait for the next qualifying bus on the selected line and ordered stop pair, without a bus-wait timeout. The study horizon and available service still apply."
    : `This launched scenario retains a bus-wait limit of ${show(waitLimit)} seconds. Use a fresh default scenario for waiting without a bus-wait timeout.`;
  $("serviceStrategyNote").textContent = intermodal
    ? (selection === "distance_only"
      ? "Choose an ordered boarding/alighting pair on one bus line by the shortest first-mile plus last-mile road distance. Initial selection does not screen departure times or use earlier departures to break ties. "
      : "This launched scenario retains the legacy timetable-feasible selection policy, including departure-time screening. ")
      + "The strict feeder-distance rule above and the total-path detour ratio (default 1.5) must both hold. The next bus after actual first-mile completion must also meet the distance budget. Pickup deadhead and charging are measured in results. Requests without a qualifying stop pair use a direct taxi; if no qualifying bus remains before the horizon after access, a recovery taxi starts from the transfer stop."
    : "Baseline: each original passenger request is served directly by six-seat microtransit. Use the same demand and seed when comparing connecting service.";
  if (available && intermodal && !plan.lines.some((line) => line.timetable_available || Array.isArray(line.schedule) && line.schedule.length))
    $("serviceStrategyNote").textContent += " No fixed-route timetable is loaded, so every request will use direct microtransit fallback. Load a plan with bus timetables to enable connections.";
  if (state?.deployment_started) $("serviceStrategyNote").textContent += " Service settings are fixed after deployment; start a fresh simulation for another scenario.";
}

async function applyServiceStrategy(force = false) {
  if (!state.service_strategy || state.deployment_started) throw Error("Service settings require an undeployed scenario.");
  if (!supportsJourneyStrategy()) throw Error("Connecting-service settings require individual door-to-door microtransit requests.");
  const settings = serviceStrategyFromFields();
  if (settings.feeder_reuse_radius_miles !== null && (!Number.isFinite(settings.feeder_reuse_radius_miles) ||
      settings.feeder_reuse_radius_miles < 0 || settings.feeder_reuse_radius_miles > 100))
    throw Error("Enter a feeder reuse radius from 0 to 100 miles. A loaded legacy unlimited radius can remain blank.");
  if (!["door_to_door", "intermodal"].includes(settings.mode) ||
      !["shared", "reactive_bus_stop"].includes(settings.feeder_fleet_policy) ||
      !Number.isFinite(settings.feeder_distance_ratio_limit) || settings.feeder_distance_ratio_limit < 0 || settings.feeder_distance_ratio_limit > 1 ||
      !Number.isFinite(settings.detour_ratio_limit) || settings.detour_ratio_limit < 1 || settings.detour_ratio_limit > 10 ||
      !Number.isFinite(settings.transfer_buffer_seconds) || settings.transfer_buffer_seconds < 0 || settings.transfer_buffer_seconds > 600 ||
      !["distance_only", "timetable_feasible"].includes(settings.connection_selection) ||
      (settings.max_bus_wait_seconds !== null && (!Number.isFinite(settings.max_bus_wait_seconds) || settings.max_bus_wait_seconds < 1 || settings.max_bus_wait_seconds > 86400)))
    throw Error("Use a distance ratio from 1 to 10, feeder ratio α from 0 to 1, and transfer buffer from 0 to 600 seconds. A recorded legacy bus-wait limit must be from 1 to 86400 seconds.");
  if (force || Object.keys(settings).some((key) => settings[key] !== state.service_strategy[key]))
    state = await api("/api/service_strategy", settings);
  fillServiceStrategy();
}

$("serviceStrategy").onchange = renderServiceStrategyControls;
$("feederFleetPolicy").onchange = renderServiceStrategyControls;
$("feederReuseRadius").oninput = renderServiceStrategyControls;
$("feederRatio").oninput = () => { initialFeederRatio = null; renderServiceStrategyControls(); };
$("applyServiceStrategy").onclick = () => action(async () => {
  await applyServiceStrategy(true); renderState(); notice("Service settings applied. Apply the plan to run this scenario.");
});

async function applySimulationSeed(force = false) {
  if (state.deployment_started || state.simulation_seed_editable === false)
    throw Error("The simulation seed is fixed for this session. Start a fresh simulation to change it.");
  const text = String($("simulationSeed").value).trim();
  const seed = /^\d+$/.test(text) ? Number(text) : NaN;
  if (!Number.isInteger(seed) || seed < 0 || seed > 2147483647)
    throw Error("Enter an integer simulation seed from 0 to 2147483647.");
  if (force || seed !== (state.simulation_seed ?? 42) || state.simulation_ready === false)
    state = await api("/api/simulation_seed", {seed});
  fillSimulationSeed();
}

$("applySimulationSeed").onclick = () => action(async () => {
  await applySimulationSeed(true);
  renderState();
  notice(`Simulation seed ${state.simulation_seed ?? 42} selected. Demand sampling keeps its separate seed.`);
});

// CARLA view ----------------------------------------------------------------
// The camera endpoint reads the shared sensor's latest callback independently
// of long simulation advances. Scenic dashboard's preview.js keeps the old image visible
// until its replacement decodes. Opening this tab never ticks either simulator.
let workspaceTab = "network",
  carlaTimer = null,
  carlaInFlight = false,
  carlaFrame = null,
  carlaSelectionRevision = 0,
  busCameraGeneration = null;
const busCameraNodes = new Map();

// Like Scenic dashboard, each sensor gets a labeled card and uses preview.js for decoded
// image replacement. Rebuild on selection changes to discard pending decodes
// from the previous bus, even if that bus emitted the same CARLA frame number.
function renderBusCameras(preview) {
  const rig = preview.bus_cameras || {};
  const generation = `${rig.vehicle_id ?? ""}:${rig.generation ?? ""}`;
  const views = rig.views || [];
  if (generation !== busCameraGeneration) {
    $("busCameraGrid").replaceChildren();
    busCameraNodes.clear();
    busCameraGeneration = generation;
  }
  $("busCameraTitle").textContent =
    rig.vehicle_id == null
      ? "Bus surround cameras"
      : `Bus ${rig.vehicle_id} · Surround cameras`;
  $("busCameraMessage").textContent = rig.error
    ? `Cameras unavailable: ${rig.error}. Select Network overview and reselect the bus to retry.`
    : !preview.available
      ? "Six camera views require a live CARLA session."
      : preview.selected_vehicle == null
        ? "Select a bus in Follow bus to see its six camera views."
        : rig.vehicle_id == null
          ? "Waiting for the selected bus to appear in CARLA."
          : "Advance the simulation to refresh all views. Pausing keeps the last frames.";
  for (const view of views) {
    let nodes = busCameraNodes.get(view.id);
    if (!nodes) {
      const card = document.createElement("figure");
      card.className = "bus-camera-card";
      const screen = document.createElement("div");
      screen.className = "bus-camera-screen";
      const waiting = document.createElement("span");
      waiting.textContent = "Awaiting frame";
      const image = document.createElement("img");
      image.alt = `Bus ${rig.vehicle_id}: ${view.label}`;
      image.hidden = true;
      screen.append(waiting, image);
      const caption = document.createElement("figcaption");
      const label = document.createElement("strong");
      label.textContent = view.label;
      const frame = document.createElement("span");
      caption.append(label, frame);
      card.append(screen, caption);
      $("busCameraGrid").append(card);
      nodes = { image, frame, waiting };
      busCameraNodes.set(view.id, nodes);
    }
    nodes.frame.textContent = view.frame == null ? "Pending" : `Frame ${view.frame}`;
    if (view.image) {
      updatePreviewImage(nodes.image, view.image);
      nodes.image.hidden = false;
      nodes.waiting.hidden = true;
    }
  }
}

function hasCarlaView() {
  return (
    state?.city === "Town12" || Boolean(state?.visualization?.camera_enabled)
  );
}

function setWorkspaceTab(name) {
  workspaceTab = name === "carla" && hasCarlaView() ? "carla" : "network";
  for (const tab of ["network", "carla"]) {
    const selected = tab === workspaceTab;
    $(tab + "Tab").setAttribute("aria-selected", String(selected));
    $(tab + "Tab").tabIndex = selected ? 0 : -1;
    $(tab + "Panel").hidden = !selected;
  }
  $("networkFitControls").hidden = workspaceTab !== "network";
  clearTimeout(carlaTimer);
  if (workspaceTab === "carla") refreshCarlaPreview();
  else draw();
}

async function refreshCarlaPreview() {
  if (workspaceTab !== "carla" || document.hidden || carlaInFlight) return;
  carlaInFlight = true;
  const selectionRevision = carlaSelectionRevision;
  try {
    const suffix =
      carlaFrame === null ? "" : `?after=${encodeURIComponent(carlaFrame)}`;
    const preview = await api("/api/carla" + suffix);
    if (workspaceTab !== "carla" || selectionRevision !== carlaSelectionRevision) return;
    $("carlaMessage").textContent = preview.message;
    $("carlaFrame").textContent =
      preview.frame == null
        ? "CARLA camera"
        : `CARLA frame ${preview.frame} \u00b7 ${preview.stop_site ? "Stop location inspection" : preview.camera_mode === "fixed" || preview.selected_vehicle == null ? "Route overview" : "Following bus " + preview.selected_vehicle}`;
    renderBusCameras(preview);
    if (preview.image) {
      updatePreviewImage($("carlaImage"), preview.image);
      $("carlaImage").hidden = false;
    }
    carlaFrame = preview.cursor ?? preview.frame ?? null;
  } catch (error) {
    $("carlaMessage").textContent = `Camera unavailable: ${error.message}`;
  } finally {
    carlaInFlight = false;
    if (workspaceTab === "carla" && !document.hidden)
      carlaTimer = setTimeout(refreshCarlaPreview, 5000);
  }
}

for (const [index, tab] of ["network", "carla"].entries()) {
  $(tab + "Tab").onclick = () => setWorkspaceTab(tab);
  $(tab + "Tab").onkeydown = (event) => {
    if (
      !["ArrowLeft", "ArrowRight", "Home", "End"].includes(event.key) ||
      !hasCarlaView()
    )
      return;
    event.preventDefault();
    const next =
      event.key === "Home"
        ? "network"
        : event.key === "End"
          ? "carla"
          : ["carla", "network"][index];
    setWorkspaceTab(next);
    $(next + "Tab").focus();
  };
}
document.addEventListener("visibilitychange", () => {
  clearTimeout(carlaTimer);
  if (!document.hidden && workspaceTab === "carla") refreshCarlaPreview();
});

// Simulation controls --------------------------------------------------------
// Apply creates zones, routes, bus runs, and taxis through TransitService.deploy.
$("deploy").onclick = () =>
  action(async () => {
    if (state.simulation_seed_editable !== false) await applySimulationSeed();
    await savePlan();
    if (supportsJourneyStrategy()) await applyServiceStrategy();
    state = await api("/api/deploy", {
      taxi_count: Number($("taxiCount").value),
    });
    plan = { stops: state.stops, lines: state.lines };
    renderState();
    notice(
      state.mode === "preview"
        ? "Plan applied in preview. Advancing previews demand only; service scores require METS-R."
        : "Plan applied. Advance the simulator to generate demand and run service.",
    );
  });

// The step request can run for minutes of wall time. Progress is a read-only
// copy of the last completed native snapshot; it never asks SIM to advance.
function stopAdvanceProgress(session) {
  if (!session) return;
  session.active = false;
  clearTimeout(session.timer);
  if (advanceProgress === session) advanceProgress = null;
}

function startAdvanceProgress() {
  stopAdvanceProgress(advanceProgress);
  if (state.mode !== "live") return null;
  const session = {active: true, polling: false, timer: null,
    revision: Number.isFinite(state.progress_revision) ? state.progress_revision : -1};
  advanceProgress = session;
  session.timer = setTimeout(() => pollAdvanceProgress(session), 750);
  return session;
}

async function pollAdvanceProgress(session) {
  if (!session.active || advanceProgress !== session || session.polling) return;
  session.polling = true;
  session.timer = null;
  try {
    const update = await api("/api/progress");
    if (!session.active || advanceProgress !== session || !update?.partial_state || update.available === false) return;
    if (!Number.isFinite(update.tick) || !Number.isFinite(update.seconds)) return;
    if (update.tick < (state.tick ?? -1) || update.seconds < (state.seconds ?? 0)) return;
    if (Number.isFinite(update.progress_revision)) {
      if (update.progress_revision <= session.revision) return;
      session.revision = update.progress_revision;
    } else if (update.tick === state.tick && update.seconds === state.seconds) return;
    // Bus selection is interactive during a long step. A published snapshot
    // may predate that selection, so it must not change the user's camera.
    state = {...state, ...update, selected_vehicle: state.selected_vehicle};
    if (state.at_horizon) running = false;
    renderState({progressOnly: true});
  } catch (_) {
    // A failed read must not cancel or duplicate the in-flight native command.
    // The authoritative step reply still supplies the completed result.
  } finally {
    session.polling = false;
    if (session.active && advanceProgress === session)
      session.timer = setTimeout(() => pollAdvanceProgress(session), 750);
  }
}

// Advance requests simulation seconds; the backend converts them into SIM ticks.
async function advance() {
  const progress = startAdvanceProgress();
  let update;
  try {
    update = await api("/api/step", {
      seconds: Number($("stepSeconds").value),
      auto_dispatch: $("autoDispatch").checked,
      compact: true,
    });
  } finally {
    stopAdvanceProgress(progress);
  }
  state = update.partial_state ? {...state, ...update} : update;
  if (state.at_horizon) running = false;
  renderState();
  // Fetch the frame for this completed batch; the timer covers long advances.
  if (workspaceTab === "carla") {
    clearTimeout(carlaTimer);
    await refreshCarlaPreview();
  }
}

// Continuous mode awaits each step. Pause prevents the next request after the
// current step finishes; it does not cancel an in-flight simulator operation.
$("step").onclick = () => action(advance);
$("run").onclick = async () => {
  if (running) {
    running = false;
    renderControls();
    return;
  }
  if (busy) return;
  running = true;
  while (running) {
    await action(advance);
    if (running) await new Promise((resolve) => setTimeout(resolve, 0));
  }
  renderControls();
};

// Dispatch assigns pending taxi requests; refresh queries state without stepping.
$("dispatch").onclick = () =>
  action(async () => {
    state = await api("/api/dispatch", {});
    renderState();
  });
$("refresh").onclick = () =>
  action(async () => {
    state = await api("/api/refresh", {});
    renderState();
  });

// Selection can remain responsive during a step: the backend uses its cached
// fleet snapshot and forwards selection to an optional external visualizer.
$("vehicle").onchange = async () => {
  const revision = ++carlaSelectionRevision;
  const vehicleId = $("vehicle").value === "" ? null : Number($("vehicle").value);
  carlaFrame = null;
  renderBusCameras({available: true, selected_vehicle: vehicleId});
  try {
    const result = await api("/api/select_vehicle", {
      vehicle_id: vehicleId,
    });
    if (revision !== carlaSelectionRevision) return;
    ++carlaSelectionRevision;
    state.selected_vehicle = result.selected_vehicle;
    draw();
    clearTimeout(carlaTimer);
    if (workspaceTab === "carla") await refreshCarlaPreview();
  } catch (error) {
    notice(error.message, true);
  }
};

// Dashboard rendering --------------------------------------------------------
// Freeze plan editing once deployment starts, including partial deployments,
// since retrying creation commands could duplicate service in the simulator.
function renderControls() {
  if (!state) return;
  for (const id of [
    "updateStop",
    "removeStop",
    "newStop",
    "newLine",
    "updateLine",
    "removeLine",
    "addMode",
    "planFile",
    "lineStopPicker",
    "taxiCount",
    "lineName",
    "stopName",
    "stopRoad",
    "stopX",
    "stopY",
  ]) {
    $(id).disabled = busy || state.deployment_started || (fixedHistoricalBusSupply() && id !== "taxiCount");
  }
  for (const id of ["meanDailyRequests", "demandMultiplier", "dailyDemandCv", "annualDemandSeed", "applyDemandModel"])
    $(id).disabled = busy || state.deployment_started || !state.demand_model;
  for (const id of ["simulationSeed", "applySimulationSeed"])
    $(id).disabled = busy || state.deployment_started || state.simulation_seed_editable === false;
  $("simulationSeedNote").textContent = state.deployment_started
    ? `Simulation seed ${state.simulation_seed ?? 42} is fixed for this experiment. Demand sampling uses its separate seed.`
    : state.simulation_seed_editable === false
      ? `Simulation seed ${state.simulation_seed ?? 42} was set at launch. This connection cannot change it.`
      : "Controls the simulator's random choices. Changing it prepares a fresh simulator before deployment; demand sampling has its own seed.";
  $("deploy").disabled = busy || state.deployment_started;
  $("savePlan").textContent = fixedHistoricalBusSupply() ? "Export experiment" : "Save plan";
  for (const id of ["step", "dispatch"]) {
    $(id).disabled = busy || !state.deployed;
  }
  $("step").disabled = busy || !state.deployed || state.at_horizon;
  $("run").disabled = !state.deployed || state.at_horizon || (busy && !running);
  $("run").textContent = running ? "Pause after this step" : state.simulation_horizon_seconds ? "Run to period end" : "Run continuously";
  $("refresh").disabled = busy;
  renderServiceStrategyControls();
  $("vehicle").disabled = false;
  for (const id of ["inspectSite", "candidateMode"])
    $(id).disabled = busy || state.deployment_started || fixedHistoricalBusSupply();
  const scheduled = plan?.lines?.find((line) => line.id === selectedLine)?.schedule;
  if (scheduled) $("lineStopPicker").disabled = true;
  updateOrderControls();
  renderCandidates();
}

// Application evidence uses text nodes throughout, including source filenames.
function tableInto(id, headers, rows) {
  const table = document.createElement("table");
  const head = document.createElement("thead");
  const tr = document.createElement("tr");
  headers.forEach((label) => { const th = document.createElement("th"); th.textContent = label; tr.append(th); });
  head.append(tr); table.append(head);
  const body = document.createElement("tbody");
  rows.forEach((values) => {
    const row = document.createElement("tr");
    values.forEach((value) => { const cell = document.createElement("td"); cell.textContent = value ?? "—"; row.append(cell); });
    body.append(row);
  });
  table.append(body); $(id).replaceChildren(table);
}

function serviceClock(seconds) {
  const start = state?.baseline?.start_time || "00:00:00";
  const parts = start.split(":").map(Number);
  const total = Math.round(Number(seconds) + parts[0] * 3600 + (parts[1] || 0) * 60 + (parts[2] || 0));
  if (state?.baseline?.service_date) {
    // Calendar arithmetic only: source times remain local service times.
    const day = new Date(`${state.baseline.service_date}T00:00:00Z`);
    day.setUTCSeconds(total);
    return day.toISOString().slice(0, 19).replace("T", " ");
  }
  return `${String(Math.floor(total / 3600)).padStart(2, "0")}:${String(Math.floor(total / 60) % 60).padStart(2, "0")}:${String(total % 60).padStart(2, "0")}`;
}

function readable(value) {
  if (Array.isArray(value)) return value.map(readable).join("; ");
  if (value && typeof value === "object") return Object.entries(value).map(([key, item]) => `${key.replaceAll("_", " ")}: ${readable(item)}`).join(" · ");
  return value == null ? "Unavailable" : String(value);
}

function renderApplication() {
  const cosim = state.city === "Town12", baseline = state.baseline, model = state.demand_model;
  if (demandForecastData && demandForecastSource !== demandForecastSourceKey())
    renderDemandForecast({status: "unavailable", message: "Historical demand changed. Fit again to predict from the currently loaded cohort."});
  $("observedPanel").hidden = cosim || observedData?.status !== "ready";
  $("applicationKicker").textContent = cosim ? "Application · bus stop location selection" : "Application · Birmingham service baseline";
  $("applicationTitle").textContent = cosim ? "Choose where the bus should stop" : baseline && baseline.status !== "unavailable" ? "Fixed transit + six-seat microtransit" : "Baseline data not loaded";
  $("applicationSummary").textContent = cosim
    ? "Compare a proposed stop with its current location, inspect the curb in CARLA, then run the revised route in METS-R. The Town12 network is an illustrative site study."
    : baseline?.status === "unavailable" ? baseline.message : baseline
      ? `Study period ${baseline.service_date || ""} ${baseline.start_time || ""} to ${baseline.end_date || baseline.service_date || ""} ${baseline.end_time || ""}. ${baseline.fixed_transit?.route_count ?? state.lines.length} transit routes, using one representative stop pattern per route. ${model ? "Microtransit demand is generated from the annual empirical profile." : "The supplied demand is retained with this scenario."} Select a route to highlight it in red.`
      : "Custom / synthetic experiment. Start without --synthetic or --scenario to load the local observed baseline.";
  $("baselineDetails").hidden = !baseline;
  const facts = baseline && baseline.status !== "unavailable" ? [
    ["Transit routes", baseline.fixed_transit?.route_count ?? state.lines.length],
    ["Mean requests / day", model ? show(model.mean_requests_per_day, 2) : "—"],
    ["Microtransit capacity", `${state.microtransit_capacity ?? 6} seats`],
    ["Simulation period", `${show((baseline.duration_seconds || 0) / 86400, 2)} days`],
  ] : [];
  $("baselineFacts").replaceChildren(...facts.map(([label, value]) => {
    const node = document.createElement("div"), title = document.createElement("span"), number = document.createElement("strong");
    title.textContent = label; number.textContent = value; node.append(title, number); return node;
  }));
  $("baselineProvenance").replaceChildren(...Object.entries(baseline || {}).filter(([key]) => key !== "bus_supply").map(([key, value]) => {
    const p = document.createElement("p"); p.textContent = `${key.replaceAll("_", " ")}: ${readable(value)}`; return p;
  }));
  $("siteStudy").hidden = !cosim;
  $("candidateModeLabel").hidden = !cosim;
  $("inspectSite").hidden = !cosim;
  $("microtransitCapacity").textContent = `${state.microtransit_capacity ?? 6} passenger seats per vehicle · parks when unassigned`;
  $("warmupText").textContent = state.bus_supply_mode === "observed_replay"
    ? "Buses replay dated GPS positions and supported stop events. Timetable fallback is labeled separately. Boarding and dropoff use native passenger events; bus motion is exogenous, with no modeled bus energy or charging."
    : state.bus_supply_mode === "recovered_schedule"
    ? "Recovered stop timetables set departure targets. Native buses follow the road network; traffic, boarding, vehicle availability and charging can delay service. GPS trajectories are not imposed. This mode requires separate service validation."
    : (state.lines || []).some((line) => line.schedule)
    ? "Imported per-stop departure times are requested constraints. Buses start from holding routes; vehicle availability and startup positioning can delay actual departures. Trips still in progress at the period end remain unfinished in the results."
    : "New buses begin with simulator startup positioning. Requested schedules apply to service runs; actual departures depend on vehicle availability.";
  const report = state.calibration;
  renderBusSupply();
  const calibrationRun = state.calibration_run || {};
  $("calibrationPanel").hidden = !report && !baseline && !state.calibration_run && !demandForecastData;
  $("demandForecastPanel").hidden = state.city === "Town12";
  const calibrationStatus = ["calibrated", "running", "unvalidated", "pending_targets"].includes(calibrationRun.status)
    ? calibrationRun.status : "pending_targets";
  const statusText = {
    calibrated: "Calibration checks passed for the recorded targets and runs.",
    running: "Calibration in progress. Results are pending until the simulation and target checks finish.",
    unvalidated: calibrationRun.reference_status === "calibrated"
      ? "Calibrated reference; this scenario has changed. Recorded checks apply to the reference settings."
      : "Calibration unvalidated. The available run results do not establish that the targets passed.",
    pending_targets: baseline?.status === "loading"
      ? "Calibration pending. Baseline inputs are still loading."
      : baseline?.status !== "ready"
      ? "Calibration pending. Load baseline inputs, define targets, and complete the required simulation checks."
      : "Calibration pending. Baseline inputs are loaded; no validated calibration profile has been applied.",
  };
  $("calibrationStatus").textContent = statusText[calibrationStatus] +
    (calibrationRun.message ? ` ${calibrationRun.message}` : "") +
    (calibrationRun.source_label ? ` Source: ${calibrationRun.source_label}.` : "");
  $("calibrationStatus").setAttribute("data-status", calibrationStatus);
  const checks = Array.isArray(calibrationRun.checks) ? calibrationRun.checks : [];
  $("calibrationRunChecks").hidden = !checks.length;
  tableInto("calibrationRunChecks", ["Validation check", "Target", "Simulation", "Result", "Details"],
    checks.map((check) => [check.label, check.target, check.simulated,
      check.passed === true ? "Passed" : check.passed === false ? "Not passed" : "Pending", check.note]));
  for (const id of ["calibrationMeasures", "calibrationDaily", "calibrationHourly", "calibrationTargets", "calibrationLimits"])
    $(id).hidden = !report;
  if (report) {
    tableInto("calibrationMeasures", ["Measure", "Observed / expected", "Simulated", "Difference", "Interpretation"],
      (report.measures || []).map((m) => [m.label + (m.unit ? ` (${m.unit})` : ""), show(m.observed, 2), show(m.simulated, 2), show(m.gap, 2), m.note || m.status]));
    const observations = Object.values(report.observed_statistics || {});
    $("calibrationTargets").hidden = !observations.length;
    tableInto("calibrationTargets", ["Completed-trip source measure", "Valid records", "Mean", "Median"],
      observations.map((item) => [item.label + (item.unit ? ` (${item.unit})` : ""), item.n, show(item.mean, 2), show(item.median, 2)]));
    tableInto("calibrationDaily", ["Service day", "Source records", "Eligible requests", "Retained requests", "Generated passengers", "Demand coverage"],
      (report.replay?.daily || []).map((row) => [row.date,
        row.raw_source_rows, row.raw_source_requests, row.source_requests, row.planned_passengers,
        row.coverage === "no_source_rows" ? "No source records — coverage unknown" : row.coverage?.replaceAll("_", " ")]));
    tableInto("calibrationHourly", ["Date / local hour", "Eligible source requests", "Retained requests", "Planned passengers", "Due requests"],
      (report.replay?.hourly || []).map((row) => [row.hour_label || row.hour, row.raw_source_requests, row.source_requests, row.planned_passengers, row.due_requests]));
    $("calibrationLimits").replaceChildren(...(report.limitations || []).map((note) => {const li = document.createElement("li"); li.textContent = note; return li;}));
  }
  renderCandidates();
}

let weekdayCalibrationData = null;

// Demand prediction is a read-only calibration diagnostic, separate from
// sampling empirical OD requests for the active simulation.
function demandForecastSourceKey() {
  const model = state?.demand_model;
  return model ? JSON.stringify([model.source, model.training_day_count, model.active_weekdays,
    (model.weekday_profiles || []).map(row => row.retained_requests)]) : null;
}

function forecastParameters() {
  const parameters = {};
  for (const [id, name, minimum, maximum, fallback] of [
    ["demandForecastHistory", "history_days", 28, 3660, 365],
    ["demandForecastHorizon", "horizon_days", 1, 90, 7],
    ["demandForecastHoldout", "validation_days", 7, 90, 28],
  ]) {
    const value = Number($(id).value || fallback);
    if (!Number.isInteger(value) || value < minimum || value > maximum)
      throw Error(`${name.replaceAll("_", " ")} must be a whole number from ${minimum} to ${maximum}.`);
    parameters[name] = value;
  }
  const start = $("demandForecastStart").value;
  if (start) {
    const parsed = new Date(`${start}T00:00:00Z`);
    if (!/^\d{4}-\d{2}-\d{2}$/.test(start) || !Number.isFinite(parsed.getTime()) || parsed.toISOString().slice(0, 10) !== start)
      throw Error("Choose a valid first prediction date.");
    parameters.forecast_start = start;
  }
  return parameters;
}

async function refreshDemandForecast() {
  if (demandForecastPending || state?.city === "Town12") return;
  demandForecastPending = true;
  $("demandForecastPanel").hidden = false;
  $("demandForecastRefresh").disabled = true;
  $("demandForecastResults").hidden = true;
  $("demandForecastExport").hidden = true;
  $("demandForecastStatus").textContent = "Fitting earlier observations and checking later holdout dates…";
  $("demandForecastStatus").setAttribute("data-status", "loading");
  try {
    const parameters = forecastParameters();
    const sourceKey = demandForecastSourceKey();
    const query = Object.entries(parameters).map(([key, value]) => `${key}=${encodeURIComponent(value)}`).join("&");
    const data = await api(`/api/demand_forecast?${query}`);
    if (sourceKey !== demandForecastSourceKey()) {
      renderDemandForecast({status: "unavailable", message: "Historical demand changed during fitting. Fit again to use the currently loaded cohort."});
      return;
    }
    renderDemandForecast(data);
    if (data.status === "ready") {
      $("demandForecastExport").href = `/api/demand_forecast?${query}`;
      $("demandForecastExport").hidden = false;
    }
  } catch (error) {
    demandForecastData = null;
    $("demandForecastStatus").textContent = `Demand prediction unavailable: ${error.message}`;
    $("demandForecastStatus").setAttribute("data-status", "error");
  } finally {
    demandForecastPending = false;
    $("demandForecastRefresh").disabled = false;
  }
}

function renderDemandForecast(data) {
  demandForecastData = data?.status === "ready" ? data : null;
  demandForecastSource = demandForecastSourceKey();
  $("demandForecastResults").hidden = !demandForecastData;
  $("demandForecastExport").hidden = !demandForecastData;
  if (!demandForecastData) {
    $("demandForecastStatus").textContent = data?.message || data?.reason || "Historical demand is unavailable for prediction.";
    $("demandForecastStatus").setAttribute("data-status", "unavailable");
    return;
  }
  $("calibrationPanel").hidden = false;
  $("demandForecastPanel").hidden = state?.city === "Town12";
  const training = data.training || {}, validation = data.validation || {}, model = data.model || {};
  const days = data.forecast || [];
  $("demandForecastStart").value = data.forecast_start;
  $("demandForecastStatus").textContent = `${model.name || "Demand model"} fitted to earlier daily request counts. Forecast starts ${data.forecast_start}; observations on or after that date are excluded from fitting.`;
  $("demandForecastStatus").setAttribute("data-status", "ready");
  const facts = [["Observed training days", show(training.observed_days, 0)],
    ["Missing active dates", show(training.missing_active_days, 0)],
    ["Prediction horizon", `${data.horizon_days} calendar days`],
    ["Expected requests in horizon", show(days.reduce((sum, row) => sum + row.predicted_requests, 0), 1)]];
  $("demandForecastFacts").replaceChildren(...facts.map(([label, value]) => {
    const node = document.createElement("div"), title = document.createElement("span"), number = document.createElement("strong");
    title.textContent = label; number.textContent = value; node.append(title, number); return node;
  }));
  $("demandForecastTraining").textContent = `Fit window: ${training.window_start} to ${training.window_end} (${training.history_days} calendar days requested). Observed dates: ${training.first_observed_date} to ${training.last_observed_date}. Missing active dates are excluded, not filled with zero. ${training.excluded_calendar_days || 0} dates are outside the source study's active weekdays.`;
  const validated = validation.status === "ready", metrics = validation.metrics || {};
  $("demandForecastValidation").textContent = validated
    ? `Held out ${validation.start_date} to ${validation.end_date}: ${validation.observed_days} observed days. This check fits only ${validation.training?.first_observed_date} to ${validation.training?.last_observed_date}, before the holdout begins. The final forecast above refits using all available earlier observations. MAE and RMSE are requests/day; WAPE is total absolute error divided by total observed requests. Lower is better.`
    : `Chronological validation unavailable: ${validation.reason || "not enough earlier observations"}. No forecast accuracy is established.`;
  $("demandForecastMetrics").hidden = !validated;
  const methods = [{id: "model", label: model.name || "Calendar model"},
    ...(data.baselines || [{id: "baseline", label: "Historical weekday mean"}])];
  tableInto("demandForecastMetrics", ["Forecast method", "MAE (requests/day)", "RMSE (requests/day)", "WAPE"],
    validated ? methods.map(({id, label}) => {
      const values = metrics[id];
      return [label, show(values?.mae, 2), show(values?.rmse, 2), Number.isFinite(values?.wape_pct) ? `${show(values.wape_pct, 2)}%` : "Undefined (zero observed total)"];
    }) : []);
  const backtest = data.backtest || {}, repeated = backtest.status === "ready";
  const strongest = (backtest.ranking || []).find(row => row.id !== "model");
  const comparison = strongest ? backtest.comparisons?.[strongest.id] : null;
  $("demandForecastBacktestNote").textContent = repeated
    ? `${backtest.fold_count} nonoverlapping windows, ${backtest.observed_days} observed days (${backtest.start_date} to ${backtest.end_date}). Every method fits only earlier dates and remains fixed throughout each window. Available training history varies by window.` +
      (comparison ? ` Model MAE is ${show(Math.abs(comparison.mae_improvement_pct), 1)}% ${comparison.mae_improvement_pct >= 0 ? "lower" : "higher"} than ${strongest.label}; it wins ${comparison.fold_wins}/${backtest.fold_count} windows and loses ${comparison.fold_losses}.` : "")
    : "Not enough earlier history for repeated chronological evaluation.";
  tableInto("demandForecastBacktest", ["Method", "MAE (requests/day)", "RMSE (requests/day)", "WAPE"],
    (backtest.ranking || []).map(row => [row.label, show(row.mae, 2), show(row.rmse, 2), Number.isFinite(row.wape_pct) ? `${show(row.wape_pct, 2)}%` : "Undefined"]));
  tableInto("demandForecastFolds", ["Holdout window", "Earlier observed days", ...methods.map(row => `${row.label} MAE`)],
    (backtest.folds || []).filter(row => row.status === "ready").map(row => [
      `${row.start_date} – ${row.end_date}`, row.training.observed_days,
      ...methods.map(method => show(row.metrics?.[method.id]?.mae, 2))]));
  tableInto("demandForecastDays", ["Date", "Weekday", "Predicted requests", "Weekday mean", "Study calendar"],
    days.map(row => [row.date, row.weekday_name, show(row.predicted_requests, 2), show(row.baseline_requests, 2), row.active ? "Active" : "Excluded weekday"]));
  tableInto("demandForecastHoldoutDays", ["Date", "Observed requests", "Predicted requests", "Weekday mean"],
    (validation.predictions || []).map(row => [row.date, show(row.actual_requests, 0), show(row.predicted_requests, 2), show(row.baseline_requests, 2)]));
  $("demandForecastModel").textContent = `${model.target_scope || "Daily requests"}. Features: ${(model.features || []).map(value => value.replaceAll("_", " ")).join(", ")}. Baseline: the historical mean for each weekday, using the same earlier training dates.`;
  $("demandForecastWarnings").replaceChildren(...(data.warnings || []).map(note => {
    const item = document.createElement("li"); item.textContent = note; return item;
  }));
  drawDemandForecast();
}

function renderForecastOd(data) {
  const ready = data?.kind === "forecast_od_holdout";
  $("forecastOdPanel").hidden = !ready;
  if (!ready) return;
  $("forecastOdNote").textContent = `${data.holdout_start} to ${data.holdout_end}: ${data.holdout_observed_days} observed weekdays. Spatial shares fit through ${data.training_end}. Each ${data.grid.cell_size_m / 1000} km cell shows a share of mapped recorded requests, including canceled and no-show attempts; all four maps use the same scale.`;
  $("forecastOdImage").src = "/api/demand_forecast/od.png";
}

function drawDemandForecast() {
  const days = demandForecastData?.forecast || [];
  if (!days.length || $("demandForecastResults").hidden || $("demandForecastPanel").hidden) return;
  const chart = $("demandForecastChart"); resizeCanvas(chart);
  const context = chart.getContext("2d"), width = chart.clientWidth, height = chart.clientHeight;
  context.clearRect(0, 0, width, height);
  const maximum = Math.max(1, ...days.flatMap(row => [row.predicted_requests, row.baseline_requests]));
  const ceiling = Math.ceil(maximum / 4) * 4;
  const plot = {left: 48, right: Math.max(64, width - 22), top: 25, bottom: Math.max(55, height - 42)};
  const x = index => plot.left + (days.length === 1 ? .5 : index / (days.length - 1)) * (plot.right - plot.left);
  const y = value => plot.bottom - value / ceiling * (plot.bottom - plot.top);
  context.font = "11px Segoe UI"; context.textBaseline = "middle";
  for (let tick = 0; tick <= 4; tick++) {
    const value = ceiling * tick / 4;
    context.strokeStyle = "#e3ebe6"; context.lineWidth = 1; context.beginPath(); context.moveTo(plot.left, y(value)); context.lineTo(plot.right, y(value)); context.stroke();
    context.fillStyle = "#526f63"; context.textAlign = "right"; context.fillText(show(value, 0), plot.left - 8, y(value));
  }
  const labels = Math.min(days.length, width < 500 ? 2 : 5);
  for (let index = 0; index < labels; index++) {
    const offset = labels === 1 ? 0 : Math.round(index * (days.length - 1) / (labels - 1));
    context.textAlign = "center"; context.fillText(days[offset].date.slice(5), x(offset), plot.bottom + 18);
  }
  context.textAlign = "left"; context.fillText("Expected requests / day", plot.left, 12);
  for (const [key, color] of [["baseline_requests", "#a36c36"], ["predicted_requests", "#247b69"]]) {
    context.strokeStyle = color; context.fillStyle = color; context.lineWidth = 2; context.beginPath();
    days.forEach((row, index) => index ? context.lineTo(x(index), y(row[key])) : context.moveTo(x(index), y(row[key])));
    context.stroke();
    days.forEach((row, index) => {context.beginPath(); context.arc(x(index), y(row[key]), 2.5, 0, 2 * Math.PI); context.fill();});
  }
}

$("demandForecastRefresh").onclick = refreshDemandForecast;

function renderLatestReplayStatus(data) {
  $("latestReplayLink").hidden = state?.city === "Town12" || data?.available !== true;
}

function patienceProbability(policy, seconds) {
  if (!policy || policy.family === "disabled") return null;
  if (policy.family === "fixed") return seconds >= policy.seconds ? 1 : 0;
  if (policy.family === "weibull") return -Math.expm1(-Math.pow(seconds / policy.scale_seconds, policy.shape));
  if (policy.family === "lognormal") {
    // Abramowitz–Stegun normal-CDF approximation, absolute error < 1e-7.
    const z = Math.log(seconds / policy.median_seconds) / policy.sigma, x = Math.abs(z), t = 1 / (1 + .2316419 * x);
    const tail = Math.exp(-x * x / 2) / Math.sqrt(2 * Math.PI) * t * (.319381530 + t * (-.356563782 + t * (1.781477937 + t * (-1.821255978 + t * 1.330274429))));
    return z >= 0 ? 1 - tail : tail;
  }
  return null;
}

function patienceBudgetQuantiles(policy) {
  if (!policy || policy.family === "disabled") return [];
  return [[.1, -1.2815515655446004], [.5, 0], [.9, 1.2815515655446004]].map(([probability, normal]) => {
    const seconds = policy.family === "fixed" ? policy.seconds : policy.family === "weibull"
      ? policy.scale_seconds * Math.pow(-Math.log1p(-probability), 1 / policy.shape)
      : policy.family === "lognormal" ? policy.median_seconds * Math.exp(policy.sigma * normal) : NaN;
    return {probability, seconds};
  }).filter(row => Number.isFinite(row.seconds));
}

function weightedWaitingCdf(reference) {
  const weights = new Map();
  (reference?.values_seconds || []).forEach((seconds, index) => {
    const count = reference.counts?.[index];
    if (Number.isFinite(seconds) && seconds >= 0 && Number.isFinite(count) && count > 0)
      weights.set(seconds, (weights.get(seconds) || 0) + count);
  });
  const total = [...weights.values()].reduce((sum, count) => sum + count, 0);
  let cumulative = 0;
  const points = [...weights].sort((a, b) => a[0] - b[0]).map(([seconds, count]) => {
    cumulative += count; return {seconds, count, cumulative, fraction: cumulative / total};
  });
  return {total, points, at(seconds) {
    let lo = 0, hi = points.length - 1, fraction = 0;
    while (lo <= hi) { const middle = Math.floor((lo + hi) / 2);
      if (points[middle].seconds <= seconds) { fraction = points[middle].fraction; lo = middle + 1; }
      else hi = middle - 1;
    }
    return fraction;
  }};
}

function nativeWaitingReference(data) {
  for (const key of ["study", "holdout", "training"]) {
    const reference = data?.simulated_waiting_reference?.[key];
    if (weightedWaitingCdf(reference).total > 0) return {key, reference,
      label: key === "study" ? "Native baseline · study run" : key === "holdout" ? "Native baseline · retrospective cohort (not study)" : "Native baseline · training run (not study)"};
  }
  return {key: null, reference: null, label: "Native completed waiting pending"};
}

function renderWeekdayWaitingOverlay() {
  if (!weekdayCalibrationData || $("weekdayCalibrationPanel").hidden) return;
  const data = weekdayCalibrationData, observed = weightedWaitingCdf(data.observed?.waiting_reference), native = nativeWaitingReference(data);
  const simulated = weightedWaitingCdf(native.reference);
  $("weekdayCdfSimulationLabel").textContent = native.label;
  const chart = $("weekdayWaitingOverlay"); resizeCanvas(chart);
  const context = chart.getContext("2d"), width = chart.clientWidth, height = chart.clientHeight;
  context.clearRect(0, 0, width, height);
  const last = Math.max(observed.points.at(-1)?.seconds || 0, simulated.points.at(-1)?.seconds || 0);
  const extent = $("weekdayCdfExtent").value;
  const maximumSeconds = extent === "all" ? Math.max(60, Math.ceil(last / 60) * 60) : (Number(extent) || 120) * 60;
  const plot = {left: 48, top: 24, right: Math.max(64, width - 18), bottom: Math.max(50, height - 44)};
  const x = seconds => plot.left + seconds / maximumSeconds * (plot.right - plot.left);
  const y = fraction => plot.bottom - fraction * (plot.bottom - plot.top);
  context.font = "10px Segoe UI"; context.textBaseline = "middle";
  for (const fraction of [0, .25, .5, .75, 1]) {
    context.strokeStyle = "#e3ebe6"; context.lineWidth = 1; context.beginPath(); context.moveTo(plot.left, y(fraction)); context.lineTo(plot.right, y(fraction)); context.stroke();
    context.fillStyle = "#526f63"; context.textAlign = "right"; context.fillText(`${fraction * 100}%`, plot.left - 8, y(fraction));
  }
  for (let index = 0; index <= 4; index++) {
    const seconds = maximumSeconds * index / 4;
    context.fillStyle = "#526f63"; context.textAlign = "center"; context.fillText(show(seconds / 60, maximumSeconds <= 240 ? 1 : 0), x(seconds), plot.bottom + 13);
  }
  context.textAlign = "left"; context.fillText("Completed passengers at or below time", plot.left, 11);
  context.textAlign = "center"; context.fillText("Pickup lateness / completed waiting (minutes)", (plot.left + plot.right) / 2, height - 10);
  for (const [curve, color] of [[observed, "#247b69"], [simulated, "#8253a2"]]) {
    if (!curve.total) continue;
    context.strokeStyle = color; context.lineWidth = 2.2; context.beginPath(); context.moveTo(x(0), y(0));
    let prior = 0;
    for (const point of curve.points) {
      if (point.seconds > maximumSeconds) break;
      context.lineTo(x(point.seconds), y(prior)); context.lineTo(x(point.seconds), y(point.fraction)); prior = point.fraction;
    }
    context.lineTo(x(maximumSeconds), y(prior)); context.stroke();
  }
  const tail = curve => show(100 * (1 - curve.at(maximumSeconds)), 2);
  $("weekdayWaitingOverlayNote").textContent = `Exact passenger-weighted empirical step CDFs. Observed: ${show(observed.total, 0)} completed passengers; ${native.key ? `${native.label}: ${show(simulated.total, 0)} completed passengers.` : "native study result is not yet available."} ${extent === "all" ? "The full observed and simulated tails are shown." : `Beyond ${show(maximumSeconds / 60, 0)} min: observed ${tail(observed)}%${simulated.total ? `, simulated ${tail(simulated)}%` : ""}.`} Observed pickup lateness is a proxy; it differs from native elapsed waiting. Neither curve is a latent-patience distribution.`;
}

$("weekdayCdfExtent").onchange = renderWeekdayWaitingOverlay;

function renderWeekdayCalibration(data) {
  weekdayCalibrationData = data;
  $("weekdayCalibrationPanel").hidden = state?.city === "Town12" || data?.kind !== "weekday_effective_patience";
  if (data?.kind !== "weekday_effective_patience") return;
  const observed = data.observed || {}, reference = observed.waiting_reference || {}, policy = data.patience_policy;
  $("weekdayCalibrationMessage").textContent = `${data.message || "Weekday calibration is being evaluated."} Population: ${observed.scope || "mapped six-seat weekday recorded attempts"}.`;
  const facts = [["Observed passenger attempts", show(observed.passengers, 0)], ["Completed passenger attempts", show(observed.served_passengers, 0)],
    ["Observed service rate", Number.isFinite(observed.service_rate) ? `${show(100 * observed.service_rate, 2)}%` : "—"],
    ["Observed unserved rate", Number.isFinite(observed.unserved_rate) ? `${show(100 * observed.unserved_rate, 2)}%` : "—"],
    ["Observed mean pickup lateness", Number.isFinite(reference.mean_seconds) ? `${show(reference.mean_seconds / 60, 2)} min` : "—"],
    ["Fit status", {qualified_fit: "Fit with remaining mismatch", validated_proxy: "Recorded checks passed"}[data.fit_status]
      || String(data.fit_status || "calculating").replaceAll("_", " ")]];
  const operating = observed.daily_operating_vehicle_ids;
  if (operating) facts.push(["Mapped weekday operating IDs · mean / median / peak",
    `${show(operating.mean, 2)} / ${show(operating.median, 0)} / ${show(operating.max, 0)}`]);
  $("weekdaySupplyNote").hidden = !operating;
  $("weekdaySupplyNote").textContent = operating ? `${show(operating.days, 0)} mapped weekday dates in this cohort. ${observed.operating_vehicle_definition || "A daily operating ID is a vehicle with at least one completed trip in the mapped six-seat weekday cohort."} These daily IDs are not a concurrently available fleet and do not directly determine the simulated fleet size.` : "";
  $("weekdayCalibrationFacts").replaceChildren(...facts.map(([label, value]) => {
    const item = document.createElement("div"), name = document.createElement("span"), number = document.createElement("strong");
    name.textContent = label; number.textContent = value; item.append(name, number); return item;
  }));
  const values = reference.values_seconds || [], counts = reference.counts || [];
  const total = counts.reduce((sum, count) => sum + count, 0);
  $("weekdayWaitingNote").textContent = `${show(total, 0)} passenger-weighted completed-trip observations. This CDF describes realized nonnegative pickup lateness among completed trips; it excludes unserved passengers and does not describe latent patience. Pickup lateness remains a proxy for elapsed simulated passenger waiting.`;
  const minutes = [0, 5, 15, 30, 60, 120];
  const native = nativeWaitingReference(data), simulatedCurve = weightedWaitingCdf(native.reference);
  tableInto("weekdayWaitingCurve", ["Time ≤", "Observed lateness CDF", native.key ? native.label : "Native waiting CDF"], minutes.map(minute => {
    const count = values.reduce((sum, seconds, index) => sum + (seconds <= minute * 60 ? counts[index] || 0 : 0), 0);
    return [`${minute} min`, total ? `${show(100 * count / total, 2)}%` : "Pending", simulatedCurve.total ? `${show(100 * simulatedCurve.at(minute * 60), 2)}%` : "Pending"];
  }));
  const fields = policy ? Object.entries(policy).filter(([key]) => !["family", "seed"].includes(key)).map(([key, value]) => `${key.replaceAll("_", " ")} = ${show(value, 3)}`) : [];
  const active = state?.patience_policy;
  const applied = policy && active && Object.entries(policy).every(([key, value]) => key === "seed" || active[key] === value);
  $("weekdayPatienceNote").textContent = policy ? `${policy.family} latent budget law; ${fields.join(", ")}. ${applied ? "This law is active in the current scenario." : "The current scenario has not confirmed this fitted law as active."} One original party shares one accumulated waiting budget across direct and connecting legs. This is the distribution of potential patience budgets across all requests, not the waiting-time distribution of completed passengers. For a request kept waiting with no pickup, this is the chance its sampled budget has expired by that duration. The realized unserved fraction also depends on vehicle pickup and the experiment horizon.` : "Patience parameters are being fitted. No completed calibration is claimed yet.";
  const quantiles = patienceBudgetQuantiles(policy);
  $("weekdayPatienceQuantiles").textContent = quantiles.length ? `Budget quantiles: ${quantiles.map(row => `P${row.probability * 100} = ${show(row.seconds / 60, 2)} min`).join(" · ")}. These characterize the model's latent tolerance, not observed or simulated completed-passenger waits.` : "";
  tableInto("weekdayPatienceCurve", ["Potential accumulated wait", "P(latent patience budget ≤ wait)"], minutes.filter(value => value > 0).map(minute => {
    const probability = patienceProbability(policy, minute * 60);
    return [`${minute} min`, Number.isFinite(probability) ? `${show(probability * 100, 2)}%` : "Pending"];
  }));
  const evaluation = data.evaluation || {};
  tableInto("weekdayCalibrationEvaluation", ["Native evaluation", "Target service", "Simulated service", "Absolute gap", "Waiting Wasserstein distance", "Check"],
    ["training", "holdout", ...(evaluation.study ? ["study"] : [])].map(key => {
      const result = evaluation[key] || {};
      const percent = value => Number.isFinite(value) ? `${show(value * 100, 2)}%` : "Pending";
      return [{training: "Training seed", holdout: "Retrospective cohort", study: "Final baseline study"}[key], percent(result.target_service_rate), percent(result.service_rate),
        Number.isFinite(result.service_absolute_gap) ? `${show(result.service_absolute_gap * 100, 2)} percentage points` : "Pending",
        Number.isFinite(result.waiting_wasserstein_seconds) ? `${show(result.waiting_wasserstein_seconds / 60, 2)} min` : "Pending",
        result.passed === true ? "Passed" : result.passed === false ? "Qualified / not passed" : "Pending"];
    }));
  $("weekdayCalibrationQualification").textContent = data.qualification || "Administrative noncompletion is not an identified reneging event. Fitting its rate with passenger patience is an effective simulation model.";
  renderWeekdayWaitingOverlay();
  if (observedData) renderObservations(observedData);
}

function renderObservations(data) {
  observedData = data;
  $("observedPanel").hidden = state?.city === "Town12" || data?.status !== "ready";
  if (data?.status !== "ready") return;
  const period = data.period, supply = data.supply, demand = data.demand;
  const daily = supply.daily_completed_vehicles_on_service_days;
  const wait = data.pickup_lateness.nonnegative;
  $("observedCoverage").textContent = `${period.start} to ${period.end} · ${period.source_present_days}/${period.calendar_days} days have source records; ${period.missing_source_days} missing days. ${data.population} These broader annual source aggregates precede network mapping and six-seat weekday filtering; their denominator differs from the weekday calibration cohort below.`;
  const facts = [
    ["Distinct operating vehicle IDs / year", supply.distinct_completed_vehicle_ids],
    ["Daily operating vehicle IDs · mean / peak", `${show(daily.mean, 1)} / ${daily.max}`],
    ["Completed request attempts", demand.status_counts.completed],
    ["Completed passengers", demand.completed_passengers],
    ["Completion / (completion + denial)", `${show(demand.completion_denial_proxy * 100, 2)}%`],
    ["Pickup lateness · mean / P90", `${show(wait.mean, 1)} / ${show(wait.p90, 1)} min`],
  ];
  $("observedFacts").replaceChildren(...facts.map(([label, value]) => {
    const item = document.createElement("div"), name = document.createElement("span"), number = document.createElement("strong");
    name.textContent = label; number.textContent = value; item.append(name, number); return item;
  }));
  $("observedWaitNote").textContent = `${wait.n} completed records. Arrival minus requested pickup (earliest/promised fallback), clipped at zero; ${data.pickup_lateness.early_pickups} early pickups. This is a waiting proxy, not measured passenger waiting. Operating vehicle IDs are those serving ≥1 completed trip on a source service day (${daily.n} days), not simultaneously available supply. This annual source summary precedes network mapping and six-seat weekday filtering.`;
  const maximum = Math.max(1, ...data.pickup_lateness.histogram.map((bin) => bin.count));
  $("observedWaitHistogram").replaceChildren(...data.pickup_lateness.histogram.map((bin) => {
    const row = document.createElement("div"), label = document.createElement("span"), meter = document.createElement("meter"), count = document.createElement("span");
    row.className = "observed-bin";
    label.textContent = `${bin.label} min`; meter.min = 0; meter.max = maximum; meter.value = bin.count;
    meter.setAttribute("aria-label", `${bin.label} minutes: ${bin.count} records`);
    count.textContent = `${bin.count} (${show(100 * bin.count / wait.n, 1)}%)`;
    row.append(label, meter, count); return row;
  }));
  tableInto("observedWeekdays", ["Weekday", "Observed days", "Completed requests/day · mean ± SD", "Operating vehicle IDs/day · mean ± SD"],
    data.weekdays.map((day) => [day.name, day.observed_days,
      `${show(day.completed_requests.mean, 1)} ± ${show(day.completed_requests.std, 1)}`,
      `${show(day.vehicles_with_completed_trips.mean, 1)} ± ${show(day.vehicles_with_completed_trips.std, 1)}`]));
  tableInto("observedOutcomes", ["Outcome", "Request attempts", "Fraction of all records"],
    Object.entries(demand.status_counts).map(([name, count]) => [name, count, `${show(100 * count / demand.unique_trip_records, 2)}%`]));
  tableInto("observedCancellations", ["Cancellation reason", "Records", "Before pickup", "At/after pickup", "Eligible proxy events"],
    data.cancel_types.map((row) => [row.reason, row.total, row.before_pickup || 0, row.after_pickup || 0, row.proxy_candidates || 0]));
  const fit = data.reneging;
  $("observedLegacyRenegingPanel").open = weekdayCalibrationData?.kind !== "weekday_effective_patience";
  $("observedRenegingNote").textContent = fit
    ? `${fit.identification} ${fit.selected.events} proxy events; ${fit.selected.family} fit. ${weekdayCalibrationData?.kind === "weekday_effective_patience" ? "This earlier cancellation-only proxy is separate from the weekday effective-patience calibration below." : "This model is not enabled in the simulation."} Probabilities assume a passenger remains unserved until the displayed time; they are not observed cancellation percentages.`
    : "No proxy fit is available. True abandonment is not established by cancellation counts alone.";
  tableInto("observedRenegingCurve", ["Wait", "Fitted leaving probability", "95% date-bootstrap interval", "Still observed at time"],
    (fit?.curve || []).filter((row) => [5, 15, 30, 60].includes(row.minutes)).map((row) => [
      `${row.minutes} min`, `${show(100 * row.fitted_probability, 2)}%`,
      row.lower_95 == null ? "—" : `${show(100 * row.lower_95, 2)}–${show(100 * row.upper_95, 2)}%`, row.at_risk]));
  $("observedLimits").replaceChildren(...[...data.limitations, ...(fit?.limits || []),
    ...(fit ? [fit.censoring_assumption, fit.bootstrap.meaning] : [])].map((text) => {
    const item = document.createElement("li"); item.textContent = text; return item;
  }));
}

function renderJourneys(journeys) {
  $("journeyPanel").hidden = !journeys;
  if (!journeys) return;
  $("journeyNote").textContent = journeys.available
    ? "Count each original passenger once, only after final dropoff. Incomplete journeys include waiting, riding, missed connections, and abandonment at this observation."
    : "Preview shows planned passenger journeys only; completed service and travel times require native simulation.";
  const facts = [
    ["Planned connections", journeys.planned_intermodal_requests],
    ["Completed connections", journeys.available ? journeys.completed_intermodal_requests : null],
    ["Direct fallbacks", journeys.direct_fallback_requests],
    ["Transfer-stop recoveries", journeys.recovery_requests],
    ["Incomplete requests", journeys.available ? journeys.incomplete_requests : null],
    ["Average journey time", !journeys.available || journeys.average_journey_time_seconds == null ? null : `${show(journeys.average_journey_time_seconds / 60, 1)} min`],
  ];
  $("journeyFacts").replaceChildren(...facts.map(([label, value]) => {
    const item = document.createElement("div"), name = document.createElement("span"), number = document.createElement("strong");
    name.textContent = label; number.textContent = value == null ? "—" : value; item.append(name, number); return item;
  }));
  $("recentJourneys").replaceChildren(...(journeys.recent_journeys || []).slice(-5).reverse().map((journey) => {
    const item = document.createElement("div"), label = document.createElement("span"); item.className = "recent-journey";
    label.textContent = `Journey ${journey.journey_id} · ${journey.passengers} passenger(s) · ${String(journey.stage).replaceAll("_", " ")}${journey.line_name ? ` · ${journey.line_name}` : ""}${journey.detour_ratio == null ? "" : ` · distance ratio ${show(journey.detour_ratio, 2)}`}`;
    item.append(label);
    if (journey.line_id && plan.lines.some((line) => line.id === journey.line_id)) {
      const button = document.createElement("button"); button.className = "compact quiet"; button.textContent = "Show bus line";
      button.onclick = () => { selectedLine = journey.line_id; refreshEditors(); setWorkspaceTab("network"); };
      item.append(button);
    }
    return item;
  }));
}

function renderBusSupply() {
  const supply = state?.baseline?.bus_supply;
  $("busSupplyPanel").hidden = !supply;
  if (!supply) return;
  const raw = supply.raw_observation_summary || {};
  const recovered = supply.mode === "recovered_schedule", recovery = supply.recovery || {};
  $("busSupplyTitle").textContent = recovered ? "Recovered transit schedules" : "Observed bus supply & map matching";
  $("busSupplyNote").textContent = recovered
    ? `Service clock: ${supply.timezone}. Stop schedules are recovered from GPS arrivals and departures; missing stops use flagged timing estimates. Native buses drive the roads instead of replaying GPS positions. Actual travel and fleet feasibility remain unvalidated.`
    : `Service clock: ${supply.timezone}. GPS positions are projected onto the map; supported stop arrivals are mapped to native boarding zones. Only a bounded GPS interval is interpolated. Inactive or unavailable bus positions are hidden. Fallback policy: ${supply.gap_policy}. Bus capacity is an assumed 40 seats; GPS does not establish occupancy or propulsion.`;
  const facts = recovered ? [["Source runs", recovery.source_runs], ["Recovered timetables", recovery.recovered_runs],
    ["Excluded runs", recovery.excluded_runs], ["Modeled buses", recovery.modeled_bus_count]] : [["Observed vehicle IDs · full file", raw.observed_vehicle_count],
    ["GPS vehicles in this window", supply.gps_vehicle_count], ["GPS service segments", supply.gps_runs],
    ["Published fallback trips", supply.timetable_fallback_runs], ["Modeled fallback resources", supply.timetable_vehicle_count]];
  $("busSupplyFacts").replaceChildren(...facts.map(([label, value]) => {
    const node = document.createElement("div"), strong = document.createElement("strong"), text = document.createElement("span");
    strong.textContent = show(value); text.textContent = label; node.append(strong, text); return node;
  }));
  tableInto("busSupplyDays", ["Date", "GPS coverage", "Observed IDs", "Retained GPS points", "Published fallback trips"],
    (supply.daily || []).map((day) => [day.date, day.coverage_status.replaceAll("_", " "),
      day.observed_vehicle_count ?? "Unavailable", day.retained_gps_points ?? "Unavailable", day.timetable_fallback_runs]));
}

function canonicalValue(value) {
  if (Array.isArray(value)) return value.map(canonicalValue);
  if (value && typeof value === "object") return Object.fromEntries(Object.keys(value).sort().map((key) => [key, canonicalValue(value[key])]));
  return value;
}

function mileageMatchesComparison(data, comparison) {
  const identity = data?.comparison_identity;
  if (!identity || !comparison || !identity.created_at_utc || !identity.original_demand_sha256) return false;
  return ["created_at_utc", "common_settings", "strategies", "source_hashes", "original_demand_sha256"].every((key) =>
    identity[key] != null && JSON.stringify(canonicalValue(identity[key])) === JSON.stringify(canonicalValue(comparison[key])));
}

function renderMileageAudit(data) {
  mileageAuditData = data;
  if (!["verified", "verified_with_unclassified"].includes(data?.status) ||
      !Array.isArray(data.scenarios?.baseline?.categories) || !Array.isArray(data.scenarios?.intermodal?.categories)) {
    $("mileageAuditPanel").hidden = true; return;
  }
  $("mileageAuditPanel").hidden = false;
  const matched = mileageMatchesComparison(data, comparisonData);
  const note = matched ? "Mileage audit for this recorded comparison."
    : data.comparison_identity ? `Mileage audit for a separate recorded comparison (${data.comparison_identity.common_settings?.service_date || "date unavailable"}); it does not match the comparison currently displayed.`
    : "Historical mileage audit with the earlier simulated timetable, before GPS replay; this artifact has no identity link to the displayed comparison.";
  const scenarios = [data.scenarios.baseline, data.scenarios.intermodal];
  const complete = data.status === "verified" && scenarios.every((item) => item.reconciliation?.complete !== false);
  const cruising = complete && scenarios.every((item) => item.no_cruising_observed === true)
    ? " Vacant cruising was zero in both reconciled runs."
    : scenarios.every((item) => item.no_cruising_logged === true)
      ? " No cruising appears in the available logs; unclassified mileage prevents a whole-run zero claim." : "";
  const residual = data.status === "verified_with_unclassified"
    ? " Some fleet-counter mileage is unclassified because the available trip logs do not fully explain it." : "";
  $("mileageAuditNote").textContent = note + cruising + residual + " " + (data.limitations || []).join(" ");
  const baseline = data.scenarios.baseline.categories, intermodal = data.scenarios.intermodal.categories;
  const keys = [...new Set([...baseline, ...intermodal].map((row) => row.key))];
  tableInto("mileageAuditTable", ["Mileage category", "Door-to-door (mi)", "Connecting service (mi)"],
    keys.map((key) => { const before = baseline.find((row) => row.key === key), after = intermodal.find((row) => row.key === key);
      return [before?.label || after?.label || key, show(before?.distance_miles, 2), show(after?.distance_miles, 2)]; }));
}

function formatFeederRatio(value) {
  return Number.isInteger(value) ? value.toFixed(1) : String(value);
}

function recordedFeederRatio(data) {
  const explicit = data.strategies?.intermodal?.feeder_distance_ratio_limit
    ?? data.connection_policy?.feeder_distance_ratio_limit;
  if (explicit != null) {
    if (typeof explicit !== "number" || !Number.isFinite(explicit) || explicit < 0 || explicit > 1)
      throw Error("Recorded feeder distance ratio must be a number from 0 to 1.");
    return explicit;
  }
  // This legacy strict-saving policy used alpha=1. Never apply a new UI default
  // to historical outcomes or infer an alpha for pre-policy results.
  return data.connection_policy?.requires_microtransit_mileage_reduction === true ? 1 : null;
}

function recordedConnectionSettings(data) {
  const settings = {...data.connection_policy, ...data.strategies?.intermodal};
  const selection = connectionSelection(settings, true), wait = settings.max_bus_wait_seconds;
  if (!["distance_only", "timetable_feasible"].includes(selection))
    throw Error("Recorded connection selection policy is unsupported.");
  if (wait != null && (!Number.isFinite(wait) || wait < 1 || wait > 86400))
    throw Error("Recorded bus-wait limit must be null or from 1 to 86400 seconds.");
  const fleet = feederFleetPolicy(settings);
  if (!["shared", "reactive_bus_stop"].includes(fleet))
    throw Error("Recorded feeder fleet policy is unsupported.");
  const reuseRadius = settings.feeder_reuse_radius_miles ?? null;
  if (reuseRadius !== null && (!Number.isFinite(reuseRadius) || reuseRadius < 0 || reuseRadius > 100))
    throw Error("Recorded feeder reuse radius must be null or a number from 0 to 100 miles.");
  return {selection, wait, fleet, reuseRadius};
}

function renderComparison(data) {
  if (data?.status === "unavailable") {
    if (!comparisonData) $("comparisonStatus").textContent = data.message || "No saved paired comparison is available. Run the paired experiment or open its comparison.json.";
    else $("comparisonStatus").textContent = "No newer saved comparison is available. Showing the previously loaded comparison with its recorded period and settings below.";
    return;
  }
  if (data?.kind !== "transit_paired_comparison" || data.status !== "completed_native_comparison" ||
      !data.common_settings || !Array.isArray(data.metrics) || !data.metrics.length || data.metrics.length > 50 ||
      data.strategies?.baseline?.mode !== "door_to_door" || data.strategies?.intermodal?.mode !== "intermodal" ||
      !data.outcomes?.baseline || !data.outcomes?.intermodal ||
      !Number.isFinite(data.common_settings.duration_seconds) || data.common_settings.duration_seconds <= 0 ||
      data.metrics.some((row) => typeof row.label !== "string" || typeof row.unit !== "string" ||
        [row.baseline, row.intermodal, row.difference, row.percent_change].some((value) => value != null && !Number.isFinite(value))))
    throw Error("Open a completed native transit_paired_comparison JSON produced by the paired experiment runner.");
  const feederRatio = recordedFeederRatio(data);
  const connection = recordedConnectionSettings(data);
  comparisonData = data;
  const settings = data.common_settings, strategy = data.strategies.intermodal;
  const durationDays = settings.duration_seconds / 86400;
  const periodLabel = settings.duration_seconds >= 604800 ? "week-length or longer" : durationDays >= 1 ? `${show(durationDays, 2)}-day study window` : "short study window";
  $("comparisonStatus").textContent = `Recorded paired simulation · ${periodLabel}. The settings below describe these saved runs. Differences are connecting service minus door-to-door. Missing results remain unavailable.`;
  if (typeof data.interpretation === "string") $("comparisonStatus").textContent += ` ${data.interpretation}`;
  const historicalSupply = (settings.bus_supply_mode || "gtfs_native") !== (state?.bus_supply_mode || "gtfs_native");
  $("comparisonTitle").textContent = historicalSupply ? "Historical comparison: door-to-door vs connecting service" : "Door-to-door vs connecting service";
  if (historicalSupply)
    $("comparisonStatus").textContent = "This saved comparison uses a different bus-supply mode. Rerun the paired experiment to measure the currently selected service. " + $("comparisonStatus").textContent;
  if (state?.service_strategy && (connection.selection !== connectionSelection(state.service_strategy) ||
      connection.wait !== state.service_strategy.max_bus_wait_seconds ||
      connection.fleet !== feederFleetPolicy(state.service_strategy)))
    $("comparisonStatus").textContent += " The recorded connection-selection, bus-wait or feeder-fleet policy differs from the current scenario; these saved results do not evaluate the current policy.";
  if (connection.fleet === "reactive_bus_stop" && feederFleetPolicy(state?.service_strategy) === "reactive_bus_stop" &&
      connection.reuseRadius !== (state?.service_strategy?.feeder_reuse_radius_miles ?? null))
    $("comparisonStatus").textContent += " The recorded feeder reuse radius differs from the current scenario; these saved results do not evaluate the current reuse limit.";
  $("comparisonSettings").textContent = `Period: ${settings.service_date} ${settings.start_time}; ${show(settings.duration_seconds / 3600, 2)} hours. ${connection.fleet === "reactive_bus_stop" ? "Initial direct/fallback fleet" : "Microtransit fleet"}: ${show(settings.taxi_count)} × ${settings.microtransit_capacity ?? 6} seats. Simulation seed ${settings.simulation_seed}; demand seed ${settings.demand_seed}; demand multiplier ${show(settings.demand_multiplier, 2)}. Maximum planned distance ratio ${show(strategy.detour_ratio_limit, 2)}; transfer buffer ${show(strategy.transfer_buffer_seconds)} s.`;
  $("comparisonSettings").textContent += connection.fleet === "reactive_bus_stop"
    ? " Recorded connecting feeder fleet: reuse a separate six-seat feeder pool; create a taxi from the closest bus stop only when no available feeder meets the recorded reuse rule, then park it after dropoff for later feeder requests. The initial pool serves direct trips and direct fallbacks. Total vehicle supply is not fixed to the initial fleet."
    : " Recorded connecting feeder fleet: shared initial fleet, with no per-leg taxi creation.";
  if (connection.fleet === "reactive_bus_stop") $("comparisonSettings").textContent += connection.reuseRadius === null
    ? " Recorded feeder reuse radius: unlimited (legacy policy)."
    : ` Recorded feeder reuse radius: ${show(connection.reuseRadius, 3)} miles from pickup, measured in projected map distance.`;
  $("comparisonSettings").textContent += connection.selection === "distance_only"
    ? " Recorded selection: distance only, without initial departure-time screening or an earlier-departure tie-break."
    : " Recorded selection: timetable-feasible (legacy policy, with departure-time screening).";
  $("comparisonSettings").textContent += connection.wait === null
    ? settings.patience_policy?.family
      ? " Recorded bus wait: no separate bus-stage timeout; shared original-journey patience still applies. Wait for the next qualifying same-line/stop-pair bus, subject to available service and the study horizon."
      : " Recorded bus wait: no timeout; next qualifying same-line/stop-pair bus, subject to available service and the study horizon."
    : connection.wait === undefined ? " Recorded bus-wait limit: unavailable."
      : ` Recorded maximum bus wait: ${show(connection.wait)} s.`;
  const reduction = data.connection_policy?.requires_microtransit_mileage_reduction;
  $("comparisonSettings").textContent += feederRatio != null
    ? ` Feeder distance ratio α = ${formatFeederRatio(feederRatio)}: first-mile + last-mile microtransit distance < ${formatFeederRatio(feederRatio)} × direct microtransit distance; fixed bus mileage is excluded from this saving.`
      + (feederRatio === 0 ? " α = 0 permits no bus connections." : "")
    : reduction === false ? " Connection rule: no microtransit-distance reduction requirement."
      : " Feeder distance ratio α was not recorded in this historical result.";
  $("comparisonSettings").textContent += ` Bus supply: ${settings.bus_supply_mode || "gtfs_native"}; GPS gap policy: ${settings.gps_gap_policy || "not_applicable"}; timezone: ${settings.service_timezone || "America/Chicago"}.`;
  const value = (number, unit) => number == null ? "—" : `${show(number, 3)}${unit ? ` ${unit}` : ""}`;
  tableInto("comparisonMetrics", ["Metric", "Door-to-door", "Connecting service", "Difference", "Relative change"],
    data.metrics.map((row) => [row.label, value(row.baseline, row.unit), value(row.intermodal, row.unit),
      value(row.difference, row.difference_unit || row.unit), value(row.percent_change, "%")]));
  const outcomeFields = [
    ["Original requests", "generated_requests"], ["Original passengers", "generated_passengers"],
    ["Completed journeys", "completed_requests"], ["Planned connections", "planned_intermodal_requests"],
    ["Completed connections", "completed_intermodal_requests"], ["Direct fallbacks", "direct_fallback_requests"],
    ["Transfer-stop recoveries", "recovery_requests"], ["Abandoned requests", "abandoned_requests"],
    ["Incomplete at horizon", "incomplete_requests"], ["Wall time (seconds)", "wall_seconds"],
  ];
  tableInto("comparisonOutcomes", ["Journey outcome", "Door-to-door", "Connecting service"],
    outcomeFields.map(([label, key]) => [label, show(data.outcomes.baseline[key], 2), show(data.outcomes.intermodal[key], 2)]));
  $("comparisonLimits").replaceChildren(...[
    ...(Array.isArray(data.findings) ? data.findings : []),
    data.definitions?.vehicle_scope, data.definitions?.passenger_scope, data.definitions?.waiting,
    data.definitions?.detour, data.definitions?.microtransit_mileage_reduction, data.definitions?.horizon, ...(data.limitations || []),
  ].filter(Boolean).map((text) => { const li = document.createElement("li"); li.textContent = text; return li; }));
  if (mileageAuditData) renderMileageAudit(mileageAuditData);
}

$("loadComparison").onclick = () => action(async () => {
  const [comparison, mileage] = await Promise.all([api("/api/comparison"), api("/api/mileage_audit")]);
  renderComparison(comparison); renderMileageAudit(mileage);
});
$("comparisonFile").onchange = (event) => action(async () => {
  const file = event.target.files[0]; if (!file) return;
  const data = JSON.parse(await file.text()); renderComparison(data); event.target.value = "";
  notice("Paired comparison loaded. The period and settings above belong to those recorded runs.");
});

async function inspectSite(x, y, roadId) {
  await savePlan();
  state = await api("/api/stop_site", {stop_id: selectedStop, x, y, road_id: roadId});
  renderState();
  notice("Candidate inspected. Compare the evidence below the map, then use a candidate to update the plan.");
  if (hasCarlaView()) { setWorkspaceTab("carla"); await refreshCarlaPreview(); }
}

$("inspectSite").onclick = () => action(() => inspectSite(Number($("stopX").value), Number($("stopY").value), $("stopRoad").value.trim()));
$("candidateMode").onchange = () => { if ($("candidateMode").checked) $("addMode").checked = false; };
$("addMode").onchange = () => { if ($("addMode").checked) $("candidateMode").checked = false; };

function renderCandidates() {
  const candidates = state.stop_selection?.candidates || [];
  if (!candidates.length) { $("siteCandidates").textContent = "No candidate inspected yet. Select a stop and choose a proposed location."; return; }
  $("siteCandidates").replaceChildren(...candidates.map((candidate) => {
    const card = document.createElement("article"), title = document.createElement("h3"), location = document.createElement("p");
    title.textContent = `${candidate.name} · ${candidate.stop_name}`;
    location.textContent = `Baseline road ${candidate.baseline.road_id} → candidate road ${candidate.candidate.road_id}. Relocation ${show(candidate.metrics.relocation_m, 1)} m; snap ${show(candidate.metrics.road_snap_m, 1)} m.`;
    card.append(title, location);
    for (const [key, label] of [["road_end_distance_m", "Distance to road end"], ["nearest_stop_m", "Nearest other stop"]]) {
      const p = document.createElement("p"); p.textContent = `${label}: ${show(candidate.baseline_metrics?.[key], 1)} → ${show(candidate.metrics[key], 1)} m`; card.append(p);
    }
    for (const check of candidate.checks) { const p = document.createElement("p"); p.textContent = `${check.status.toUpperCase()} · ${check.label}: ${check.detail}`; card.append(p); }
    if (candidate.visualization) { const p = document.createElement("p"); p.textContent = `CARLA: ${readable(candidate.visualization)}`; card.append(p); }
    const inspect = document.createElement("button"); inspect.textContent = "View candidate";
    inspect.disabled = busy || state.deployment_started;
    inspect.onclick = () => action(async () => { selectedStop = candidate.stop_id; await inspectSite(candidate.candidate.x, candidate.candidate.y, candidate.candidate.road_id); });
    const use = document.createElement("button"); use.textContent = "Use this location"; use.className = "primary";
    use.disabled = busy || state.deployment_started || !candidate.eligible;
    use.onclick = () => action(async () => {
      const stop = plan.stops.find((item) => item.id === candidate.stop_id);
      if (!stop) throw Error("This stop no longer exists in the plan.");
      const original = JSON.parse(JSON.stringify(plan));
      Object.assign(stop, candidate.candidate); clearReferencePaths(stop.id); dirty = true;
      try { await savePlan(); } catch (error) { plan = original; throw error; }
      plan = {stops: state.stops, lines: state.lines};
      selectedStop = stop.id; refreshEditors(); renderState(); setWorkspaceTab("network");
      notice("Candidate applied to the draft route. Apply the plan to run this location, and export the experiment to compare service outcomes.");
    });
    card.append(inspect, use); return card;
  }));
}

// Keep unavailable metrics distinct from zero. Unicode escapes preserve the
// intended punctuation even when an editor uses a different source encoding.
const show = (value, digits = 0) =>
  value === null || value === undefined
    ? "\u2014"
    : Number(value).toLocaleString(undefined, {
        maximumFractionDigits: digits,
      });

// Paint a server snapshot into labels, metrics, selectors, and both canvases.
// Passenger outcomes and score history are calculated by the Python backend.
function renderState({progressOnly = false} = {}) {
  if (!progressOnly) renderApplication();
  $("carlaTab").hidden = !hasCarlaView();
  $("city").textContent = state.city;
  document.title = `${state.city} Transit Studio \u00b7 METS-R`;
  $("mode").textContent =
    state.mode === "preview"
      ? "PREVIEW \u00b7 no service simulation"
      : "LIVE \u00b7 METS-R SIM";
  const time = Math.floor(state.seconds || 0);
  $("clock").textContent = state.at_horizon ? "Period complete" : state.baseline?.service_date
    ? `Day ${Math.floor(time / 86400) + 1} · ${serviceClock(time).slice(11, 19)}`
    : `${String(Math.floor(time / 60)).padStart(2, "0")}:${String(time % 60).padStart(2, "0")}`;
  $("clockLabel").textContent = state.baseline?.service_date ? `${serviceClock(time).slice(0, 10)} · local service time` : "simulation time";
  $("periodProgress").textContent = state.simulation_horizon_seconds
    ? state.at_horizon ? "Period complete. Export the results; unfinished passengers are not counted as completed."
      : `${show(state.seconds / 3600, 2)} of ${show(state.simulation_horizon_seconds / 3600, 2)} hours elapsed. Run to period end stops automatically.` : "";
  $("networkLabel").textContent = state.network_label;
  const d = state.demand;
  const totals = d.mode === "uniform" ? uniformDemandTotals(d, state) : null;
  $("demandLabel").textContent = totals
    ? `Active: ${totals.sampled ? "expected " : ""}${demandRate(totals.requests)} requests and ${demandRate(totals.passengers)} passengers every ${totals.interval}s.` +
      (totals.sampled ? ` Seed ${totals.seed}.` : "")
    : state.demand_model
      ? `Active experiment: ${show(state.demand_model.generated_requests ?? d.events?.length ?? 0)} generated microtransit requests${state.demand_model.generated_passengers == null ? "" : ` / ${show(state.demand_model.generated_passengers)} passengers`}. Seed ${state.demand_model.seed}.`
      : `Active scenario: ${show(d.events?.length || 0)} demand events.`;
  const m = state.metrics || {};
  if (totals && state.demand_started) {
    // Count processed intervals on the server: sampled requests cannot tell us
    // how many batches ran, and an entire low-demand batch can produce zero.
    const batches = state.demand_batches || 0;
    $("demandLabel").textContent += totals.sampled
      ? ` ${show(batches)} batches; sampled ${show(m.generated_requests || 0)} requests / ${show(m.generated_passengers || 0)} passengers.`
      : ` ${show(batches)} batches \u00d7 ${show(totals.requests)} = ${show(m.generated_requests || 0)} requests generated.`;
  }
  $("generatedRequests").textContent = show(m.generated_requests || 0);
  $("generated").textContent = show(m.generated_passengers || 0);
  const measured = state.mode === "live" ? m : {};
  const journeys = state.mode === "live" && state.journeys?.available ? state.journeys : null;
  const passengerMetrics = journeys || measured;
  $("vehicleMileage").textContent = show(measured.total_vehicle_mileage_miles, 2);
  $("completed").textContent = show(passengerMetrics.served_passengers);
  $("score").textContent =
    passengerMetrics.service_rate_percent == null ? "\u2014" : `${show(passengerMetrics.service_rate_percent, 1)}%`;
  $("wait").textContent = show(passengerMetrics.average_waiting_time_seconds == null ? null : passengerMetrics.average_waiting_time_seconds / 60, 2);
  $("waitDefinition").textContent = journeys ? "all waits per completed journey · minutes" : "minutes from request to pickup";
  $("deadheadMileage").textContent = show(measured.total_deadhead_mileage_miles, 2);
  $("vacantTime").textContent = show(measured.total_vacant_time_seconds == null ? null : measured.total_vacant_time_seconds / 3600, 2);
  $("totalEnergy").textContent = show(measured.total_energy_kwh, 2);
  const taxis = state.taxis?.taxis || [];
  const mappedTaxis = taxis.filter(
    (taxi) => Number.isFinite(taxi.x) && Number.isFinite(taxi.y),
  ).length;
  const availableTaxis = Object.values(
    state.taxis?.availableTaxiSummary || {},
  ).reduce((sum, count) => sum + count, 0);
  const fleet = state.microtransit?.fleet_summary ?? state.microtransit ?? {};
  const ownedTaxiCount = fleet.total_registered_vehicle_count ?? state.microtransit?.fleet_size ?? 0;
  $("fleetSummary").textContent =
    state.mode === "preview"
      ? "Preview: vehicles appear when connected to a live simulator."
      : `${taxis.length} observed taxis (${mappedTaxis} mapped) \u00b7 ` +
        `${availableTaxis} available \u00b7 ${taxis.filter((taxi) => taxi.state === 6).length} picking up \u00b7 ` +
        `${taxis.filter((taxi) => taxi.state === 1).length} carrying passengers. ` +
        `Experiment microtransit vehicles registered: ${show(ownedTaxiCount)} (${state.microtransit_capacity ?? 6} seats each).`;
  $("fleetLifecycleSummary").textContent = state.mode !== "preview" && Number.isFinite(fleet.created_vehicle_count)
    ? `Initial pool: ${show(fleet.initial_pool_size)} · Reactive feeder taxis created: ${show(fleet.created_vehicle_count)} · Active vehicles: ${show(fleet.active_vehicle_count)} · Peak active vehicles: ${show(fleet.peak_active_vehicle_count)} · Retired vehicles: ${show(fleet.retired_vehicle_count)}. Active and peak counts include the initial pool; created counts include only additional reactive taxis.` : "";
  if (state.mode === "live") {
    if (state.bus_supply_mode === "observed_replay") {
      const visible = (state.buses || []).filter((bus) => bus.observedService?.positionAvailable);
      $("fleetSummary").textContent += ` Visible buses: ${visible.filter((bus) => bus.observedService.sourceKind === "gps").length} GPS replay, ${visible.filter((bus) => bus.observedService.sourceKind === "timetable").length} timetable fallback. Off-service positions are hidden.`;
    }
    $("fleetSummary").textContent += ` Map positions use completed simulator snapshots (configured cadence: ${show(state.refresh_interval_seconds ?? 30)} simulation seconds).`;
    if (!(m.generated_requests > 0))
      $("fleetSummary").textContent += " Demand starts at sampled trip times; vehicles may wait through the initial overnight period.";
  }
  $("metricNote").textContent =
    state.mode === "preview"
      ? "Preview counts demand only. Microtransit service, movement and energy measurements require a live simulation."
      : "Measurements cover only microtransit vehicles created for this experiment; other native taxis and fixed-route buses are excluded. Served passengers have reached dropoff. Wait is the passenger-weighted request-to-pickup time for passengers picked up so far. Vacant time includes all intervals without passengers, including parking, pickup travel and charging. A dash means the measurement is unavailable.";
  if (journeys) $("metricNote").textContent = "Vehicle mileage, deadhead mileage, vacant time and energy cover the experiment's microtransit fleet; fixed-route buses are excluded from vehicle costs. Served passengers reach their final destination and transfer legs are not counted again. Average wait sums all waits for completed journeys, including transfer buffers and controller delay. Journey time includes every leg and transfer. A dash means the measurement is unavailable.";
  renderJourneys(state.journeys);
  const speed = state.performance?.snapshot;
  $("simulationSpeed").textContent = speed?.simulation_seconds_per_wall_second != null
    ? `Last advance: ${show(speed.simulated_seconds)} simulation seconds in ${show(speed.advance_wall_seconds, 2)} wall seconds · ${show(speed.simulation_seconds_per_wall_second, 1)}× real time.` : "";
  $("vehicle").replaceChildren(
    option("", "Network overview"),
    ...(state.buses || []).map((b) =>
      option(b.busId, `Bus ${b.observedService?.sourceVehicleId ?? b.busId} \u00b7 ${b.observedService ? b.observedService.active ? b.observedService.sourceKind : "off service" : b.routeName || "idle"}`),
    ),
  );
  $("vehicle").value = state.selected_vehicle ?? "";
  if (state.visualization) {
    const v = state.visualization;
    $("visualizer").textContent = v.status || v.mode || "CARLA visualization";
    $("visualizerDetail").textContent = Object.entries(v)
      .filter(([k]) => !["status", "mode"].includes(k))
      .map(
        ([k, value]) =>
          `${k.replaceAll("_", " ")}: ${typeof value === "object" ? JSON.stringify(value) : value}`,
      )
      .join(" \u00b7 ");
  }
  // Adopt live stop counts while preserving any pending local plan edits.
  if (state.deployed && !dirty) {
    plan.stops = state.stops;
    plan.lines = state.lines;
  }
  if (state.deployment_started)
    $("runHint").textContent = state.deployed
      ? "Plan applied. Pause stops after the current advance finishes. Restart with a fresh simulator to compare a new plan."
      : "Plan application stopped after a simulator error. Restart with a fresh simulator before retrying.";
  renderControls();
  if (!progressOnly) renderDemandEstimate();
  if (!progressOnly) void refreshServiceZones();
  draw();
  drawChart();
}

// Map coordinates and viewport -----------------------------------------------
// Network/stop coordinates use projected SUMO meters with netOffset removed.
// Canvas positions use CSS pixels with Y pointing down; these transforms invert
// that axis and apply the viewport center and zoom in opposite directions.
function screen(point) {
  return [
    (point[0] - view.x) * view.scale + canvas.clientWidth / 2,
    canvas.clientHeight / 2 - (point[1] - view.y) * view.scale,
  ];
}

function world(x, y) {
  return [
    (x - canvas.clientWidth / 2) / view.scale + view.x,
    (canvas.clientHeight / 2 - y) / view.scale + view.y,
  ];
}

// Scale the backing buffer for sharp output while drawing in CSS pixel units.
function resizeCanvas(element) {
  const dpr = window.devicePixelRatio || 1;
  element.width = Math.round(element.clientWidth * dpr);
  element.height = Math.round(element.clientHeight * dpr);
  element.getContext("2d").setTransform(dpr, 0, 0, dpr, 0, 0);
}

// Fit all network geometry, leaving padding around the road bounds.
function fit() {
  const points = roads.flatMap((r) => r.shape);
  if (!points.length) return;
  let minX = Infinity,
    minY = Infinity,
    maxX = -Infinity,
    maxY = -Infinity;
  for (const [x, y] of points) {
    minX = Math.min(x, minX);
    maxX = Math.max(x, maxX);
    minY = Math.min(y, minY);
    maxY = Math.max(y, maxY);
  }
  view = {
    x: (minX + maxX) / 2,
    y: (minY + maxY) / 2,
    scale: Math.min(
      (canvas.clientWidth - 90) / Math.max(1, maxX - minX),
      (canvas.clientHeight - 100) / Math.max(1, maxY - minY),
    ),
  };
  draw();
}

// Focus on planned stops; a minimum span avoids excessive zoom for close stops.
function fitStops() {
  const visibleStops = plan.stops.filter((stop) => stop.kind !== "paratransit");
  if (!visibleStops.length) {
    fit();
    return;
  }
  const xs = visibleStops.map((s) => s.x),
    ys = visibleStops.map((s) => s.y);
  view = {
    x: (Math.min(...xs) + Math.max(...xs)) / 2,
    y: (Math.min(...ys) + Math.max(...ys)) / 2,
    scale: Math.min(
      (canvas.clientWidth - 140) /
        Math.max(300, Math.max(...xs) - Math.min(...xs)),
      (canvas.clientHeight - 150) /
        Math.max(300, Math.max(...ys) - Math.min(...ys)),
    ),
  };
  draw();
}

// Network map renderer -------------------------------------------------------
function serviceZoneSignature() {
  return JSON.stringify((state?.stops || plan?.stops || [])
    .filter((stop) => stop.kind === "paratransit")
    .map((stop) => [stop.id, stop.x, stop.y]).sort((a, b) => String(a[0]).localeCompare(String(b[0]))));
}

function showServiceZoneStatus() {
  const enabled = Boolean($("showServiceZones").checked);
  $("serviceZonesNote").hidden = !enabled;
  $("serviceZonesLegend").hidden = !enabled || !serviceZoneData?.cells?.length;
  if (enabled && serviceZoneData) $("serviceZonesNote").textContent = serviceZoneData.cells.length
    ? `${serviceZoneData.cells.length} conceptual demand catchments: straight-line distance, not road-travel or administrative boundaries.`
    : "No microtransit demand-zone centers are available for this scenario.";
}

// Fetch only when visible and the applied demand centers change. Simulation
// progress, pan/zoom, and repeat toggles reuse the immutable display polygons.
async function refreshServiceZones() {
  showServiceZoneStatus();
  if (!$("showServiceZones").checked) return;
  const key = serviceZoneSignature();
  if (key === serviceZoneKey || key === serviceZoneErrorKey) return;
  if (serviceZonePending?.key === key) return serviceZonePending.promise;
  const request = ++serviceZoneRequest;
  serviceZoneData = null;
  $("serviceZonesLegend").hidden = true;
  $("serviceZonesNote").textContent = "Loading demand catchments…";
  const promise = (async () => {
    try {
      const data = await api("/api/service_zones");
      if (request !== serviceZoneRequest || key !== serviceZoneSignature()) return;
      if (data.kind !== "microtransit_service_zones" || !Array.isArray(data.cells)) throw Error("Invalid service-zone response");
      serviceZoneData = data; serviceZoneKey = key; serviceZoneErrorKey = null;
    } catch (error) {
      if (request !== serviceZoneRequest) return;
      serviceZoneErrorKey = key;
      $("serviceZonesNote").textContent = `Demand catchments unavailable: ${error.message}`;
    } finally {
      if (request === serviceZoneRequest) {
        serviceZonePending = null;
        showServiceZoneStatus(); draw();
      }
    }
  })();
  serviceZonePending = {key, promise};
  return promise;
}

$("showServiceZones").onchange = async () => {
  serviceZoneErrorKey = null;
  await refreshServiceZones(); draw();
};

function drawServiceZones(west, south, east, north) {
  if (!$("showServiceZones").checked || !serviceZoneData) return;
  ctx.setLineDash([]);
  ctx.lineWidth = 0.75;
  ctx.strokeStyle = "rgba(66, 121, 105, 0.32)";
  ctx.fillStyle = "rgba(104, 167, 146, 0.075)";
  for (const cell of serviceZoneData.cells) {
    const bounds = cell.bounds;
    if (bounds && (bounds[2] < west || bounds[0] > east || bounds[3] < south || bounds[1] > north)) continue;
    ctx.beginPath();
    cell.polygon.forEach((point, index) => {
      const projected = screen(point);
      index ? ctx.lineTo(...projected) : ctx.moveTo(...projected);
    });
    ctx.closePath(); ctx.fill(); ctx.stroke();
  }
}

let demandGridCache = null;
function currentDemandGrid() {
  const mode = $("demandGridMode").value;
  if (!["pickup", "dropoff"].includes(mode)) return null;
  const events = state?.demand?.events || [], stops = plan?.stops || [];
  const size = Number($("demandGridSize").value) || 1000;
  if (!demandGridCache || demandGridCache.events !== events || demandGridCache.stops !== stops || demandGridCache.size !== size) {
    demandGridCache = {events, stops, size, grid: TransitDemandGrid.aggregate(events, stops, size)};
  }
  return demandGridCache.grid;
}

function drawDemandGrid(viewport) {
  const grid = currentDemandGrid(), mode = $("demandGridMode").value;
  $("demandGridNote").hidden = !grid;
  $("demandGridLegend").hidden = !grid;
  if (!grid) return;
  const name = mode === "pickup" ? "Pickup" : "Dropoff";
  const missing = grid.missing[mode];
  $("demandGridNote").textContent = `${name} cell share of ${grid.totalPassengers.toLocaleString()} original requested passengers across the selected simulation period (${grid.requests.toLocaleString()} requests). Includes unserved demand; transfer legs are excluded. Same scale for pickup and dropoff.${missing ? ` ${missing} passengers have no mapped ${mode} coordinate.` : ""} Hover a cell for its share; zoom for labels.`;
  $("demandGridScale").textContent = `0–${TransitDemandGrid.label(grid.maxPercentage)} per cell`;
  TransitDemandGrid.draw(ctx, grid, mode, screen, viewport);
}

$("demandGridMode").onchange = () => draw();
$("demandGridSize").onchange = () => draw();

// Use the same set for markers, labels and pointer selection: invisible stops
// must not intercept clicks. An empty custom plan remains editable.
function visibleMapStops() {
  const line = plan.lines.find((item) => item.id === selectedLine);
  const ids = new Set(line?.stops || []);
  return plan.stops.filter((stop) => stop.kind !== "paratransit" &&
    (!plan.lines.length || ids.has(stop.id)));
}

// Draw the selected route last, above roads, other routes, markers and labels.
// Rendering uses in-memory geometry/state and makes no simulator requests.
function draw() {
  if (!plan || $("networkPanel").hidden) return;
  resizeCanvas(canvas);
  ctx.clearRect(0, 0, canvas.clientWidth, canvas.clientHeight);
  const cornerA = world(0, 0), cornerB = world(canvas.clientWidth, canvas.clientHeight);
  const west = Math.min(cornerA[0], cornerB[0]), east = Math.max(cornerA[0], cornerB[0]);
  const south = Math.min(cornerA[1], cornerB[1]), north = Math.max(cornerA[1], cornerB[1]);
  drawServiceZones(west, south, east, north);
  drawDemandGrid([west, south, east, north]);
  ctx.strokeStyle = "#bacbd0";
  ctx.lineWidth = 1;
  ctx.beginPath();
  for (const road of roads) {
    if (!road.bounds) {
      const xs = road.shape.map((point) => point[0]), ys = road.shape.map((point) => point[1]);
      road.bounds = [Math.min(...xs), Math.min(...ys), Math.max(...xs), Math.max(...ys)];
    }
    if (road.bounds[2] < west || road.bounds[0] > east || road.bounds[3] < south || road.bounds[1] > north) continue;
    road.shape.forEach((p, i) => {
      const q = screen(p);
      i ? ctx.lineTo(...q) : ctx.moveTo(...q);
    });
  }
  ctx.stroke();
  // Solid segments show imported reference links. Start a new subpath for each
  // road: the source links are not a continuous, directed driving itinerary.
  // Dashed lines show edited stop sequences. METS-R calculates driven paths.
  const stopsById = new Map(plan.stops.map((stop) => [stop.id, stop]));
  const drawRoute = (line) => {
    const stops = line.stops
      .map((id) => stopsById.get(id))
      .filter(Boolean);
    ctx.strokeStyle = line.id === selectedLine ? selectedRouteColor : "#78939a";
    ctx.lineWidth = line.id === selectedLine ? 5 : 2;
    const referenceRoads = Array.isArray(line.route_links)
      ? line.route_links.map((id) => roadIndex.get(id)).filter(Boolean)
      : [];
    const geometry = Array.isArray(line.geometry) ? line.geometry : [];
    ctx.setLineDash(referenceRoads.length || geometry.length ? [] : [8, 5]);
    ctx.beginPath();
    if (geometry.length) {
      geometry.forEach((point, i) => { const p = screen(point); i ? ctx.lineTo(...p) : ctx.moveTo(...p); });
    } else if (referenceRoads.length) {
      referenceRoads.forEach((road) => {
        road.shape.forEach((point, i) => {
          const p = screen(point);
          i ? ctx.lineTo(...p) : ctx.moveTo(...p);
        });
      });
    } else {
      stops.forEach((s, i) => {
        const p = screen([s.x, s.y]);
        i ? ctx.lineTo(...p) : ctx.moveTo(...p);
      });
    }
    ctx.stroke();
    ctx.setLineDash([]);
  };
  plan.lines.filter((line) => line.id !== selectedLine && line.display_representative !== false).forEach(drawRoute);
  for (const stop of visibleMapStops()) {
    const [x, y] = screen([stop.x, stop.y]);
    ctx.beginPath();
    ctx.arc(x, y, selectedStop === stop.id ? 8 : 6, 0, Math.PI * 2);
    ctx.fillStyle = "white";
    ctx.fill();
    ctx.lineWidth = 3;
    ctx.strokeStyle = selectedStop === stop.id ? "#d65b38" : "#176d82";
    ctx.stroke();
  }
  for (const candidate of state?.stop_selection?.candidates || []) {
    const a = screen([candidate.baseline.x, candidate.baseline.y]);
    const b = screen([candidate.candidate.x, candidate.candidate.y]);
    ctx.strokeStyle = "#008ea6"; ctx.lineWidth = 2; ctx.setLineDash([3, 3]);
    ctx.beginPath(); ctx.moveTo(...a); ctx.lineTo(...b); ctx.stroke(); ctx.setLineDash([]);
    ctx.strokeRect(b[0] - 8, b[1] - 8, 16, 16);
  }
  // Draw taxis above stops so parked taxis remain visible. Real positions can
  // overlap; fleet counts report all vehicles without inventing map locations.
  for (const taxi of state?.taxis?.taxis || []) {
    if (!Number.isFinite(taxi.x) || !Number.isFinite(taxi.y)) continue;
    const [x, y] = screen([taxi.x, taxi.y]);
    ctx.beginPath();
    ctx.arc(x, y, 3.5, 0, Math.PI * 2);
    ctx.fillStyle = "#27805b";
    ctx.fill();
    ctx.lineWidth = 0.8;
    ctx.strokeStyle = "white";
    ctx.stroke();
  }
  // Bus coordinates come from the backend's transformed query_vehicle results.
  for (const bus of state?.buses || []) {
    if (bus.observedService && !bus.observedService.positionAvailable) continue;
    if (!Number.isFinite(bus.x) || !Number.isFinite(bus.y)) continue;
    const [x, y] = screen([bus.x, bus.y]);
    ctx.fillStyle =
      bus.busId === state.selected_vehicle ? "#8c2e19" : "#d65b38";
    ctx.fillRect(x - 5, y - 5, 10, 10);
  }
  drawStopLabels();
  if (currentDemandGrid()) TransitDemandGrid.drawOrientation(ctx, view.scale, canvas.clientWidth, canvas.clientHeight, true);
  // Dense stop markers and label backgrounds must not cover the selection.
  const selectedRoute = plan.lines.find((line) => line.id === selectedLine);
  if (selectedRoute) drawRoute(selectedRoute);
}

// Label visible transit stops, suppressing colliding labels at small scales. The
// selected stop gets first priority; clicking any marker reveals its details.
function drawStopLabels() {
  const occupied = [];
  const ordered = visibleMapStops().sort(
    (a, b) => Number(b.id === selectedStop) - Number(a.id === selectedStop),
  );
  ctx.font = "600 13px Segoe UI";
  for (const stop of ordered) {
    const [x, y] = screen([stop.x, stop.y]);
    if (x < 0 || y < 0 || x > canvas.clientWidth || y > canvas.clientHeight)
      continue;
    const fullLabel = `${stop.name}${stop.waiting ? ` \u00b7 ${stop.waiting} waiting` : ""}`;
    let label = fullLabel;
    const maxWidth = Math.min(240, canvas.clientWidth - 32);
    while (
      label.length > 4 &&
      ctx.measureText(label + "\u2026").width > maxWidth
    ) {
      label = label.slice(0, -1);
    }
    if (label !== fullLabel) label += "\u2026";
    const width = ctx.measureText(label).width;
    const left = Math.max(
      8,
      x + 12 + width > canvas.clientWidth - 8 ? x - width - 12 : x + 12,
    );
    const baseline = y < 28 ? y + 24 : y - 10;
    const box = {
      left,
      right: left + width,
      top: baseline - 14,
      bottom: baseline + 4,
    };
    if (
      occupied.some(
        (other) =>
          box.left < other.right + 6 &&
          box.right + 6 > other.left &&
          box.top < other.bottom + 3 &&
          box.bottom + 3 > other.top,
      )
    )
      continue;
    occupied.push(box);
    ctx.lineWidth = 4;
    ctx.strokeStyle = "white";
    ctx.strokeText(label, left, baseline);
    ctx.fillStyle = "#17323d";
    ctx.fillText(label, left, baseline);
  }
}

// Performance chart renderer -------------------------------------------------
// Plot backend history against elapsed simulation seconds using shared axes.
// Missing outcomes (such as preview completions) are skipped instead of zeroed.
function drawChart() {
  const c = $("chart");
  resizeCanvas(c);
  const g = c.getContext("2d"),
    w = c.clientWidth,
    h = c.clientHeight;
  g.clearRect(0, 0, w, h);
  const rows = state.history || [];
  if (!rows.length) return;
  const maxX = Math.max(1, ...rows.map((r) => r.seconds)),
    maxY = Math.max(1, ...rows.map((r) => r.generated_taxi_passengers || 0));
  g.strokeStyle = "#d8e2e4";
  g.beginPath();
  g.moveTo(35, 15);
  g.lineTo(35, h - 25);
  g.lineTo(w - 15, h - 25);
  g.stroke();
  [
    ["generated_taxi_passengers", "#176d82"],
    ["pending_taxi_passengers", "#d65b38"],
    ["served_passengers", "#27805b"],
  ].forEach(([key, color]) => {
    g.strokeStyle = color;
    g.lineWidth = 2;
    g.beginPath();
    let started = false;
    for (const row of rows) {
      if (row[key] == null) continue;
      const x = 35 + (row.seconds / maxX) * (w - 55),
        y = h - 25 - (row[key] / maxY) * (h - 45);
      started ? g.lineTo(x, y) : g.moveTo(x, y);
      started = true;
    }
    g.stroke();
  });
  g.fillStyle = "#617881";
  g.font = "12px Segoe UI";
  g.fillText(String(maxY), 3, 20);
  g.fillText("0", 15, h - 22);
  g.fillText(`${show(maxX)} seconds`, w - 110, h - 5);
}

// Map interaction ------------------------------------------------------------
// Capture pointer movement for panning; a small threshold distinguishes a drag
// from a click that selects a stop or adds one when Add stops mode is enabled.
let drag = null;
canvas.onpointerdown = (e) => {
  canvas.setPointerCapture(e.pointerId);
  drag = {
    x: e.offsetX,
    y: e.offsetY,
    startX: e.offsetX,
    startY: e.offsetY,
    moved: false,
  };
};
canvas.onpointermove = (e) => {
  const grid = currentDemandGrid();
  if (grid && !drag) {
    const point = world(e.offsetX, e.offsetY);
    const key = `${Math.floor(point[0] / grid.cellMeters)},${Math.floor(point[1] / grid.cellMeters)}`;
    const cell = grid[$("demandGridMode").value].find(item => item.key === key);
    canvas.title = cell ? `${cell.passengers} of ${grid.totalPassengers} original requested passengers (${TransitDemandGrid.label(cell.percentage)}) in this ${grid.cellMeters} m × ${grid.cellMeters} m cell` : "No requested passengers in this cell";
  } else if (!grid) canvas.title = "";
  if (!drag) return;
  if (Math.abs(e.offsetX - drag.startX) + Math.abs(e.offsetY - drag.startY) > 5)
    drag.moved = true;
  if (drag.moved) {
    view.x -= (e.offsetX - drag.x) / view.scale;
    view.y += (e.offsetY - drag.y) / view.scale;
    draw();
  }
  drag.x = e.offsetX;
  drag.y = e.offsetY;
};

// Prefer selecting an existing stop before treating a click as a new location.
canvas.onpointerup = (e) => {
  if (!drag) return;
  const moved = drag.moved;
  drag = null;
  if (moved) return;
  if ($("candidateMode").checked && !state.deployment_started) {
    const point = world(e.offsetX, e.offsetY);
    action(() => inspectSite(point[0], point[1], null));
    return;
  }
  const found = visibleMapStops().find((s) => {
    if (s.kind === "paratransit") return false;
    const p = screen([s.x, s.y]);
    return Math.hypot(p[0] - e.offsetX, p[1] - e.offsetY) < 12;
  });
  if (found) {
    selectedStop = found.id;
    $("stopSelect").value = selectedStop;
    fillStop();
    setEditorTab("stops");
    return;
  }
  if (!$("addMode").checked || state.deployment_started) return;
  const point = world(e.offsetX, e.offsetY);
  let best = null,
    distance = Infinity;
  // Project onto each road segment, clamp to its endpoints, and keep the nearest
  // point among eligible roads. Boundary/dead-end roads remain visible, but the
  // backend marks them ineligible when incoming or outgoing connections are absent.
  for (const road of roads) {
    if (!road.stop_eligible) continue;
    for (let i = 1; i < road.shape.length; i++) {
      const a = road.shape[i - 1],
        b = road.shape[i],
        dx = b[0] - a[0],
        dy = b[1] - a[1];
      const t = Math.max(
        0,
        Math.min(
          1,
          ((point[0] - a[0]) * dx + (point[1] - a[1]) * dy) /
            (dx * dx + dy * dy || 1),
        ),
      );
      const q = [a[0] + t * dx, a[1] + t * dy],
        dist = Math.hypot(q[0] - point[0], q[1] - point[1]);
      if (dist < distance) {
        distance = dist;
        best = { road, q };
      }
    }
  }
  if (best) {
    selectedStop = nextId("stop", plan.stops);
    plan.stops.push({
      id: selectedStop,
      name: `Stop ${plan.stops.length + 1}`,
      road_id: best.road.id,
      x: best.q[0],
      y: best.q[1],
    });
    markDirty();
    refreshEditors();
    setEditorTab("stops");
  } else {
    notice(
      "No road with both incoming and outgoing connections is available.",
      true,
    );
  }
};

// Zoom around the cursor by keeping its world coordinate fixed as scale changes.
canvas.addEventListener(
  "wheel",
  (e) => {
    e.preventDefault();
    const before = world(e.offsetX, e.offsetY);
    view.scale = Math.max(
      0.00001,
      Math.min(50, view.scale * Math.exp(-e.deltaY * 0.001)),
    );
    const after = world(e.offsetX, e.offsetY);
    view.x += before[0] - after[0];
    view.y += before[1] - after[1];
    draw();
  },
  { passive: false },
);

// Fit buttons and browser resizing update the viewport/canvases locally.
$("fit").onclick = fit;
$("fitStops").onclick = fitStops;
window.addEventListener("resize", () => {
  draw();
  drawChart();
  renderWeekdayWaitingOverlay();
  drawDemandForecast();
});

// Startup --------------------------------------------------------------------
// Fetch the initial state and static road geometry together, initialize editors,
// and frame the planned stops. Later simulation actions return updated state.
(async () => {
  try {
    [state, { roads }] = await Promise.all([
      api("/api/state"),
      api("/api/network"),
    ]);
    roadIndex = new Map(roads.map((road) => [road.id, road]));
    $("taxiCount").value = state.default_taxi_count ?? 300;
    $("stepSeconds").value = state.default_step_seconds ?? state.refresh_interval_seconds ?? 30;
    plan = { stops: state.stops, lines: state.lines };
    fillDemandFields();
    fillSimulationSeed();
    fillServiceStrategy();
    refreshEditors();
    renderState();
    fitStops();
    if (state.city !== "Town12") {
      api("/api/observations").then(renderObservations).catch(() => {
        observedData = null; $("observedPanel").hidden = true;
      });
      api("/api/comparison").then(renderComparison).catch(() => {});
      api("/api/weekday_calibration").then(renderWeekdayCalibration).catch(() => { $("weekdayCalibrationPanel").hidden = true; });
      refreshDemandForecast();
      api("/api/demand_forecast/od").then(renderForecastOd).catch(() => { $("forecastOdPanel").hidden = true; });
      api("/api/replay/latest/status").then(renderLatestReplayStatus).catch(() => { $("latestReplayLink").hidden = true; });
      api("/api/mileage_audit").then(renderMileageAudit).catch(() => {});
    }
    notice(
      state.mode === "preview"
        ? "Preview mode: edit your plan and inspect demand without starting a simulator. Service performance requires a live METS-R connection."
        : state.deployed
          ? "Connected to METS-R. Your applied experiment is loaded. Advance or run to continue the simulation."
          : "Connected to METS-R. Review the starter stops and line, then apply your plan.",
    );
  } catch (error) {
    notice(error.message, true);
  }
})();
