"""Geometry evidence for comparing a proposed stop with the current plan.

This is a screening aid, not a safety or accessibility certification. SUMO
edge geometry gives distances and directed reachability; CARLA adds visual
inspection and sidewalk/junction metadata when a live renderer is attached.
"""
from __future__ import annotations

import math
from collections import deque


def _coordinate(value, name):
    if isinstance(value, bool):
        raise ValueError(f"{name} must be a finite coordinate")
    try:
        value = float(value)
    except (TypeError, ValueError, OverflowError):
        raise ValueError(f"{name} must be a finite coordinate") from None
    if not math.isfinite(value):
        raise ValueError(f"{name} must be a finite coordinate")
    return value


def _projection(x, y, shape):
    """Return distance, snapped x/y, and distance along a polyline."""
    best, along = None, 0.0
    for a, b in zip(shape, shape[1:]):
        dx, dy = b[0] - a[0], b[1] - a[1]
        length = math.hypot(dx, dy)
        t = max(0.0, min(1.0, ((x - a[0]) * dx + (y - a[1]) * dy) / length ** 2)) if length else 0.0
        px, py = a[0] + t * dx, a[1] + t * dy
        result = (math.hypot(x - px, y - py), px, py, along + t * length)
        if best is None or result[0] < best[0]:
            best = result
        along += length
    if best is None:
        raise ValueError("Stop road must have at least two shape points")
    return (*best, along)


def _reachable(source, target, roads):
    if source == target:
        return True
    pending, visited = deque([source]), {source}
    while pending:
        for following in roads[pending.popleft()].get("next", []):
            if following == target:
                return True
            if following in roads and following not in visited:
                visited.add(following)
                pending.append(following)
    return False


def assess_stop_site(roads, stops, lines, *, stop_id, x, y, road_id=None, closed_routes=False):
    """Screen a replacement location without mutating the plan or simulators.

    The baseline is the named stop's location in the current plan at evaluation
    time. x/y are METS-R projected meters, with SUMO's netOffset removed.
    Explicit road IDs are honored; otherwise the nearest eligible edge is used.
    closed_routes checks last-to-first legs for Town12's fixed circular paths;
    ordinary directional service checks only the preceding and following stops.
    """
    x, y = _coordinate(x, "x"), _coordinate(y, "y")
    by_id = {str(stop["id"]): stop for stop in stops}
    stop_id = str(stop_id)
    if stop_id not in by_id:
        raise ValueError(f"Unknown stop: {stop_id}")
    road_index = {str(road["id"]): road for road in roads}
    if road_id is not None and str(road_id) not in road_index:
        raise ValueError(f"Unknown candidate road: {road_id}")
    choices = ([road_index[str(road_id)]] if road_id is not None else
               [road for road in roads if road.get("stop_eligible", False)])
    if not choices:
        raise ValueError("No connected stop roads are available for this candidate")
    projected = [(_projection(x, y, road["shape"]), str(road["id"]), road) for road in choices]
    (distance, px, py, position, length), _, road = min(projected, key=lambda item: (item[0][0], item[1]))
    baseline = by_id[stop_id]
    baseline_point = {key: baseline[key] for key in ("x", "y", "road_id")}
    candidate = {"x": px, "y": py, "road_id": road["id"]}
    nearest = min((math.hypot(px - stop["x"], py - stop["y"]) for stop in stops
                   if str(stop["id"]) != stop_id), default=None)
    original_road = road_index[str(baseline["road_id"])]
    original_snap, _, _, original_position, original_length = _projection(
        baseline["x"], baseline["y"], original_road["shape"])
    baseline_metrics = {
        "relocation_m": 0.0, "road_snap_m": original_snap,
        "road_end_distance_m": min(original_position, original_length - original_position),
        "nearest_stop_m": min((math.hypot(baseline["x"] - stop["x"], baseline["y"] - stop["y"])
                              for stop in stops if str(stop["id"]) != stop_id), default=None)}
    topology = all("next" in item for item in roads)
    checks = [{"label": "Connected stop road", "status": "pass" if road.get("stop_eligible") else "fail",
               "detail": "Road has incoming and outgoing connections." if road.get("stop_eligible") else
                         "Road lacks incoming or outgoing connections; it cannot be used as a stop."}]
    connections = []
    for line in lines:
        ids = [str(identifier) for identifier in line["stops"]]
        if stop_id not in ids or len(ids) < 2:
            continue
        index = ids.index(stop_id)
        legs = []
        if index > 0 or closed_routes:
            legs.append(("arrival", by_id[ids[index - 1]]["road_id"], road["id"]))
        if index < len(ids) - 1 or closed_routes:
            legs.append(("departure", road["id"], by_id[ids[(index + 1) % len(ids)]]["road_id"]))
        for direction, source, target in legs:
            reached = _reachable(source, target, road_index) if topology else None
            connections.append({"line_id": line["id"], "direction": direction,
                                "from_road": source, "to_road": target, "reachable": reached})
    reachable = all(item["reachable"] for item in connections) if topology and connections else None
    checks.append({"label": "Bus route continuity", "status": "unknown" if reachable is None else
                   ("pass" if reachable else "fail"),
                   "detail": (("Directed paths exist for all affected line legs" +
                               (", including each return leg." if closed_routes else "."))
                              if reachable else "An affected line cannot reach or leave this candidate."
                              if reachable is False else "Directed connectivity is unavailable for this schematic or unserved stop.")})
    return {"stop_id": stop_id, "stop_name": baseline.get("name", stop_id),
            "baseline": baseline_point, "candidate": candidate, "requested": {"x": x, "y": y},
            "baseline_metrics": baseline_metrics,
            "metrics": {"relocation_m": math.hypot(px - baseline["x"], py - baseline["y"]),
                        "road_snap_m": distance, "road_end_distance_m": min(position, length - position),
                        "nearest_stop_m": nearest},
            "checks": checks, "route_connections": connections,
            "eligible": bool(road.get("stop_eligible")) and reachable is not False,
            "notes": ["Distances use projected map meters. Nearest-stop spacing is straight-line distance.",
                      "Road-end distance is measured along the SUMO edge; it is not verified intersection clearance.",
                      "Inspect curb access, crossings, visibility and queue space in CARLA; no safety score is inferred."]}
