"use strict";
// Record the dashboard replay itself in Chromium. No synthetic vehicle paths.
// node --preserve-symlinks --preserve-symlinks-main demo/transit_dashboard/record_comparison.js
//   --replay output/paired_replay.json --output output/comparison_video --start 25200 --seconds 40
const fs = require("node:fs");
const path = require("node:path");
const http = require("node:http");
const crypto = require("node:crypto");
const {execFile} = require("node:child_process");
const {promisify} = require("node:util");
const runFile = promisify(execFile);

async function fileSha256(filename) {
  const hash = crypto.createHash("sha256");
  for await (const chunk of fs.createReadStream(filename)) hash.update(chunk);
  return hash.digest("hex");
}

function auditRenderedMotion(focus) {
  if (!focus) return null;
  const checks = [];
  for (const [scenario, journey] of Object.entries(focus.journeys)) {
    for (const leg of journey.legs) {
      const vehicleId = leg.mode === "bus" ? leg.bus_id : leg.taxi_id;
      const samples = focus.rendered_motion_samples.filter(row => row.scenario === scenario && row.request_id === leg.request_id && row.vehicle_id === vehicleId && row.visible
        && row.frame_seconds >= leg.pickup_seconds && row.frame_seconds <= leg.completed_seconds);
      const distinct = new Set(samples.map(row => `${row.x},${row.y}`)).size;
      const first = samples[0];
      const farthest = first && samples.reduce((best, row) =>
        Math.hypot(row.canvas_x - first.canvas_x, row.canvas_y - first.canvas_y) > Math.hypot(best.canvas_x - first.canvas_x, best.canvas_y - first.canvas_y) ? row : best, first);
      const pixels = first ? Math.hypot(farthest.canvas_x - first.canvas_x, farthest.canvas_y - first.canvas_y) : 0;
      checks.push({scenario, kind: leg.kind, request_id: leg.request_id, vehicle_id: leg.mode === "bus" ? leg.bus_id : leg.taxi_id,
        visible_rendered_samples: samples.length, distinct_measured_coordinates: distinct, displacement_pixels: pixels,
        first_rendered_sample: first || null, farthest_rendered_sample: farthest || null,
        passed: distinct >= 2 && pixels >= 3});
    }
  }
  return {passed: checks.length > 0 && checks.every(check => check.passed),
    definition: "Onboard focus rings actually rendered inside the visible map, with at least two distinct measured coordinates and at least three pixels of displacement per ride.", checks};
}

