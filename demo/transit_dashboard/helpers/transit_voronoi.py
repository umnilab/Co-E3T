"""Conceptual demand catchments for display, independent of native service zones.

Cells use Euclidean distance in the dashboard's projected metre coordinates,
clipped to a rectangle. They never alter requests, routing, or deployment.
"""
from __future__ import annotations

import hashlib
import json
import math
import threading


DESCRIPTION = ("Conceptual catchments around microtransit demand-zone centers, using projected "
               "straight-line distance. These are not road-travel catchments or native/administrative service boundaries.")


def _centers(stops):
    groups, source_count, invalid = {}, 0, 0
    for stop in stops:
        if stop.get("kind") != "paratransit":
            continue
        source_count += 1
        try:
            if isinstance(stop["x"], bool) or isinstance(stop["y"], bool):
                raise ValueError("Boolean coordinate")
            point = (float(stop["x"]), float(stop["y"]))
            if not all(math.isfinite(value) for value in point):
                raise ValueError("Nonfinite coordinate")
            identifier = str(stop["id"])
        except (KeyError, TypeError, ValueError):
            invalid += 1
            continue
        groups.setdefault(point, []).append(identifier)
    centers = tuple((point, tuple(sorted(ids))) for point, ids in sorted(groups.items()))
    return centers, source_count, invalid


def _bounds(points):
    result = [math.inf, math.inf, -math.inf, -math.inf]
    for x, y in points:
        result[0], result[1] = min(result[0], x), min(result[1], y)
        result[2], result[3] = max(result[2], x), max(result[3], y)
    if not math.isfinite(result[0]):
        return None
    # A zero-width network or one demand point still needs a bounded display.
    for axis in (0, 1):
        if result[axis + 2] == result[axis]:
            result[axis] -= 100
            result[axis + 2] += 100
    return tuple(result)


def _clip(polygon, center, other):
    """Clip a convex polygon to points no farther from center than other."""
    dx, dy = other[0] - center[0], other[1] - center[1]
    middle_x, middle_y = center[0] + dx / 2, center[1] + dy / 2
    def signed(point):
        return (point[0] - middle_x) * dx + (point[1] - middle_y) * dy
    clipped = []
    previous, previous_value = polygon[-1], signed(polygon[-1])
    for current in polygon:
        current_value = signed(current)
        if (previous_value <= 0) != (current_value <= 0):
            fraction = previous_value / (previous_value - current_value)
            clipped.append((previous[0] + fraction * (current[0] - previous[0]),
                            previous[1] + fraction * (current[1] - previous[1])))
        if current_value <= 0:
            clipped.append(current)
        previous, previous_value = current, current_value
    return clipped


def _neighbors(points):
    if len(points) > 3:
        import numpy as np
        from scipy.spatial import QhullError, Voronoi
        # Translation/scaling avoids large squared coordinates in Qhull.
        data = np.asarray(points, dtype=float)
        data = (data - data.mean(axis=0)) / max(float(np.ptp(data, axis=0).max()), 1)
        try:
            result = [set() for _ in points]
            for first, second in Voronoi(data).ridge_points:
                result[first].add(int(second))
                result[second].add(int(first))
            if all(result):
                return result, "voronoi_neighbors"
        except QhullError:
            pass
    # Exact half-plane intersection is also valid for one/two/collinear points.
    return [set(range(len(points))) - {index} for index in range(len(points))], "all_pairs"


def build_service_zones(stops, bounds=None, *, bounds_basis=None):
    """Return finite polygon cells; coincident centers share one cell and IDs."""
    centers, source_count, invalid = _centers(stops)
    return _build(centers, source_count, invalid, bounds, bounds_basis)


def _build(centers, source_count, invalid, bounds, bounds_basis):
    points = [point for point, _ in centers]
    if bounds is not None:
        if len(bounds) != 4 or not all(math.isfinite(float(value)) for value in bounds):
            raise ValueError("Service-zone bounds must contain four finite coordinates")
        bounds = tuple(float(value) for value in bounds)
        if bounds[0] >= bounds[2] or bounds[1] >= bounds[3]:
            raise ValueError("Service-zone bounds must have positive width and height")
    else:
        bounds = _bounds(points)
    result = {"schema_version": 1, "kind": "microtransit_service_zones",
              "basis": "projected_euclidean_voronoi", "description": DESCRIPTION,
              "bounds": bounds, "bounds_basis": bounds_basis or "demand_center_extent",
              "source_center_count": source_count, "unique_center_count": len(points),
              "duplicate_center_count": source_count - invalid - len(points),
              "excluded_invalid_centers": invalid, "cells": []}
    identity = json.dumps([centers, source_count, invalid, bounds], separators=(",", ":"))
    result["geometry_sha256"] = hashlib.sha256(identity.encode()).hexdigest()
    if not points:
        return result
    neighbors, method = _neighbors(points)
    result["construction"] = method
    west, south, east, north = bounds
    for index, (point, identifiers) in enumerate(centers):
        polygon = [(west, south), (east, south), (east, north), (west, north)]
        for neighbor in sorted(neighbors[index]):
            polygon = _clip(polygon, point, points[neighbor])
            if not polygon:
                break
        # Remove repeated vertices produced when a bisector hits a corner.
        polygon = [vertex for i, vertex in enumerate(polygon) if vertex != polygon[i - 1]]
        if len(polygon) < 3:
            continue
        result["cells"].append({"id": identifiers[0], "source_ids": list(identifiers),
            "center": point, "polygon": [*polygon, polygon[0]], "bounds": _bounds(polygon)})
    return result


class ServiceZoneCache:
    """Cache a serialized display response; geometry never touches the simulator.

    Road geometry is immutable for a dashboard server. Replacing its list updates
    the bounding extent; every request checks all demand-center coordinates.
    """
    def __init__(self):
        self._lock = threading.Lock()
        self._roads = None
        self._bounds = None
        self._key = None
        self._response = None

    def response(self, stops, roads):
        centers, source_count, invalid = _centers(stops)
        with self._lock:
            if roads is not self._roads:
                points = ((float(point[0]), float(point[1])) for road in roads
                          for point in road.get("shape", [])
                          if len(point) >= 2 and all(math.isfinite(float(value)) for value in point[:2]))
                self._bounds = _bounds(points)
                self._roads = roads
            key = centers, source_count, invalid, self._bounds
            if key != self._key:
                geometry = _build(centers, source_count, invalid, self._bounds,
                                  "network_extent" if self._bounds else "demand_center_extent")
                self._response = json.dumps(geometry, allow_nan=False, separators=(",", ":")).encode()
                self._key = key
            return self._response
