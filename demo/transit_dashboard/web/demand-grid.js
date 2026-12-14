/* Equal-area projected-metre grids. Original passengers are the denominator. */
(function (root, factory) {
  const api = factory();
  if (typeof module === "object" && module.exports) module.exports = api;
  else root.TransitDemandGrid = api;
})(typeof globalThis !== "undefined" ? globalThis : this, function () {
  "use strict";
  function aggregate(events, stops, cellMeters = 1000) {
    if (!Number.isFinite(cellMeters) || cellMeters <= 0) throw Error("Grid cell size must be positive");
    const lookup = new Map(stops.map(stop => [stop.id, stop]));
    const maps = {pickup: new Map(), dropoff: new Map()};
    const missing = {pickup: 0, dropoff: 0};
    let total = 0, requests = 0;
    for (const event of events || []) {
      if (event.mode && event.mode !== "taxi") continue;
      const passengers = Number(event.passengers ?? 1);
      if (!Number.isFinite(passengers) || passengers <= 0) continue;
      total += passengers; requests++;
      for (const [kind, field] of [["pickup", "origin"], ["dropoff", "destination"]]) {
        const stop = lookup.get(event[field]);
        if (!stop || !Number.isFinite(stop.x) || !Number.isFinite(stop.y)) { missing[kind] += passengers; continue; }
        const column = Math.floor(stop.x / cellMeters), row = Math.floor(stop.y / cellMeters);
        const key = `${column},${row}`;
        if (!maps[kind].has(key)) maps[kind].set(key, {key, column, row, passengers: 0,
          bounds: [column * cellMeters, row * cellMeters, (column + 1) * cellMeters, (row + 1) * cellMeters]});
        maps[kind].get(key).passengers += passengers;
      }
    }
    const grid = {cellMeters, totalPassengers: total, requests, missing, maxPercentage: 0};
    for (const kind of ["pickup", "dropoff"]) {
      grid[kind] = [...maps[kind].values()].sort((a, b) => a.column - b.column || a.row - b.row)
        .map(cell => ({...cell, percentage: total ? 100 * cell.passengers / total : 0}));
      for (const cell of grid[kind]) grid.maxPercentage = Math.max(grid.maxPercentage, cell.percentage);
    }
    return grid;
  }
  function color(percentage, maximum) {
    const ratio = maximum > 0 ? Math.sqrt(Math.max(0, Math.min(1, percentage / maximum))) : 0;
    const low = [224, 239, 236], high = [15, 111, 103];
    return `rgb(${low.map((v, i) => Math.round(v + ratio * (high[i] - v))).join(",")})`;
  }
  function label(percentage) {
    return percentage > 0 && percentage < 0.1 ? "<0.1%" : `${percentage.toFixed(1)}%`;
  }
  function draw(ctx, grid, kind, project, viewport, labels = true) {
    if (!grid || !grid[kind]) return;
    const [west, south, east, north] = viewport;
    ctx.save();
    for (const cell of grid[kind]) {
      const [x0, y0, x1, y1] = cell.bounds;
      if (x1 < west || x0 > east || y1 < south || y0 > north) continue;
      const a = project([x0, y1]), b = project([x1, y0]);
      const width = b[0] - a[0], height = b[1] - a[1];
      ctx.fillStyle = color(cell.percentage, grid.maxPercentage);
      ctx.fillRect(a[0], a[1], width, height);
      ctx.strokeStyle = "rgba(255,255,255,0.65)"; ctx.lineWidth = 0.65;
      ctx.strokeRect(a[0], a[1], width, height);
      if (labels && width >= 43 && height >= 23) {
        ctx.font = "600 11px Segoe UI"; ctx.textAlign = "center"; ctx.textBaseline = "middle";
        ctx.fillStyle = cell.percentage > grid.maxPercentage * .42 ? "#ffffff" : "#183e39";
        ctx.fillText(label(cell.percentage), (a[0] + b[0]) / 2, (a[1] + b[1]) / 2);
      }
    }
    ctx.restore();
  }
  function drawOrientation(ctx, pixelsPerMeter, width, height, top = false) {
    if (!Number.isFinite(pixelsPerMeter) || pixelsPerMeter <= 0) return;
    const target = 85 / pixelsPerMeter, power = Math.pow(10, Math.floor(Math.log10(target)));
    const length = [1, 2, 5, 10].filter(step => step * power <= target).at(-1) * power;
    const pixels = length * pixelsPerMeter, left = width - 144, y = top ? 66 : height - 58;
    ctx.save(); ctx.fillStyle = "#fffffff0"; ctx.fillRect(left, y, 132, 47);
    ctx.fillStyle = "#526f63"; ctx.font = "10px Segoe UI"; ctx.textAlign = "left"; ctx.textBaseline = "middle";
    ctx.fillText("North ↑   East →", left + 9, y + 10);
    ctx.strokeStyle = "#526f63"; ctx.lineWidth = 1.5; ctx.setLineDash([]); ctx.beginPath();
    ctx.moveTo(left + 9, y + 23); ctx.lineTo(left + 9 + pixels, y + 23);
    ctx.moveTo(left + 9, y + 20); ctx.lineTo(left + 9, y + 26);
    ctx.moveTo(left + 9 + pixels, y + 20); ctx.lineTo(left + 9 + pixels, y + 26); ctx.stroke();
    ctx.fillText(length >= 1000 ? `${length / 1000} km` : `${length} m`, left + 9, y + 36);
    ctx.restore();
  }
  return {aggregate, color, label, draw, drawOrientation};
});