async function main() {
  const args = {};
  for (let index = 2; index < process.argv.length; index += 2) args[process.argv[index].replace(/^--/, "")] = process.argv[index + 1];
  if (!args.replay || !args.output) throw Error("--replay paired_replay.json and --output directory are required");
  const root = path.resolve(__dirname, "../.."), output = path.resolve(args.output);
  const replayPath = path.resolve(args.replay), replaySha256 = await fileSha256(replayPath);
  const start = Number(args.start || 25200), seconds = Number(args.seconds || 40), speed = Number(args.speed || 300);
  const overviewSeconds = Number(args["overview-seconds"] ?? 30);
  if (![start, seconds, speed, overviewSeconds].every(Number.isFinite) || start < 0 || seconds <= 0 || speed <= 0 || overviewSeconds < 0) throw Error("Invalid capture duration, clock or speed");
  const playwrightPath = args.playwright || path.join(root, "output/scenic_browser_check/node_modules/playwright");
  const localBrowsers = path.join(root, "output/scenic_browser_check/browsers");
  if (!process.env.PLAYWRIGHT_BROWSERS_PATH && fs.existsSync(localBrowsers)) process.env.PLAYWRIGHT_BROWSERS_PATH = localBrowsers;
  const {chromium} = require(playwrightPath);
  fs.mkdirSync(output, {recursive: true});
  const assets = new Set(["replay.html", "replay.js", "replay.css", "demand-grid.js"]);
  const server = http.createServer((request, response) => {
    const name = new URL(request.url, "http://localhost").pathname.slice(1) || "replay.html";
    if (!assets.has(name)) { response.writeHead(404); response.end(); return; }
    const file = path.join(__dirname, "web", name);
    response.setHeader("Content-Type", {html: "text/html", css: "text/css", js: "text/javascript"}[name.split(".").at(-1)] + "; charset=utf-8");
    response.setHeader("Cache-Control", "no-store"); response.end(fs.readFileSync(file));
  });
  await new Promise(resolve => server.listen(0, "127.0.0.1", resolve));
  let browser, context;
  try {
    const installedChrome = "C:/Program Files/Google/Chrome/Application/chrome.exe";
    browser = await chromium.launch({headless: true,
      ...(args.browser ? {executablePath: args.browser} : fs.existsSync(installedChrome) ? {executablePath: installedChrome} : {})});
    context = await browser.newContext({viewport: {width: 1920, height: 1080}, deviceScaleFactor: 1,
      recordVideo: {dir: output, size: {width: 1920, height: 1080}}});
    const page = await context.newPage(), errors = [];
    page.on("pageerror", error => errors.push(error.message));
    const recordingBegan = Date.now();
    await page.goto(`http://127.0.0.1:${server.address().port}/replay.html`);
    await page.setInputFiles("#replayFile", replayPath);
    await page.waitForFunction(() => window.TransitReplay.ready || window.TransitReplay.error, undefined, {timeout: 120000});
    if (await page.evaluate(() => window.TransitReplay.error)) throw Error(await page.evaluate(() => window.TransitReplay.error));
    await page.evaluate(({start, speed}) => {
      window.TransitReplay.prepareCapture(); window.TransitReplay.setSpeed(speed); window.TransitReplay.setTime(start);
    }, {start, speed});
    if (args.route) await page.selectOption("#routeSelect", args.route);
    if (args.grid) await page.selectOption("#gridMode", args.grid);
    const contentStartSeconds = (Date.now() - recordingBegan) / 1000;
    await page.screenshot({path: path.join(output, "pickup_comparison.png")});
    const startState = await page.evaluate(() => window.TransitReplay.getState());
    const recordingTiming = await page.evaluate(() => window.TransitReplay.getRecordingTiming());
    await page.waitForTimeout(4000);
    await page.selectOption("#gridMode", "off");
    const overviewSegments = [];
    if (overviewSeconds > 0) {
      const input = JSON.parse(fs.readFileSync(path.resolve(args.replay), "utf8"));
      if (!input.scene.baseline?.service_date) throw Error("Weekday overview requires the recorded service date");
      const date = new Date(`${input.scene.baseline.service_date}T00:00:00Z`);
      const [startHour, startMinute, startSecond] = String(input.scene.baseline.start_time || "00:00:00").split(":").map(Number);
      const startOffset = startHour * 3600 + startMinute * 60 + startSecond;
      const horizon = Math.min(...Object.values(input.scenarios).map(scenario => scenario.frames.at(-1).seconds));
      for (let day = 0; day < Math.ceil((horizon + startOffset) / 86400); day++) {
        const weekday = (date.getUTCDay() + day) % 7;
        const from = Math.max(0, day * 86400 + 21600 - startOffset), to = Math.min(day * 86400 + 68400 - startOffset, horizon);
        if (weekday > 0 && weekday < 6 && from < to) overviewSegments.push({day, from, to});
      }
      for (const segment of overviewSegments) {
        const duration = overviewSeconds / overviewSegments.length;
        segment.video_wall_seconds = duration;
        segment.playback_sim_seconds_per_wall_second = (segment.to - segment.from) / duration;
        await page.evaluate(({segment, duration}) => {
          window.TransitReplay.setTime(segment.from); window.TransitReplay.setSpeed((segment.to - segment.from) / duration);
          document.getElementById("status").textContent = "Weekday overview · 06:00–19:00 only, accelerated. Both maps share the clock; nighttime is skipped between service days.";
          window.TransitReplay.play();
        }, {segment, duration});
        await page.waitForTimeout(duration * 1000);
        await page.evaluate(to => { window.TransitReplay.pause(); window.TransitReplay.setTime(to); }, segment.to);
      }
    }
    const examples = await page.evaluate(() => window.TransitReplay.getFocus().examples);
    const chosen = args.journey === "none" ? null : args.journey && args.journey !== "auto"
      ? examples.find(example => String(example.journey_id) === args.journey)
      : examples.find(example => example.completed_bus_connection && example.motion_evidence_complete);
    if (args.journey === "auto" && !chosen) throw Error("No completed paired journey has two distinct native positions and at least 100 m measured displacement in every ride. Inspect the actual motion audit; do not invent or interpolate motion.");
    if (args.journey && !["auto", "none"].includes(args.journey) && !chosen) throw Error(`Journey ${args.journey} has no matched replay evidence`);
    let focusEvidence = null, focusedPoster = null;
    if (chosen) {
      await page.evaluate(id => window.TransitReplay.focusJourney(id), chosen.journey_id);
      focusEvidence = await page.evaluate(() => window.TransitReplay.getFocus());
      focusEvidence.selected_example = chosen;
      const segmentDuration = seconds / focusEvidence.segments.length;
      for (let index = 0; index < focusEvidence.segments.length; index++) {
        const segment = focusEvidence.segments[index];
        segment.video_wall_seconds = segmentDuration;
        segment.playback_sim_seconds_per_wall_second = (segment.to - segment.from) / segmentDuration;
        await page.evaluate(({segment, segmentDuration, chosen, index}) => {
          window.TransitReplay.setTime(segment.from); window.TransitReplay.setSpeed((segment.to - segment.from) / segmentDuration);
          document.getElementById("status").textContent = index && segment.skipped_wait_seconds > 0
            ? `Clock jump: ${Math.round(segment.skipped_wait_seconds / 60)} minutes of waiting omitted. Original party ${chosen.journey_id}; both scenarios remain on the same clock. No movement is invented.`
            : `Focused example: original party ${chosen.journey_id}. This completed connection illustrates the actual first-mile, bus and last-mile stages; it is not an average journey.`;
        }, {segment, segmentDuration, chosen, index});
        await page.waitForTimeout(1200);
        await page.evaluate(() => window.TransitReplay.play());
        await page.waitForTimeout(segmentDuration * 500);
        const focusFrame = path.join(output, `focused_journey_${index + 1}_midpoint.png`);
        await page.screenshot({path: focusFrame});
        if (!focusedPoster || (await page.locator("#connectingJourney").innerText()).includes("Onboard scheduled bus")) focusedPoster = focusFrame;
        await page.waitForTimeout(segmentDuration * 500);
        await page.evaluate(to => { window.TransitReplay.pause(); window.TransitReplay.setTime(to); }, segment.to);
        await page.screenshot({path: path.join(output, `focused_journey_${index + 1}.png`)});
      }
      focusEvidence.rendered_motion_samples = await page.evaluate(() => window.TransitReplay.getFocus().rendered_motion_samples);
    } else {
    await page.evaluate(({start, speed}) => { window.TransitReplay.setTime(start); window.TransitReplay.setSpeed(speed); }, {start, speed});
    if (args["detail-view"]) {
      const [x, y, scale] = args["detail-view"].split(",").map(Number);
      await page.evaluate(view => window.TransitReplay.setView(view), {x, y, scale});
    }
    await page.evaluate(() => { document.getElementById("status").textContent = "Movement segment · both scenarios show the same simulated time. Positions change only when a measured METS-R frame is reached."; window.TransitReplay.play(); });
    await page.waitForTimeout(seconds * 1000);
    await page.evaluate(() => window.TransitReplay.pause());
    }
    const endState = await page.evaluate(() => window.TransitReplay.getState());
    await page.screenshot({path: path.join(output, "movement_comparison.png")});
    await page.selectOption("#gridMode", "dropoff");
    await page.screenshot({path: path.join(output, "dropoff_comparison.png")});
    await page.waitForTimeout(4000);
    await page.evaluate(() => {
      window.TransitReplay.focusJourney(null);
      window.TransitReplay.fit();
      window.TransitReplay.setTime(window.TransitReplay.getState().horizon);
      document.getElementById("status").textContent = "End of experiment · cumulative microtransit performance across the full paired period. This final results view is a jump from the movement segment.";
    });
    await page.screenshot({path: path.join(output, "final_results.png")});
    await page.waitForTimeout(6000);
    const finalMetrics = await page.locator(".comparison").innerText();
    const video = page.video();
    await page.close(); await context.close(); context = null;
    const destination = path.join(output, "METS-R_Door_to_Door_vs_Connecting.webm");
    await video.saveAs(destination);
    const encoderDirectory = path.join(root, "output/video_encoder/imageio_ffmpeg/binaries");
    const encoder = args.ffmpeg || (fs.existsSync(encoderDirectory) ? path.join(encoderDirectory, fs.readdirSync(encoderDirectory).find(file => /^ffmpeg.*\.exe$/i.test(file)) || "missing") : null);
    let mp4 = null, durationSeconds = null;
    if (encoder && fs.existsSync(encoder)) {
      mp4 = path.join(output, "METS-R_Door_to_Door_vs_Connecting.mp4");
      await runFile(encoder, ["-hide_banner", "-loglevel", "error", "-y", "-i", destination,
        "-c:v", "libx264", "-preset", "medium", "-crf", "20", "-pix_fmt", "yuv420p", "-an", "-movflags", "+faststart", mp4], {windowsHide: true, maxBuffer: 2 * 1024 * 1024});
      try { await runFile(encoder, ["-hide_banner", "-i", mp4], {windowsHide: true}); }
      catch (error) {
        const duration = String(error.stderr).match(/Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)/);
        if (duration) durationSeconds = Number(duration[1]) * 3600 + Number(duration[2]) * 60 + Number(duration[3]);
      }
    }
    const poster = path.join(output, "video_poster.png");
    fs.copyFileSync(focusedPoster || path.join(output, "movement_comparison.png"), poster);
    if (await fileSha256(replayPath) !== replaySha256) throw Error("The paired replay changed during video capture; discard this capture and record the audited artifact again.");
    const metadata = {replay: replayPath, replay_sha256: replaySha256,
      video: destination, webm_sha256: await fileSha256(destination),
      mp4_sha256: mp4 ? await fileSha256(mp4) : null, poster_sha256: await fileSha256(poster),
      simulation_horizon_seconds: startState.horizon, viewport: {width: 1920, height: 1080},
      native_recording_timing: recordingTiming,
      mp4, verified_video_duration_seconds: durationSeconds, poster,
      content_start_seconds: contentStartSeconds, movement_duration_wall_seconds: seconds,
      speed_sim_seconds_per_wall_second: focusEvidence ? null : speed,
      weekday_overview_wall_seconds: overviewSeconds, overview_segments: overviewSegments,
      focused_original_journey: focusEvidence,
      focused_motion_audit: chosen ? {passed: chosen.motion_evidence_complete === true,
        journey_id: chosen.journey_id, requirements: focusEvidence.motion_requirements,
        measured_onboard_motion: chosen.measured_onboard_motion, selection_note: chosen.selection_note} : null,
      focused_render_motion_audit: auditRenderedMotion(focusEvidence),
      start_state: startState, movement_end_state: endState, final_metrics: finalMetrics, browser_errors: errors,
      note: "Screen recording of the METS-R dashboard replay. Actual recorded position frames are held without interpolation."};
    fs.writeFileSync(path.join(output, "capture_manifest.json"), JSON.stringify(metadata, null, 2));
    if (errors.length) throw Error(errors.join("\n"));
    if (args.journey === "auto" && !metadata.focused_render_motion_audit?.passed) throw Error("The captured focus did not visibly render at least two measured locations in every ride. Retain the failed audit and rerecord a slower/detail-focused clip; no interpolated motion is allowed.");
    console.log(JSON.stringify({video: destination, mp4, poster, durationSeconds, manifest: path.join(output, "capture_manifest.json"), contentStartSeconds}));
  } finally {
    if (context) await context.close();
    if (browser) await browser.close();
    await new Promise(resolve => server.close(resolve));
  }
}
if (require.main === module) main().catch(error => { console.error(error.stack || error); process.exitCode = 1; });
module.exports = {auditRenderedMotion};
