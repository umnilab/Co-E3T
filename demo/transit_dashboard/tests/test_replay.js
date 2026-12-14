"use strict";
const assert = require("node:assert/strict");
const test = require("node:test");
const grid = require("../web/demand-grid.js");
const replay = require("../web/replay.js");
const {auditRenderedMotion} = require("../record_comparison.js");

test("pickup/dropoff grids use original passenger denominator and shared spatial bins", () => {
  const stops = [{id: "a", x: -1, y: 0}, {id: "b", x: 999, y: 0}, {id: "c", x: 1000, y: 0}];
  const value = grid.aggregate([{origin: "a", destination: "b", passengers: 2},
    {origin: "b", destination: "c", passengers: 1}, {origin: "b", destination: "a", passengers: 1},
    {origin: "a", destination: "b", passengers: 100, mode: "bus"}], stops, 1000);
  assert.equal(value.totalPassengers, 4);
  assert.deepEqual(value.pickup.map(cell => [cell.key, cell.percentage]), [["-1,0", 50], ["0,0", 50]]);
  assert.deepEqual(value.dropoff.map(cell => [cell.key, cell.percentage]), [["-1,0", 25], ["0,0", 50], ["1,0", 25]]);
  assert.equal(value.maxPercentage, 50);
  for (const kind of ["pickup", "dropoff"]) assert.equal(value[kind].reduce((sum, cell) => sum + cell.percentage, 0), 100);
});

test("unmapped endpoints stay in the denominator and are disclosed", () => {
  const value = grid.aggregate([{origin: "missing", destination: "a", passengers: 3},
    {origin: "a", destination: "a", passengers: 1}], [{id: "a", x: 0, y: 0}], 500);
  assert.equal(value.pickup[0].percentage, 25);
  assert.equal(value.dropoff[0].percentage, 100);
  assert.equal(value.missing.pickup, 3);
  assert.equal(value.missing.dropoff, 0);
});

test("replay chooses only the last actually recorded frame without future positions", () => {
  const frames = [{seconds: 30}, {seconds: 60}, {seconds: 120}];
  assert.equal(replay.frameIndex(frames, 0), -1);
  assert.equal(replay.frameIndex(frames, 59.9), 0);
  assert.equal(replay.frameIndex(frames, 60), 1);
  assert.equal(replay.frameIndex(frames, 119), 1);
  assert.equal(replay.frameIndex(frames, 999), 2);
});

test("replay rejects non-native artifact kind and malformed position clocks", () => {
  assert.throws(() => replay.validate({kind: "preview"}), /native METS-R/);
  const frame = {seconds: 0, taxis: [{id: 1, x: 0, y: 0}], buses: []};
  const data = {kind: "metsr_paired_native_replay", schema_version: 1,
    scene: {roads: [], stops: []}, scenarios: {baseline: {frames: [frame]}, connecting: {frames: [frame]}}};
  assert.equal(replay.validate(data), data);
  data.scenarios.connecting.frames = [frame, {...frame}];
  assert.throws(() => replay.validate(data), /increasing/);
});

test("passenger focus distinguishes waiting, riding, transfers, completed and abandoned clocks", () => {
  const journey = {generated_seconds:100,completed_seconds:900,abandoned_seconds:null,
    legs:[{kind:"access",ready_seconds:100,generated_seconds:100,pickup_seconds:200,completed_seconds:300},
      {kind:"bus",ready_seconds:300,generated_seconds:360,pickup_seconds:500,completed_seconds:700},
      {kind:"egress",ready_seconds:700,generated_seconds:760,pickup_seconds:780,completed_seconds:900}]};
  assert.equal(replay.journeyStage(journey,99).status,"not_requested");
  assert.equal(replay.journeyStage(journey,150).label,"Waiting for first-mile taxi");
  assert.equal(replay.journeyStage(journey,250).label,"Onboard first-mile taxi");
  assert.equal(replay.journeyStage(journey,320).label,"Transfer buffer before scheduled bus");
  assert.equal(replay.journeyStage(journey,400).label,"Waiting for scheduled bus");
  assert.equal(replay.journeyStage(journey,600).label,"Onboard scheduled bus");
  assert.equal(replay.journeyStage(journey,800).label,"Onboard last-mile taxi");
  assert.equal(replay.journeyStage(journey,900).status,"completed");
  assert.equal(replay.journeyStage({...journey,completed_seconds:null,abandoned_seconds:450},500).status,"abandoned");
  assert.equal(replay.journeyStage({...journey,completed_seconds:null,legs:[{kind:"direct",ready_seconds:100,generated_seconds:100,pickup_seconds:null,completed_seconds:null}]},5000).status,"waiting");
});

test("focused video skips only gaps without a recorded ride and discloses clock jumps", () => {
  const segments = replay.focusSegments({baseline:{generated_seconds:100,legs:[{pickup_seconds:200,completed_seconds:500}]},
    connecting:{generated_seconds:100,legs:[{pickup_seconds:160,completed_seconds:250},{pickup_seconds:2000,completed_seconds:2500}]}});
  assert.deepEqual(segments,[{from:70,to:530,skipped_wait_seconds:0},{from:1970,to:2530,skipped_wait_seconds:1440}]);
});

test("video motion audit requires visible changed native coordinates, not panning or another vehicle", () => {
  const focus = {journeys:{baseline:{legs:[{kind:"direct",mode:"taxi",taxi_id:9,request_id:1,pickup_seconds:100,completed_seconds:300}]}},
    rendered_motion_samples:[{scenario:"baseline",request_id:1,vehicle_id:9,frame_seconds:120,x:0,y:0,canvas_x:50,canvas_y:150,visible:true},
      {scenario:"baseline",request_id:1,vehicle_id:9,frame_seconds:180,x:0,y:0,canvas_x:100,canvas_y:150,visible:true}]};
  assert.equal(auditRenderedMotion(focus).passed,false);
  focus.rendered_motion_samples[1].x=200;
  assert.equal(auditRenderedMotion(focus).passed,true);
  assert.equal(auditRenderedMotion(focus).checks[0].distinct_measured_coordinates,2);
  focus.rendered_motion_samples[1].vehicle_id=10;
  assert.equal(auditRenderedMotion(focus).passed,false);
  focus.rendered_motion_samples[1].vehicle_id=9;
  focus.rendered_motion_samples[1].visible=false;
  assert.equal(auditRenderedMotion(focus).passed,false);
});
