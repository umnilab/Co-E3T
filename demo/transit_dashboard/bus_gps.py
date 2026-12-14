"""Reconstruct bounded observed bus service from MAX AVL and matching GTFS.

GPS observation times, not the polling clock or the GTFS timetable, determine
replay events. Stop visits are geographic evidence, not passenger counts. Gaps
are split, and no missing trip/stop time is filled from the published timetable.
The raw driver's name and other staff fields are deliberately never retained.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
import csv
import hashlib
import json
import math
from pathlib import Path
import re
from zoneinfo import ZoneInfo

import numpy as np


TIMEZONE = "America/Chicago"
ALGORITHM_VERSION = "max_avl_observed_v1"
GPS_DATE = re.compile(r"^/Date\((-?\d+)([+-]\d{4})?\)/$")


@dataclass(frozen=True)
class Settings:
    max_staleness_seconds: float = 120.0
    max_interpolation_gap_seconds: float = 90.0
    max_implied_speed_mps: float = 45.0
    stop_radius_m: float = 45.0
    interpolation_radius_m: float = 25.0
    max_interpolation_distance_m: float = 500.0
    stationary_speed_mph: float = 3.0
    minimum_run_points: int = 3
    minimum_stop_events: int = 2
    max_stop_snap_m: float = 500.0

    def __post_init__(self):
        for key, value in self.__dict__.items():
            if isinstance(value, bool) or not math.isfinite(value) or value <= 0:
                raise ValueError(f"{key} must be finite and positive")


def sha256_file(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def source_record(path):
    path = Path(path)
    return {"filename": path.name, "source_path": str(path.resolve()),
            "size_bytes": path.stat().st_size, "sha256": sha256_file(path)}


def parse_gps_time(value):
    """The .NET epoch is UTC; its suffix documents the local UTC offset."""
    match = GPS_DATE.fullmatch(value.strip())
    if match is None:
        raise ValueError("Invalid LastUpdated .NET timestamp")
    return int(match.group(1)) / 1000.0, match.group(2)


def parse_poll_time(value):
    timestamp = datetime.fromisoformat(value)
    # Verified against LastUpdated: naive collection timestamps are UTC.
    return timestamp.replace(tzinfo=timezone.utc).timestamp() if timestamp.tzinfo is None else timestamp.timestamp()


def read_table(path):
    with Path(path).open(newline="", encoding="utf-8-sig") as stream:
        reader = csv.DictReader(stream)
        if Path(path).name == "shapes.txt" and reader.fieldnames and reader.fieldnames[0] == ")shape_id":
            # The supplied 2025 feed has this exact malformed header. Preserve
            # its source hash and declare this narrow repair in the bundle.
            reader.fieldnames[0] = "shape_id"
        return list(reader)


def service_ids_on(day, calendars, exceptions):
    compact = day.strftime("%Y%m%d")
    weekday = day.strftime("%A").lower()
    active = {row["service_id"] for row in calendars
              if row["start_date"] <= compact <= row["end_date"] and row[weekday] == "1"}
    for row in exceptions:
        if row["date"] == compact:
            if row["exception_type"] == "1":
                active.add(row["service_id"])
            elif row["exception_type"] == "2":
                active.discard(row["service_id"])
    return active


def load_gtfs(folder, project):
    folder = Path(folder)
    filenames = ("agency.txt", "routes.txt", "trips.txt", "stops.txt", "stop_times.txt", "calendar.txt", "calendar_dates.txt", "shapes.txt")
    tables = {name: read_table(folder / name) for name in filenames}
    with (folder / "shapes.txt").open(encoding="utf-8-sig") as stream:
        repair_shape_header = stream.readline().split(",", 1)[0] == ")shape_id"
    agency_timezone = tables["agency.txt"][0]["agency_timezone"]
    if agency_timezone != TIMEZONE:
        raise ValueError(f"Expected {TIMEZONE} GTFS, got {agency_timezone}")
    stops = {}
    for row in tables["stops.txt"]:
        longitude, latitude = float(row["stop_lon"]), float(row["stop_lat"])
        x, y = project(longitude, latitude)
        stops[row["stop_id"]] = {"id": "gtfs-" + row["stop_id"], "source_stop_id": row["stop_id"],
            "name": row["stop_name"], "longitude": longitude, "latitude": latitude,
            "gps_x": x, "gps_y": y}
    stop_times = defaultdict(list)
    for row in tables["stop_times.txt"]:
        stop_times[row["trip_id"]].append((int(row["stop_sequence"]), row["stop_id"]))
    routes = {row["route_id"]: row for row in tables["routes.txt"]}
    patterns, trips, exact, by_route = {}, {}, defaultdict(list), defaultdict(list)
    for row in tables["trips.txt"]:
        sequence = tuple(stop for _, stop in sorted(stop_times[row["trip_id"]]))
        if len(sequence) < 2 or any(stop not in stops for stop in sequence):
            continue
        signature = json.dumps([row["route_id"], row["direction_id"], sequence], separators=(",", ":"))
        identifier = "gps-" + row["route_id"] + "-" + row["direction_id"] + "-" + hashlib.sha256(signature.encode()).hexdigest()[:10]
        if identifier not in patterns:
            route = routes[row["route_id"]]
            patterns[identifier] = {"id": identifier, "route_id": row["route_id"],
                "route_short_name": route["route_short_name"], "name": route["route_short_name"] + " " + route["route_long_name"],
                "direction_id": row["direction_id"], "stops": ["gtfs-" + stop for stop in sequence],
                "source_stop_ids": list(sequence), "shape_ids": [], "source_trip_ids": []}
            by_route[row["route_id"]].append(identifier)
        pattern = patterns[identifier]
        pattern["source_trip_ids"].append(row["trip_id"])
        if row.get("shape_id") not in pattern["shape_ids"]:
            pattern["shape_ids"].append(row.get("shape_id"))
        trips[row["trip_id"]] = {**row, "pattern_id": identifier}
        token = re.match(r"^t([0-9a-fA-F]+)-", row["trip_id"])
        if token:
            exact[row["route_id"], row["block_id"], str(int(token.group(1), 16))].append(trips[row["trip_id"]])
    shapes = defaultdict(list)
    for row in tables["shapes.txt"]:
        x, y = project(float(row["shape_pt_lon"]), float(row["shape_pt_lat"]))
        shapes[row["shape_id"]].append((int(row["shape_pt_sequence"]), [round(x, 3), round(y, 3)]))
    return {"stops": stops, "patterns": patterns, "trips": trips, "exact": exact, "by_route": by_route,
        "shapes": {key: [xy for _, xy in sorted(rows)] for key, rows in shapes.items()},
        "calendars": tables["calendar.txt"], "exceptions": tables["calendar_dates.txt"],
        "header_repairs": [{"file": "shapes.txt", "source_header": ")shape_id", "prepared_header": "shape_id"}] if repair_shape_header else [],
        "sources": [source_record(folder / name) for name in filenames], "timezone": agency_timezone}


def clean_gps(csv_path, project, settings=Settings()):
    """Stream the source; retain minimal unique observations per vehicle."""
    vehicles = defaultdict(dict)
    counts = Counter()
    seen_daily = defaultdict(set)
    raw_daily = Counter()
    routes = Counter()
    lags = []
    offsets = Counter()
    poll_min = gps_min = math.inf
    poll_max = gps_max = -math.inf
    local_zone = ZoneInfo(TIMEZONE)
    with Path(csv_path).open(newline="", encoding="utf-8-sig") as stream:
        for row in csv.DictReader(stream):
            counts["raw_rows"] += 1
            try:
                epoch, offset = parse_gps_time(row["LastUpdated"])
                poll = parse_poll_time(row["timestamp"])
                longitude, latitude = float(row["Longitude"]), float(row["Latitude"])
                speed = float(row["Speed"] or 0)
                if not all(math.isfinite(number) for number in (epoch, poll, longitude, latitude, speed)):
                    raise ValueError("Nonfinite source value")
                vehicle = row["VehicleId"].strip()
                if not vehicle:
                    raise ValueError("Missing vehicle identifier")
            except (ValueError, KeyError, TypeError, OverflowError):
                counts["excluded_invalid_fields"] += 1
                continue
            local = datetime.fromtimestamp(epoch, timezone.utc).astimezone(local_zone)
            day = local.date().isoformat()
            seen_daily[day].add(vehicle)
            raw_daily[day] += 1
            routes[row["RouteId"]] += 1
            offsets[offset or "unspecified"] += 1
            poll_min, poll_max = min(poll_min, poll), max(poll_max, poll)
            gps_min, gps_max = min(gps_min, epoch), max(gps_max, epoch)
            lag = poll - epoch
            lags.append(lag)
            if row.get("GPSStatus") != "2" or row.get("CommStatus") != "GOOD":
                counts["excluded_bad_gps_or_communications"] += 1
                continue
            if lag > settings.max_staleness_seconds or lag < -5:
                counts["excluded_stale_or_future_observation"] += 1
                continue
            if not -87.5 < longitude < -86 or not 32.8 < latitude < 34.3:
                counts["excluded_outside_birmingham_bounds"] += 1
                continue
            x, y = project(longitude, latitude)
            point = {"epoch": epoch, "x": x, "y": y, "longitude": longitude, "latitude": latitude,
                "route_id": row["RouteId"], "direction": row["Direction"], "block_id": row["BlockFareboxId"],
                "trip_id": row["TripId"], "run_id": row["RunId"], "speed_mph": speed,
                "reported_stop_id": row["StopId"], "poll_epoch": poll}
            previous = vehicles[vehicle].get(epoch)
            if previous is not None:
                counts["duplicate_vehicle_observation_time"] += 1
                if (previous["longitude"], previous["latitude"]) != (longitude, latitude):
                    counts["duplicate_timestamp_coordinate_conflict"] += 1
                continue
            vehicles[vehicle][epoch] = point
    points = {vehicle: sorted(observations.values(), key=lambda point: point["epoch"])
              for vehicle, observations in sorted(vehicles.items())}
    counts["unique_retained_observations"] = sum(map(len, points.values()))
    return points, {"counts": dict(counts), "raw_rows_by_local_date": dict(sorted(raw_daily.items())),
        "seen_vehicle_ids_by_local_date": {day: sorted(ids) for day, ids in sorted(seen_daily.items())},
        "source_route_row_counts": dict(sorted(routes.items())), "source_utc_offset_counts": dict(offsets),
        "poll_minus_gps_seconds": quantiles(lags), "first_poll_epoch": poll_min, "last_poll_epoch": poll_max,
        "first_gps_epoch": gps_min, "last_gps_epoch": gps_max}


def quantiles(values):
    if not values:
        return {"count": 0}
    ordered = sorted(values)
    return {"count": len(ordered), "minimum": ordered[0], "median": float(np.median(ordered)),
        "p90": ordered[max(0, math.ceil(.9 * len(ordered)) - 1)], "maximum": ordered[-1]}


def observed_activity_bins(points_by_vehicle, minutes=30):
    """Unique vehicles with fresh retained GPS within each half-open time bin.

    An empty bin means no observations, not proof of no service. These counts
    are not simultaneous active fleet counts or the complete agency inventory.
    """
    width = minutes * 60
    bins = defaultdict(lambda: {"vehicles": set(), "routes": set(), "points": 0})
    for vehicle, points in points_by_vehicle.items():
        for point in points:
            beginning = math.floor(point["epoch"] / width) * width
            bucket = bins[beginning]
            bucket["vehicles"].add(vehicle)
            bucket["routes"].add(point["route_id"])
            bucket["points"] += 1
    if not bins:
        return []
    result = []
    for beginning in range(int(min(bins)), int(max(bins)) + width, width):
        bucket = bins.get(beginning)
        local = datetime.fromtimestamp(beginning, timezone.utc).astimezone(ZoneInfo(TIMEZONE))
        result.append({"start_epoch": beginning, "end_epoch": beginning + width,
            "start_local": local.isoformat(), "date": local.date().isoformat(), "bin_minutes": minutes,
            "has_gps_observations": bucket is not None,
            "observed_vehicle_count": len(bucket["vehicles"]) if bucket else 0,
            "observed_vehicle_ids": sorted(bucket["vehicles"]) if bucket else [],
            "observed_route_ids": sorted(bucket["routes"]) if bucket else [],
            "retained_gps_points": bucket["points"] if bucket else 0})
    return result


def split_vehicle_points(points, settings=Settings()):
    segments, current, reasons = [], [], Counter()
    for point in points:
        reason = None
        if current:
            previous = current[-1]
            dt = point["epoch"] - previous["epoch"]
            if dt <= 0:
                raise ValueError("Vehicle observations must have strictly increasing times")
            if dt > settings.max_interpolation_gap_seconds:
                reason = "observation_gap"
            elif math.hypot(point["x"] - previous["x"], point["y"] - previous["y"]) / dt > settings.max_implied_speed_mps:
                reason = "implausible_spatial_jump"
            elif any(point[key] != previous[key] for key in ("route_id", "direction", "block_id", "trip_id")):
                reason = "source_trip_or_direction_change"
        if reason:
            segments.append(current)
            reasons[reason] += 1
            current = []
        current.append(point)
    if current:
        segments.append(current)
    return segments, reasons


def infer_stop_events(points, stop_sequence, settings=Settings()):
    """Geographic visits in route order, with explicit observation brackets.

    An observed stationary cluster supports dwell between its first and last
    nearby samples. A moving visit or short segment crossing supports only an
    instantaneous passage estimate. Neither method fills unobserved stops.
    """
    if len(points) < 2:
        return []
    xy = np.asarray([[point["x"], point["y"]] for point in points], dtype=float)
    times = np.asarray([point["epoch"] for point in points], dtype=float)
    velocities = xy[1:] - xy[:-1]
    length2 = np.sum(velocities * velocities, axis=1)
    duration = times[1:] - times[:-1]
    segment_ok = (duration > 0) & (duration <= settings.max_interpolation_gap_seconds) & (length2 <= settings.max_interpolation_distance_m ** 2)
    previous_departure = -math.inf
    events = []
    cumulative = np.concatenate(([0.0], np.cumsum(np.sqrt(length2))))
    for index, stop in enumerate(stop_sequence):
        target = np.asarray([stop["gps_x"], stop["gps_y"]])
        distance = np.sqrt(np.sum((xy - target) ** 2, axis=1))
        close = np.flatnonzero(distance <= settings.stop_radius_m)
        candidates = []
        groups = np.split(close, np.flatnonzero(np.diff(close) != 1) + 1) if len(close) else []
        for group in groups:
            first, last = int(group[0]), int(group[-1])
            closest = int(group[np.argmin(distance[group])])
            stationary = [int(i) for i in group if points[int(i)]["speed_mph"] <= settings.stationary_speed_mph]
            if len(stationary) >= 2 and times[stationary[-1]] > times[stationary[0]]:
                arrival, departure = float(times[stationary[0]]), float(times[stationary[-1]])
                method = "near_stop_stationary_observations"
                first, last = stationary[0], stationary[-1]
            else:
                arrival = departure = float(times[closest])
                method = "nearest_observed_passage"
                first = last = closest
            lower = float(times[first - 1]) if first else float(times[first])
            upper = float(times[last + 1]) if last + 1 < len(times) else float(times[last])
            candidates.append({"arrival_epoch": arrival, "departure_epoch": departure,
                "arrival_lower_epoch": lower, "arrival_upper_epoch": arrival,
                "departure_lower_epoch": departure, "departure_upper_epoch": upper,
                "method": method, "min_distance_m": float(distance[closest])})
        # Short bracketed passages recover stops between periodic GPS reports.
        fraction = np.divide(np.sum((target - xy[:-1]) * velocities, axis=1), length2,
                             out=np.zeros_like(length2), where=length2 > 0)
        fraction = np.clip(fraction, 0, 1)
        projections = xy[:-1] + fraction[:, None] * velocities
        cross_distance = np.sqrt(np.sum((projections - target) ** 2, axis=1))
        crossing = np.flatnonzero(segment_ok & (length2 > 0) & (fraction > 0) & (fraction < 1)
                                 & (cross_distance <= settings.interpolation_radius_m))
        for segment in crossing:
            timestamp = float(times[segment] + fraction[segment] * duration[segment])
            # Prefer actual nearby samples when this crossing belongs to that visit.
            if any(event["arrival_lower_epoch"] <= timestamp <= event["departure_upper_epoch"] for event in candidates):
                continue
            candidates.append({"arrival_epoch": timestamp, "departure_epoch": timestamp,
                "arrival_lower_epoch": float(times[segment]), "arrival_upper_epoch": float(times[segment + 1]),
                "departure_lower_epoch": float(times[segment]), "departure_upper_epoch": float(times[segment + 1]),
                "method": "short_segment_interpolated_passage", "min_distance_m": float(cross_distance[segment])})
        valid = [event for event in candidates if event["arrival_epoch"] > previous_departure + .001]
        if not valid:
            continue
        event = min(valid, key=lambda event: (event["arrival_epoch"], event["min_distance_m"]))
        event.update(stop_id=stop["id"], pattern_index=index)
        event["cumulative_distance_m"] = float(np.interp(event["arrival_epoch"], times, cumulative))
        event["arrival_cumulative_distance_m"] = event["cumulative_distance_m"]
        event["departure_cumulative_distance_m"] = float(np.interp(event["departure_epoch"], times, cumulative))
        events.append(event)
        previous_departure = event["departure_epoch"]
    return events


def match_segment(points, gtfs, settings=Settings()):
    first = points[0]
    local = datetime.fromtimestamp(first["epoch"], timezone.utc).astimezone(ZoneInfo(TIMEZONE))
    active = service_ids_on(local.date(), gtfs["calendars"], gtfs["exceptions"])
    exact = [trip for trip in gtfs["exact"].get((first["route_id"], first["block_id"], first["trip_id"]), [])
             if trip["service_id"] in active]
    candidates = sorted({trip["pattern_id"] for trip in exact})
    method = "route_block_trip_token_and_calendar"
    if not candidates:
        direction = {"O": "0", "I": "1"}.get(first["direction"])
        candidates = [identifier for identifier in gtfs["by_route"].get(first["route_id"], [])
                      if direction is None or gtfs["patterns"][identifier]["direction_id"] == direction]
        method = "route_direction_spatial_stop_order"
    matched = []
    for identifier in candidates:
        pattern = gtfs["patterns"][identifier]
        events = infer_stop_events(points, [gtfs["stops"][stop] for stop in pattern["source_stop_ids"]], settings)
        distance = sum(event["min_distance_m"] for event in events) / len(events) if events else math.inf
        matched.append((len(events), -distance, identifier, events))
    if not matched:
        return None, [], "no_matching_route_pattern", []
    _, _, identifier, events = max(matched, key=lambda result: (result[0], result[1], result[2]))
    return identifier, events, method, [trip["trip_id"] for trip in exact if trip["pattern_id"] == identifier]


def reconstruct(csv_path, gtfs_folder, project, snap_stop, settings=Settings(), progress=None):
    gtfs = load_gtfs(gtfs_folder, project)
    points_by_vehicle, quality = clean_gps(csv_path, project, settings)
    activity = observed_activity_bins(points_by_vehicle)
    if progress:
        progress("cleaned", quality["counts"])
    for stop in gtfs["stops"].values():
        try:
            snapped = snap_stop(stop["gps_x"], stop["gps_y"])
            if snapped["distance_m"] > settings.max_stop_snap_m:
                raise ValueError("Stop too far from connected native road")
            stop.update(road_id=snapped["road_id"], x=snapped["x"], y=snapped["y"],
                        road_snap_distance_m=snapped["distance_m"], network_mapping="mapped")
        except ValueError as error:
            stop.update(network_mapping="unmapped", network_mapping_reason=str(error))
    runs, discarded, splits, method_counts, stop_methods = [], Counter(), Counter(), Counter(), Counter()
    daily = defaultdict(lambda: {"vehicles": set(), "routes": set(), "points": 0, "runs": 0,
                                 "first_epoch": math.inf, "last_epoch": -math.inf})
    used_patterns, used_stops = set(), set()
    for vehicle, observations in points_by_vehicle.items():
        for point in observations:
            day = datetime.fromtimestamp(point["epoch"], timezone.utc).astimezone(ZoneInfo(TIMEZONE)).date().isoformat()
            row = daily[day]
            row["vehicles"].add(vehicle)
            row["routes"].add(point["route_id"])
            row["points"] += 1
            row["first_epoch"], row["last_epoch"] = min(row["first_epoch"], point["epoch"]), max(row["last_epoch"], point["epoch"])
        segments, reasons = split_vehicle_points(observations, settings)
        splits.update(reasons)
        for segment in segments:
            if len(segment) < settings.minimum_run_points:
                discarded["segments_with_too_few_points"] += 1
                continue
            pattern_id, events, method, trips = match_segment(segment, gtfs, settings)
            if pattern_id is None:
                discarded["segments_without_matching_route"] += 1
                continue
            mapped = [event for event in events if gtfs["stops"][event["stop_id"][5:]]["network_mapping"] == "mapped"]
            discarded["unmapped_stop_events"] += len(events) - len(mapped)
            if len(mapped) < settings.minimum_stop_events:
                discarded["segments_with_too_few_supported_stop_events"] += 1
                continue
            first, last = segment[0], segment[-1]
            day = datetime.fromtimestamp(first["epoch"], timezone.utc).astimezone(ZoneInfo(TIMEZONE)).date().isoformat()
            identifier = f"gps-{vehicle}-{int(first['epoch'])}-{len(runs)}"
            run = {"id": identifier, "source_vehicle_id": vehicle, "source_run_id": first["run_id"],
                "source_block_id": first["block_id"], "source_trip_id": first["trip_id"],
                "route_id": first["route_id"], "source_direction": first["direction"],
                "pattern_id": pattern_id, "service_date": day, "first_epoch": first["epoch"],
                "last_epoch": last["epoch"], "pattern_match_method": method, "matched_gtfs_trip_ids": trips,
                "trace": [[point["epoch"], round(point["x"], 3), round(point["y"], 3)] for point in segment],
                "stop_events": mapped, "observed_point_count": len(segment),
                "observed_pattern_stop_fraction": len(mapped) / len(gtfs["patterns"][pattern_id]["stops"])}
            runs.append(run)
            used_patterns.add(pattern_id)
            used_stops.update(event["stop_id"] for event in mapped)
            daily[day]["runs"] += 1
            method_counts[method] += 1
            stop_methods.update(event["method"] for event in mapped)
        if progress:
            progress("vehicle", {"vehicle": vehicle, "runs_retained": len(runs)})
    patterns = []
    for identifier in sorted(gtfs["patterns"]):
        pattern = dict(gtfs["patterns"][identifier])
        representatives = [run for run in runs if run["pattern_id"] == identifier]
        if representatives:
            chosen = max(representatives, key=lambda run: (len(run["stop_events"]), len(run["trace"]), run["id"]))
            pattern["geometry"] = [[row[1], row[2]] for row in chosen["trace"]]
            pattern["geometry_source_run_id"] = chosen["id"]
            pattern["geometry_basis"] = "projected_actual_gps_representative_run"
        else:
            shape = next((gtfs["shapes"][key] for key in pattern["shape_ids"] if key in gtfs["shapes"]), [])
            pattern["geometry"] = shape
            pattern["geometry_source_run_id"] = None
            pattern["geometry_basis"] = "published_gtfs_shape_no_observed_run"
        pattern["observed_run_count"] = len(representatives)
        patterns.append(pattern)
        used_stops.update(pattern["stops"])
    days = []
    first_day = datetime.fromtimestamp(quality["first_poll_epoch"], timezone.utc).astimezone(ZoneInfo(TIMEZONE)).date()
    last_day = datetime.fromtimestamp(quality["last_poll_epoch"], timezone.utc).astimezone(ZoneInfo(TIMEZONE)).date()
    for offset in range((last_day - first_day).days + 1):
        day = first_day + timedelta(days=offset)
        row = daily.get(day.isoformat())
        active = service_ids_on(day, gtfs["calendars"], gtfs["exceptions"])
        scheduled = sum(trip["service_id"] in active for trip in gtfs["trips"].values())
        status = "observed" if row else ("no_gps_observations_despite_scheduled_service" if scheduled else "no_gps_observations_no_published_trips")
        if row and day in {first_day, last_day}:
            status = "partial_collection_endpoint"
        days.append({"date": day.isoformat(), "weekday": day.strftime("%A"), "coverage_status": status,
            "observed_vehicle_count": len(row["vehicles"]) if row else 0,
            "observed_vehicle_ids": sorted(row["vehicles"]) if row else [],
            "observed_route_ids": sorted(row["routes"]) if row else [], "retained_gps_points": row["points"] if row else 0,
            "replay_segments": row["runs"] if row else 0, "first_gps_epoch": row["first_epoch"] if row else None,
            "last_gps_epoch": row["last_epoch"] if row else None, "published_gtfs_trip_count": scheduled,
            "active_gtfs_service_ids": sorted(active)})
    quality.update(segment_split_reasons=dict(splits), excluded_segments=dict(discarded),
        pattern_match_run_counts=dict(method_counts), stop_event_methods=dict(stop_methods),
        stop_snap_distance_m=quantiles([stop["road_snap_distance_m"] for stop in gtfs["stops"].values() if stop["network_mapping"] == "mapped"]),
        unmapped_source_stops=sum(stop["network_mapping"] != "mapped" for stop in gtfs["stops"].values()))
    return {"schema_version": 1, "kind": "observed_bus_service", "algorithm_version": ALGORITHM_VERSION,
        "timezone": TIMEZONE, "epoch_time_basis": "UTC_seconds_from_LastUpdated",
        "trace_coordinate_basis": "actual_GPS_projected_to_native_network_CRS_not_shortest_path_routing",
        "settings": settings.__dict__, "sources": [source_record(csv_path), *gtfs["sources"]],
        "gtfs_header_repairs": gtfs["header_repairs"],
        "default_service_date": (first_day + timedelta(days=1)).isoformat(),
        "recommended_service_date": (first_day + timedelta(days=1)).isoformat(), "default_duration_seconds": 7 * 86400,
        "first_epoch": quality["first_gps_epoch"], "last_epoch": quality["last_gps_epoch"],
        "stops": [stop for stop in gtfs["stops"].values() if stop["id"] in used_stops],
        "patterns": patterns, "runs": sorted(runs, key=lambda run: (run["first_epoch"], run["source_vehicle_id"], run["id"])),
        "gtfs_trip_membership": [{key: trip.get(key) for key in
            ("trip_id", "route_id", "service_id", "direction_id", "block_id", "shape_id", "pattern_id")} for trip in gtfs["trips"].values()],
        "summary": {"observed_vehicle_count": len(points_by_vehicle), "observed_vehicle_ids": sorted(points_by_vehicle),
            "observed_route_count": len({run["route_id"] for run in runs}), "replay_segment_count": len(runs),
            "replay_vehicle_count": len({run["source_vehicle_id"] for run in runs}), "pattern_count": len(patterns),
            "stop_count": len(used_stops), "stop_event_count": sum(len(run["stop_events"]) for run in runs),
            "replay_trace_point_count": sum(len(run["trace"]) for run in runs), "daily": days, "quality": quality,
            "activity_bin_minutes": 30, "activity_bins": activity,
            "activity_bin_definition": "Unique source vehicle IDs with at least one fresh retained GPS observation in each half-open 30-minute bin. This is a bin-based observed count, not instantaneous fleet size; empty bins are missing observations, not certified zero service."},
        "limitations": ["Observed replay segments are bounded portions of AVL trips, not a census of complete trips or the agency fleet.",
            "Stop passages and stationary dwell intervals are inferred from GPS proximity and short observation brackets; they are not door-open sensor records.",
            "Missing stops and gaps longer than the configured bound are not filled from GTFS. Only supported stop pairs can carry replay passengers.",
            "The naive polling clock was verified as UTC against LastUpdated; service dates use the GTFS agency timezone America/Chicago.",
            "The source collection begins partway through Monday and ends partway through the following Tuesday; Sunday has no GPS records despite published GTFS service.",
            "GPS geometry is projected directly into the native map, while stop access points are snapped to connected native roads. The replay is exogenous supply and does not simulate bus congestion, charging, or energy.",
            "Annual microtransit demand spans a different year. Combining it with this supply is a weekday-conditioned scenario, not simultaneous historical replay."]}
