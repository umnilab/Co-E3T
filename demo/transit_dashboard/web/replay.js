/* Native snapshot playback. Positions are never interpolated or synthesized. */
(function (root) {
  "use strict";
  function frameIndex(frames, seconds) {
    let lo = 0, hi = frames.length - 1, found = -1;
    while (lo <= hi) {
      const mid = Math.floor((lo + hi) / 2);
      if (frames[mid].seconds <= seconds) { found = mid; lo = mid + 1; }
      else hi = mid - 1;
    }
    return found;
  }
  function validate(data) {
    if (data?.kind !== "metsr_paired_native_replay" || data.schema_version !== 1) throw Error("Select a paired native METS-R replay JSON, assembled by visualization_recording.py.");
    if (!data.scene || !Array.isArray(data.scene.roads) || !Array.isArray(data.scene.stops)) throw Error("Replay is missing map geometry.");
    for (const key of ["baseline", "connecting"]) {
      const frames = data.scenarios?.[key]?.frames;
      if (!Array.isArray(frames) || !frames.length) throw Error(`No recorded frames for ${key}.`);
      let last = -1;
      for (const frame of frames) {
        if (!Number.isFinite(frame.seconds) || frame.seconds <= last) throw Error(`${key} snapshot clocks must be finite and increasing.`);
        last = frame.seconds;
        for (const kind of ["taxis", "buses"]) {
          if (!Array.isArray(frame[kind])) throw Error(`${key} frame has no ${kind} array.`);
          if (frame[kind].some(vehicle => !Number.isFinite(vehicle.x) || !Number.isFinite(vehicle.y))) throw Error(`${key} frame contains an invalid native position.`);
        }
      }
    }
    return data;
  }
  function journeyStage(journey, seconds) {
    if (!journey || seconds < journey.generated_seconds) return {status: "not_requested", label: "Request not yet released", leg: null};
    if (Number.isFinite(journey.abandoned_seconds) && seconds >= journey.abandoned_seconds) return {status: "abandoned", label: "Passenger abandoned", leg: null};
    if (Number.isFinite(journey.completed_seconds) && seconds >= journey.completed_seconds) return {status: "completed", label: "Passenger reached destination", leg: null};
    const leg = [...journey.legs].reverse().find(item => item.ready_seconds <= seconds);
    if (!leg) return {status: "waiting", label: "Waiting for service", leg: null};
    const name = {direct: "direct taxi", access: "first-mile taxi", bus: "scheduled bus", egress: "last-mile taxi", recovery: "recovery taxi"}[leg.kind] || leg.kind;
    if (seconds < leg.generated_seconds) return {status: "transfer", label: `Transfer buffer before ${name}`, leg};
    if (!Number.isFinite(leg.pickup_seconds) || seconds < leg.pickup_seconds) return {status: "waiting", label: `Waiting for ${name}`, leg};
    if (!Number.isFinite(leg.completed_seconds) || seconds < leg.completed_seconds) return {status: "riding", label: `Onboard ${name}`, leg};
    return {status: "transfer", label: "At transfer stop", leg};
  }
  function focusSegments(journeys) {
    const rows = Object.values(journeys), intervals = [];
    for (const journey of rows) {
      intervals.push({from: Math.max(0, journey.generated_seconds - 30), to: journey.generated_seconds + 30});
      for (const leg of journey.legs) if (Number.isFinite(leg.pickup_seconds) && Number.isFinite(leg.completed_seconds)) intervals.push({from: Math.max(0, leg.pickup_seconds - 30), to: leg.completed_seconds + 30});
      if (Number.isFinite(journey.abandoned_seconds)) intervals.push({from: Math.max(0, journey.abandoned_seconds - 30), to: journey.abandoned_seconds + 30});
    }
    const merged = [];
    for (const interval of intervals.sort((a,b)=>a.from-b.from)) {
      const previous = merged.at(-1);
      if (previous && interval.from - previous.to <= 120) previous.to = Math.max(previous.to, interval.to);
      else merged.push({...interval});
    }
    return merged.map((segment, index) => ({...segment, skipped_wait_seconds: index ? segment.from - merged[index - 1].to : 0}));
  }
  if (typeof module === "object" && module.exports) { module.exports = {frameIndex, validate, journeyStage, focusSegments}; return; }
  const $ = id => document.getElementById(id);
  const keys = ["baseline", "connecting"], canvases = Object.fromEntries(keys.map(key => [key, $(`${key}Map`)]));
  let data = null, seconds = 0, playing = false, lastWall = null, playbackSpeed = 300;
  let grid = null, view = {x: 0, y: 0, scale: 1}, backgroundCache = null;
  let drawnIndices = {}, drawnView = "", drag = null;
  let focusedId = null, focusedJourneys = {}, lastFocusStages = {};
  let focusRenderAudit = [], focusRenderSignatures = {};
  const format = (value, digits = 0) => Number.isFinite(value) ? value.toLocaleString("en-US", {minimumFractionDigits: digits, maximumFractionDigits: digits}) : "—";
  function clock(value) {
    const days = Math.floor(value / 86400), hours = Math.floor(value / 3600) % 24, minutes = Math.floor(value / 60) % 60;
    return `${days ? `Day ${days + 1} · ` : ""}${String(hours).padStart(2, "0")}:${String(minutes).padStart(2, "0")}`;
  }
  function calendarClock(value) {
    const baseline = data?.scene.baseline;
    if (!baseline?.service_date) return clock(value);
    const date = new Date(`${baseline.service_date}T${baseline.start_time || "00:00:00"}Z`);
    date.setTime(date.getTime() + value * 1000);
    return new Intl.DateTimeFormat("en-US", {weekday: "short", month: "short", day: "numeric", hour: "2-digit", minute: "2-digit", hour12: false, timeZone: "UTC"}).format(date);
  }
  function project(point, width, height) { return [(point[0] - view.x) * view.scale + width / 2, height / 2 - (point[1] - view.y) * view.scale]; }
  function unproject(point, width, height) { return [(point[0] - width / 2) / view.scale + view.x, (height / 2 - point[1]) / view.scale + view.y]; }
  function invalidate() { backgroundCache = null; drawnView = ""; }
  function rebuildGrid() {
    if (!data) return;
    grid = TransitDemandGrid.aggregate(data.scene.demand?.events || [], data.scene.stops, Number($("gridSize").value));
    const mode = $("gridMode").value;
    $("gridLegend").hidden = mode === "off";
    $("gridScale").textContent = `0–${TransitDemandGrid.label(grid.maxPercentage)} of passengers per cell`;
    const missing = mode === "off" ? 0 : grid.missing[mode];
    $("demandNote").textContent = `${format(grid.totalPassengers)} original requested passengers · ${format(grid.requests)} requests · ${grid.cellMeters / 1000} × ${grid.cellMeters / 1000} km cells. ${mode === "off" ? "Pickup/dropoff grids are hidden." : `${mode === "pickup" ? "Pickup" : "Dropoff"} shares include unserved demand; transfer legs are not counted again. Same scale for both maps and pickup/dropoff.`}${missing ? ` ${missing} passengers have no mapped coordinate.` : ""}`;
    invalidate(); render(true);
  }
  function fit() {
    if (!data) return;
    const ids = new Set((data.scene.demand?.events || []).flatMap(event => [event.origin, event.destination]));
    if (focusedId !== null) {
      ids.clear();
      for (const journey of Object.values(focusedJourneys)) {
        ids.add(journey.origin); ids.add(journey.destination);
        for (const leg of journey.legs) { ids.add(leg.origin); ids.add(leg.destination); }
      }
    }
    let points = data.scene.stops.filter(stop => ids.has(stop.id) && Number.isFinite(stop.x) && Number.isFinite(stop.y));
    if (!points.length) points = data.scene.stops.filter(stop => Number.isFinite(stop.x) && Number.isFinite(stop.y));
    if (!points.length) return;
    const xs = points.map(stop => stop.x), ys = points.map(stop => stop.y);
    const west = Math.min(...xs), east = Math.max(...xs), south = Math.min(...ys), north = Math.max(...ys);
    const canvas = canvases.baseline;
    view = {x: (west + east) / 2, y: (south + north) / 2,
      scale: Math.min((canvas.clientWidth - 110) / Math.max(2000, east - west), (canvas.clientHeight - (focusedId === null ? 65 : 160)) / Math.max(2000, north - south))};
    if (focusedId !== null) view.y += 30 / view.scale;
    invalidate(); render(true);
  }
  function background(width, height) {
    const key = `${width}:${height}:${view.x}:${view.y}:${view.scale}:${$("gridMode").value}:${$("routeSelect").value}`;
    if (backgroundCache?.key === key) return backgroundCache.canvas;
    const canvas = document.createElement("canvas"), dpr = window.devicePixelRatio || 1;
    canvas.width = Math.round(width * dpr); canvas.height = Math.round(height * dpr);
    const ctx = canvas.getContext("2d"); ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.fillStyle = "#f4f6f0"; ctx.fillRect(0, 0, width, height);
    const a = unproject([0, height], width, height), b = unproject([width, 0], width, height), viewport = [...a, ...b];
    TransitDemandGrid.draw(ctx, grid, $("gridMode").value, point => project(point, width, height), viewport);
    ctx.beginPath(); ctx.lineWidth = .55; ctx.strokeStyle = "#bbc9c2";
    for (const road of data.scene.roads) {
      if (road.bounds && (road.bounds[2] < a[0] || road.bounds[0] > b[0] || road.bounds[3] < a[1] || road.bounds[1] > b[1])) continue;
      for (let i = 0; i < road.shape.length; i++) { const p = project(road.shape[i], width, height); i ? ctx.lineTo(...p) : ctx.moveTo(...p); }
    }
    ctx.stroke();
    const selected = $("routeSelect").value;
    const stops = new Map(data.scene.stops.map(stop => [stop.id, stop]));
    const lines = data.scene.lines.filter(line => line.id === selected || line.display_representative !== false);
    for (const line of lines) {
      const chosen = line.id === selected;
      if (selected && !chosen) continue;
      const points = line.geometry?.length ? line.geometry : (line.stops || []).map(id => stops.get(id)).filter(Boolean).map(stop => [stop.x, stop.y]);
      ctx.strokeStyle = chosen ? "#d62828" : "#829d9360"; ctx.lineWidth = chosen ? 2.7 : 1;
      ctx.beginPath(); points.forEach((point, i) => { const p = project(point, width, height); i ? ctx.lineTo(...p) : ctx.moveTo(...p); }); ctx.stroke();
      if (chosen) for (const id of line.stops || []) {
        const stop = stops.get(id); if (!stop) continue;
        const p = project([stop.x, stop.y], width, height);
        ctx.beginPath(); ctx.arc(...p, 2.3, 0, 2 * Math.PI); ctx.fillStyle = "white"; ctx.fill(); ctx.strokeStyle = "#d62828"; ctx.lineWidth = 1; ctx.stroke();
      }
    }
    TransitDemandGrid.drawOrientation(ctx, view.scale, width, height);
    backgroundCache = {key, canvas}; return canvas;
  }
  function drawMap(key, frame) {
    const canvas = canvases[key], width = canvas.clientWidth, height = canvas.clientHeight, dpr = window.devicePixelRatio || 1;
    if (canvas.width !== Math.round(width * dpr) || canvas.height !== Math.round(height * dpr)) { canvas.width = Math.round(width * dpr); canvas.height = Math.round(height * dpr); }
    const ctx = canvas.getContext("2d"); ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.drawImage(background(width, height), 0, 0, width, height);
    if (!frame) { drawFocus(ctx, key, null, width, height); return; }
    ctx.globalAlpha = focusedId === null ? 1 : .22;
    for (const vehicle of frame.buses) {
      const p = project([vehicle.x, vehicle.y], width, height);
      ctx.fillStyle = "#db743d"; ctx.fillRect(p[0] - 3.5, p[1] - 3.5, 7, 7);
    }
    for (const vehicle of frame.taxis) {
      const p = project([vehicle.x, vehicle.y], width, height);
      const feeder = vehicle.cohort !== "initial_pool";
      ctx.beginPath(); ctx.arc(...p, feeder ? 4 : 3.7, 0, 2 * Math.PI);
      ctx.fillStyle = feeder ? "#8253a2" : "#158773"; ctx.fill();
      ctx.strokeStyle = "white"; ctx.lineWidth = 1; ctx.stroke();
    }
    ctx.globalAlpha = 1;
    drawFocus(ctx, key, frame, width, height);
  }
  function drawFocus(ctx, key, frame, width, height) {
    const journey = focusedJourneys[key];
    if (!journey) return;
    const stops = new Map(data.scene.stops.map(stop => [stop.id, stop]));
    const markers = [[journey.origin, "O", "Origin"], [journey.destination, "D", "Destination"]];
    if (key === "connecting") {
      if (journey.plan.board_stop_id) markers.push([journey.plan.board_stop_id, "B", "Board bus"]);
      if (journey.plan.alight_stop_id) markers.push([journey.plan.alight_stop_id, "A", "Alight bus"]);
    }
    ctx.save();
    for (const [id, letter, name] of markers) {
      const stop = stops.get(id); if (!stop) continue;
      const [x, y] = project([stop.x, stop.y], width, height);
      ctx.beginPath(); ctx.arc(x, y, 9, 0, 2 * Math.PI); ctx.fillStyle = letter === "O" ? "#247b69" : letter === "D" ? "#153e39" : "#b94e30"; ctx.fill(); ctx.strokeStyle = "white"; ctx.lineWidth = 2; ctx.stroke();
      ctx.fillStyle = "white"; ctx.font = "bold 10px Segoe UI"; ctx.textAlign = "center"; ctx.textBaseline = "middle"; ctx.fillText(letter, x, y);
      ctx.font = "600 10px Segoe UI"; ctx.textAlign = "left"; const text = `${name}${letter === "B" || letter === "A" ? ` · ${stop.name || id}` : ""}`;
      const w = ctx.measureText(text).width;
      const left = x + 13 + w > width - 6 ? x - w - 17 : x + 13;
      ctx.fillStyle = "#fffffff2"; ctx.fillRect(left - 3, y - 9, w + 6, 18); ctx.fillStyle = "#224b3f"; ctx.fillText(text, left, y);
    }
    const stage = journeyStage(journey, seconds), leg = stage.leg;
    let highlighted = null;
    if (frame && leg) {
      const knownAssignment = Number.isFinite(leg.assigned_seconds) && frame.seconds >= leg.assigned_seconds;
      const knownOnboard = Number.isFinite(leg.pickup_seconds) && frame.seconds >= leg.pickup_seconds;
      if ((stage.status === "riding" && knownOnboard) || (stage.status === "waiting" && knownAssignment)) {
        const id = leg.mode === "bus" ? leg.bus_id : leg.taxi_id;
        highlighted = frame[leg.mode === "bus" ? "buses" : "taxis"].find(vehicle => vehicle.id === id);
      }
    }
    if (highlighted) {
      const [x, y] = project([highlighted.x, highlighted.y], width, height);
      if (stage.status === "riding") {
        const signature = `${leg.request_id}:${frame.seconds}:${highlighted.x}:${highlighted.y}:${x}:${y}`;
        if (focusRenderSignatures[key] !== signature) {
          focusRenderAudit.push({scenario: key, journey_id: journey.journey_id, kind: leg.kind,
            request_id: leg.request_id, vehicle_id: highlighted.id, simulation_seconds: seconds,
            frame_seconds: frame.seconds, frame_tick: frame.tick, x: highlighted.x, y: highlighted.y,
            canvas_x: x, canvas_y: y, visible: x >= 12 && x <= width - 12 && y >= 105 && y <= height - 40});
          focusRenderSignatures[key] = signature;
        }
      }
      ctx.beginPath(); ctx.arc(x, y, 11, 0, 2 * Math.PI); ctx.fillStyle = "#ffcf3c55"; ctx.fill(); ctx.strokeStyle = "#d59400"; ctx.lineWidth = 3; ctx.stroke();
      ctx.beginPath(); ctx.arc(x, y, 4, 0, 2 * Math.PI); ctx.fillStyle = leg.mode === "bus" ? "#db743d" : key === "baseline" ? "#158773" : "#8253a2"; ctx.fill();
      const text = `${stage.status === "riding" ? "Passenger onboard" : "Assigned pickup vehicle"} · ${leg.mode === "bus" ? "bus" : "taxi"} ${highlighted.id}`;
      ctx.font = "600 10px Segoe UI"; ctx.textAlign = "left"; ctx.textBaseline = "middle";
      const w = ctx.measureText(text).width, left = Math.max(5, Math.min(width - w - 10, x + 14));
      ctx.fillStyle = "#fff4c9"; ctx.fillRect(left - 3, y + 12, w + 6, 18); ctx.fillStyle = "#655010"; ctx.fillText(text, left, y + 21);
    }
    ctx.restore();
  }
  function updateJourneyStatus(key) {
    const node = $(`${key}Journey`), journey = focusedJourneys[key]; node.hidden = !journey;
    if (!journey) return;
    const stage = journeyStage(journey, seconds); node.dataset.outcome = stage.status;
    node.replaceChildren();
    const title = document.createElement("strong"); title.textContent = `Original party ${journey.journey_id} · ${journey.passengers} passenger${journey.passengers === 1 ? "" : "s"} · ${stage.label}`;
    const detail = document.createElement("div");
    const terminal = Number.isFinite(journey.completed_seconds) ? journey.completed_seconds : Number.isFinite(journey.abandoned_seconds) ? journey.abandoned_seconds : seconds;
    const elapsed = Math.max(0, Math.min(seconds, terminal) - journey.generated_seconds);
    detail.textContent = `Released ${calendarClock(journey.generated_seconds)} · elapsed ${format(elapsed / 60, 1)} min${Number.isFinite(journey.patience_budget_seconds) ? ` · patience budget ${format(journey.patience_budget_seconds / 60, 1)} min` : ""}`;
    const phases = document.createElement("div"); phases.className = "phase-history";
    phases.textContent = journey.legs.map(leg => {
      const name = {direct: "Direct taxi", access: "First mile", bus: "Bus", egress: "Last mile", recovery: "Recovery"}[leg.kind] || leg.kind;
      const label = Number.isFinite(leg.completed_seconds) && seconds >= leg.completed_seconds ? "✓" : stage.status === "abandoned" ? "unserved" : Number.isFinite(leg.pickup_seconds) && seconds >= leg.pickup_seconds ? "riding" : seconds >= leg.ready_seconds ? "waiting" : "later";
      return `${name} ${label}`;
    }).join(" → ");
    node.append(title, detail, phases);
    if (key === "connecting" && Number.isFinite(journey.plan.direct_distance_m) && Number.isFinite(journey.plan.access_distance_m) && Number.isFinite(journey.plan.egress_distance_m)) {
      const comparison = document.createElement("div"); comparison.className = "phase-history";
      comparison.textContent = `Planned occupied taxi: ${format((journey.plan.access_distance_m + journey.plan.egress_distance_m) / 1609.344, 2)} mi versus direct ${format(journey.plan.direct_distance_m / 1609.344, 2)} mi · ratio ${format(journey.plan.planned_feeder_distance_ratio, 2)} < α ${format(journey.plan.feeder_distance_ratio_limit, 2)}. Pickup deadhead excluded.`;
      node.append(comparison);
    }
  }
  function focusJourney(value) {
    focusedId = value === null || value === "" ? null : Number(value); focusedJourneys = {}; lastFocusStages = {};
    focusRenderAudit = []; focusRenderSignatures = {};
    $("journeyFocus").value = focusedId === null ? "" : String(focusedId);
    if (focusedId !== null) {
      for (const key of keys) {
        const journey = (data.scenarios[key].journeys || []).find(item => item.journey_id === focusedId);
        if (!journey) throw Error(`Original journey ${focusedId} is missing from ${key}.`);
        focusedJourneys[key] = journey;
      }
      const line = focusedJourneys.connecting.plan?.line_id;
      if (line && data.scene.lines.some(item => item.id === line)) {
        if (![...$("routeSelect").options].some(option => option.value === line)) $("routeSelect").append(new Option(focusedJourneys.connecting.plan.line_name || line, line));
        $("routeSelect").value = line;
      }
      $("status").textContent = "One matched original passenger party, shown in both scenarios. O = origin, D = destination, B/A = boarding/alighting stop. The gold ring identifies an actually observed carrying or explicitly assigned vehicle. No unobserved pickup assignment is inferred.";
    } else $("routeSelect").value = "";
    fit(); render(true);
    return focusedId;
  }
  function updateMetrics(key, frame) {
    const metrics = frame?.metrics || {};
    const definitions = [["total_vehicle_mileage_miles", "Taxi mileage", "mi", 0, 1], ["served_passengers", "Served passengers", "", 0, 1],
      ["service_rate_percent", "Service rate", "%", 1, 1], ["average_waiting_time_seconds", "Served mean wait", "min", 1, 60]];
    const container = $(`${key}Metrics`); container.replaceChildren();
    for (const [field, label, unit, digits, divisor] of definitions) {
      const node = document.createElement("div"); node.className = "metric";
      const strong = document.createElement("strong"), small = document.createElement("small"), span = document.createElement("span");
      const raw = metrics[field]; strong.append(document.createTextNode(format(Number.isFinite(raw) ? raw / divisor : null, digits)));
      small.textContent = unit ? ` ${unit}` : ""; strong.append(small); span.textContent = label; node.append(strong, span); container.append(node);
    }
    $(`${key}Fleet`).textContent = `${format(frame?.taxis.length)} taxis · ${format(frame?.buses.length)} visible buses`;
    const detail = $(`${key}Detail`); detail.replaceChildren();
    for (const [field, label, unit, divisor] of [["total_deadhead_mileage_miles", "Deadhead", "mi", 1], ["total_vacant_time_seconds", "Vacant", "veh-h", 3600], ["total_energy_kwh", "Energy", "kWh", 1]]) {
      const node = document.createElement("span"), number = document.createElement("b"), raw = metrics[field];
      number.textContent = `${format(Number.isFinite(raw) ? raw / divisor : null)} ${unit}`; node.append(`${label} `, number); detail.append(node);
    }
  }
  function render(force = false) {
    if (!data) return;
    $("simulationClock").textContent = calendarClock(seconds); $("elapsed").textContent = clock(seconds); $("timeline").value = String(seconds);
    const signature = JSON.stringify(view) + $("gridMode").value + $("routeSelect").value;
    for (const key of keys) {
      const index = frameIndex(data.scenarios[key].frames, seconds), frame = data.scenarios[key].frames[index];
      const stage = focusedJourneys[key] ? journeyStage(focusedJourneys[key], seconds) : null;
      const phase = stage ? `${stage.status}:${stage.leg?.request_id}` : "";
      if (force || drawnView !== signature || drawnIndices[key] !== index || lastFocusStages[key] !== phase) { drawMap(key, frame); updateMetrics(key, frame); drawnIndices[key] = index; }
      lastFocusStages[key] = phase; updateJourneyStatus(key);
    }
    drawnView = signature;
  }
  function pause() { playing = false; lastWall = null; $("play").textContent = "Play"; }
  function play() { if (!data) return; playing = true; lastWall = null; $("play").textContent = "Pause"; }
  function setTime(value) { seconds = Math.max(0, Math.min(Number($("timeline").max), Number(value))); render(); }
  function load(value) {
    pause(); data = validate(value); drawnIndices = {}; focusedId = null; focusedJourneys = {}; invalidate();
    const scene = data.scene, period = scene.baseline || {};
    $("subtitle").textContent = `${scene.city || "Birmingham"} · ${period.service_date || "Recorded period"} · ${format(scene.horizon_seconds / 86400, 0)} days · identical original demand and simulation seed ${scene.simulation_seed}`;
    const timing = keys.map(key => data.scenarios[key].recording_timing).filter(Boolean);
    const maximumGap = Math.max(...timing.map(item => item.gaps_seconds?.max).filter(Number.isFinite));
    $("frameNote").textContent = `Nominal ${format(scene.requested_interval_seconds)} s · actual frame times held${Number.isFinite(maximumGap) ? ` · max gap ${format(maximumGap, 1)} s` : ""}`;
    $("frameNote").title = keys.map(key => {
      const gaps = data.scenarios[key].recording_timing?.gaps_seconds;
      return gaps ? `${data.scenarios[key].label}: actual gaps min ${format(gaps.min, 2)}, median ${format(gaps.median, 2)}, mean ${format(gaps.mean, 2)}, max ${format(gaps.max, 2)} s. No position interpolation.` : `${data.scenarios[key].label}: actual timestamps; no position interpolation.`;
    }).join("\n");
    $("alphaLabel").textContent = `α = ${format(data.scenarios.connecting.strategy?.feeder_distance_ratio_limit, 2)}`;
    const patience = scene.patience_policy || {family: "disabled"};
    const parameters = [["seconds", "fixed budget", 60, " min"], ["scale_seconds", "scale", 60, " min"], ["shape", "shape", 1, ""],
      ["median_seconds", "median", 60, " min"], ["sigma", "log-scale σ", 1, ""]]
      .filter(([field]) => Number.isFinite(patience[field])).map(([field, label, divisor, unit]) => `${label} ${format(patience[field] / divisor, 2)}${unit}`);
    const strategy = data.scenarios.connecting.strategy || {}, reactive = strategy.feeder_fleet_policy === "reactive_bus_stop";
    $("feederLegend").hidden = !reactive;
    const initialCount = scene.initial_taxi_count ?? data.scenarios.baseline.frames[0]?.metrics?.initial_pool_size;
    const connectingCount = data.scenarios.connecting.results?.configuration?.taxi_count ?? initialCount;
    const reuse = Number.isFinite(strategy.feeder_reuse_radius_miles) ? `feeder reuse ≤ ${format(strategy.feeder_reuse_radius_miles, 1)} mi, otherwise spawn at a bus stop` : "unlimited feeder reuse; spawn at a bus stop if none is available";
    const fleet = `Initial ${scene.microtransit_capacity || 6}-seat taxis: direct ${format(initialCount)}, connecting ${format(connectingCount)}${reactive ? `; ${reuse}` : "; shared fixed fleet"}`;
    $("patienceCaption").textContent = patience.family === "disabled" ? `Patience calibration was not active in this recording. ${fleet}.`
      : `Active latent patience: ${patience.family} · ${parameters.join(" · ")}. Budget distribution, not completed-passenger waiting. ${fleet}.`;
    $("routeSelect").replaceChildren(new Option("All lines", ""));
    for (const line of scene.lines.filter(line => line.display_representative !== false)) $("routeSelect").append(new Option(line.name || line.id, line.id));
    $("journeyFocus").replaceChildren(new Option("Fleet overview", ""));
    for (const example of data.focus_examples || []) $("journeyFocus").append(new Option(`Party ${example.journey_id} · ${example.completed_bus_connection ? "completed connection" : example.connecting_outcome}`, String(example.journey_id)));
    for (const road of scene.roads) { const xs = road.shape.map(p => p[0]), ys = road.shape.map(p => p[1]); road.bounds = [Math.min(...xs), Math.min(...ys), Math.max(...xs), Math.max(...ys)]; }
    $("timeline").max = String(Math.min(...keys.map(key => data.scenarios[key].frames.at(-1).seconds)));
    $("timeline").disabled = false; $("play").disabled = false; seconds = 0;
    rebuildGrid(); fit();
    $("status").textContent = "Paired native recording loaded. Both maps hold the most recent measured position at this clock. Mileage, vacant time and energy cover microtransit only; bus operation is fixed.";
    root.TransitReplay.ready = true;
    root.TransitReplay.error = null;
  }
  function animate(wall) {
    if (playing && data) {
      if (lastWall !== null) setTime(seconds + (wall - lastWall) / 1000 * playbackSpeed);
      lastWall = wall;
      if (seconds >= Number($("timeline").max)) pause();
    }
    requestAnimationFrame(animate);
  }
  $("replayFile").onchange = async event => {
    const file = event.target.files[0]; if (!file) return;
    try { $("status").textContent = "Loading measured snapshots…"; load(JSON.parse(await file.text())); }
    catch (error) { $("status").textContent = error.message; root.TransitReplay.error = error.message; }
  };
  $("play").onclick = () => playing ? pause() : play();
  $("timeline").oninput = event => { pause(); setTime(event.target.value); };
  $("playbackSpeed").onchange = event => { playbackSpeed = Number(event.target.value); };
  $("gridMode").onchange = rebuildGrid; $("gridSize").onchange = rebuildGrid;
  $("routeSelect").onchange = () => { invalidate(); render(true); };
  $("journeyFocus").onchange = event => focusJourney(event.target.value);
  $("fitView").onclick = fit;
  for (const canvas of Object.values(canvases)) {
    canvas.onpointerdown = event => { canvas.setPointerCapture(event.pointerId); drag = {x: event.offsetX, y: event.offsetY}; };
    canvas.onpointermove = event => {
      if (drag) { view.x -= (event.offsetX - drag.x) / view.scale; view.y += (event.offsetY - drag.y) / view.scale; drag = {x: event.offsetX, y: event.offsetY}; invalidate(); render(true); return; }
      if (!grid || $("gridMode").value === "off") { canvas.title = ""; return; }
      const p = unproject([event.offsetX, event.offsetY], canvas.clientWidth, canvas.clientHeight);
      const key = `${Math.floor(p[0] / grid.cellMeters)},${Math.floor(p[1] / grid.cellMeters)}`;
      const cell = grid[$("gridMode").value].find(item => item.key === key);
      canvas.title = cell ? `${cell.passengers} of ${grid.totalPassengers} original passengers (${TransitDemandGrid.label(cell.percentage)})` : "No requested passengers in this cell";
    };
    canvas.onpointerup = () => { drag = null; }; canvas.onpointercancel = () => { drag = null; };
    canvas.addEventListener("wheel", event => { event.preventDefault();
      const before = unproject([event.offsetX, event.offsetY], canvas.clientWidth, canvas.clientHeight);
      view.scale = Math.max(.00001, Math.min(4, view.scale * Math.exp(-event.deltaY * .001)));
      const after = unproject([event.offsetX, event.offsetY], canvas.clientWidth, canvas.clientHeight);
      view.x += before[0] - after[0]; view.y += before[1] - after[1]; invalidate(); render(true);
    }, {passive: false});
  }
  window.addEventListener("resize", () => { invalidate(); render(true); });
  root.TransitReplay = {ready: false, load, setTime, play, pause, fit, frameIndex, focusJourney,
    getFocus() { return {journey_id: focusedId, journeys: focusedJourneys, examples: data?.focus_examples || [],
      motion_requirements: data?.focus_motion_requirements, segments: focusSegments(focusedJourneys),
      rendered_motion_samples: focusRenderAudit}; },
    setSpeed(value) {
      if (!Number.isFinite(value) || value <= 0) throw Error("Playback speed must be positive"); playbackSpeed = value;
      if (![...$("playbackSpeed").options].some(option => option.value === String(value))) {
        let option = $("customReplaySpeed");
        if (!option) { option = new Option(); option.id = "customReplaySpeed"; $("playbackSpeed").append(option); }
        option.value = String(value); option.textContent = `${format(value / 60, 1)} simulated min/s`;
      }
      $("playbackSpeed").value = String(value);
    },
    setView(value) { if (![value.x, value.y, value.scale].every(Number.isFinite) || value.scale <= 0) throw Error("Invalid map view"); view = {...value}; invalidate(); render(true); },
    getState() { return {seconds, playing, view: {...view}, indices: {...drawnIndices}, horizon: Number($("timeline").max)}; },
    getRecordingTiming() { return Object.fromEntries(keys.map(key => [key, data?.scenarios[key]?.recording_timing || null])); },
    prepareCapture() { document.body.classList.add("recording"); }};
  if (new URLSearchParams(window.location.search).get("latest") === "1") {
    $("status").textContent = "Loading the published weekday comparison and measured vehicle snapshots…";
    fetch("/api/replay/latest").then(async response => {
      if (!response.ok) {
        const error = await response.json().catch(() => ({}));
        throw Error(error.message || "The latest weekday replay is unavailable. You can still load a local paired replay.");
      }
      return response.json();
    }).then(load).catch(error => {
      $("status").textContent = error.message;
      root.TransitReplay.error = error.message;
    });
  }
  requestAnimationFrame(animate);
})(typeof globalThis !== "undefined" ? globalThis : this);
