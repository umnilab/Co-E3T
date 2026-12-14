"""Read a dated Birmingham service baseline from bundled or external data.

Only a small, anonymous simulation plan is returned. Source passenger IDs,
addresses and run IDs never enter the dashboard or an exported experiment.
The default source copy lives beside this module in ``baseline_data``.
"""
from __future__ import annotations

import csv
from collections import Counter, defaultdict
from datetime import date, datetime, time, timedelta
import io
import math
import os
from pathlib import Path
import statistics
import xml.etree.ElementTree as ET
import zipfile


DEFAULT_DATA_ROOT = Path(__file__).resolve().parent / "baseline_data"
DEFAULT_SERVICE_DATE = "2023-06-05"
DEFAULT_START_TIME = "00:00:00"
DEFAULT_DURATION_SECONDS = 7 * 86400
ANALYSIS_DIR = Path("Transit/Transit/Code-Data-Analyses")
GTFS_NAME = "google_transit_Birmingham_AL.zip"
DEMAND_NAME = Path("paratransit_process/paratransit_demand.csv")
ENRICHED_DEMAND_NAME = Path("paratransit_process/ecolane_requests.csv")
ANNUAL_DEMAND_NAME = Path("paratransit_process/annual_demand_model.json")


class BaselineUnavailable(ValueError):
    """The requested baseline cannot be supported by the supplied data/map."""


def discover_data_root(data_root=None):
    """Explicit path, TRANSIT_DATA_DIR, then the portable bundled source copy."""
    candidate = Path(data_root or os.environ.get("TRANSIT_DATA_DIR") or DEFAULT_DATA_ROOT)
    if not candidate.is_dir():
        raise BaselineUnavailable(f"Transit data directory is unavailable: {candidate}. "
                                  "Set --transit-data or TRANSIT_DATA_DIR.")
    return candidate


def _source_paths(root):
    # The supplied archive also has a nested Data/Data mirror. Pick one copy,
    # never concatenate them and inadvertently double the observations.
    bases = (root / ANALYSIS_DIR, root / "Data/Data/Transit/Code-Data-Analyses", root)
    for demand_name in (ENRICHED_DEMAND_NAME, DEMAND_NAME, ANNUAL_DEMAND_NAME):
        for base in bases:
            if (base / GTFS_NAME).is_file() and (base / demand_name).is_file():
                return base / GTFS_NAME, base / demand_name
    raise BaselineUnavailable("The data directory must contain the 2023 BJCTA GTFS "
                              f"({GTFS_NAME}) and {ANNUAL_DEMAND_NAME.as_posix()} "
                              "(or a supported historical CSV for replay mode).")


def _annual_path(root):
    for base in (root / ANALYSIS_DIR, root / "Data/Data/Transit/Code-Data-Analyses", root):
        if (base / ANNUAL_DEMAND_NAME).is_file():
            return base / ANNUAL_DEMAND_NAME
    raise BaselineUnavailable(f"Annual demand model is unavailable: {ANNUAL_DEMAND_NAME.as_posix()}. "
                              "Use the bundled baseline_data or prepare an annual source model.")


def time_seconds(value):
    """GTFS and source clock time; hours beyond 24 belong to the service day."""
    fields = str(value).strip().split(":")
    try:
        if len(fields) not in (2, 3):
            raise ValueError
        hour, minute = int(fields[0]), int(fields[1])
        second = int(fields[2]) if len(fields) == 3 else 0
        if hour < 0 or not 0 <= minute < 60 or not 0 <= second < 60:
            raise ValueError
        return hour * 3600 + minute * 60 + second
    except (TypeError, ValueError):
        raise ValueError(f"Invalid service clock time: {value!r}") from None


def _clock(seconds):
    seconds = round(seconds)
    return f"{seconds // 3600:02d}:{seconds // 60 % 60:02d}:{seconds % 60:02d}"


def _parse_date(value):
    for pattern in ("%Y-%m-%d", "%m/%d/%y", "%m/%d/%Y", "%Y%m%d"):
        try:
            return datetime.strptime(str(value).strip(), pattern).date()
        except ValueError:
            continue
    return None


def _table(archive, name, required=True):
    if name not in archive.namelist():
        if required:
            raise BaselineUnavailable(f"GTFS is missing {name}")
        return []
    try:
        content = archive.read(name).decode("utf-8-sig")
    except (zipfile.BadZipFile, UnicodeError) as exc:
        raise BaselineUnavailable(f"GTFS table {name} could not be read: {exc}") from exc
    return list(csv.DictReader(io.StringIO(content, newline="")))


def active_services(calendar, exceptions, service_date):
    """Apply weekly calendar and then GTFS additions/removals for this date."""
    day = date.fromisoformat(service_date)
    weekday = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")[day.weekday()]
    active = set()
    for row in calendar:
        start, end = _parse_date(row.get("start_date")), _parse_date(row.get("end_date"))
        if start is None or end is None or end < start:
            raise BaselineUnavailable("GTFS calendar contains an invalid service date range")
        if row.get(weekday) == "1" and start <= day <= end:
            active.add(row["service_id"])
    for row in exceptions:
        if _parse_date(row.get("date")) == day:
            if row.get("exception_type") == "1":
                active.add(row["service_id"])
            elif row.get("exception_type") == "2":
                active.discard(row["service_id"])
    return active


def read_schedule(filename, service_date, start_seconds, duration_seconds, route_id="all"):
    """Expand actual service calendars, preserving each trip's service date.

    A trip is included when its first departure falls in the half-open window.
    Previous service days are considered for GTFS departures after 24:00.
    """
    try:
        archive = zipfile.ZipFile(filename)
    except zipfile.BadZipFile as exc:
        raise BaselineUnavailable("The GTFS source is not a readable ZIP archive") from exc
    with archive:
        calendar, exceptions = _table(archive, "calendar.txt", False), _table(archive, "calendar_dates.txt", False)
        routes = {r["route_id"]: r for r in _table(archive, "routes.txt")}
        selected_routes = set(routes) if route_id in (None, "all", "*") else {str(route_id)}
        missing = selected_routes - set(routes)
        if missing:
            raise BaselineUnavailable(f"GTFS route does not exist: {', '.join(sorted(missing))}")
        trips = {r["trip_id"]: r for r in _table(archive, "trips.txt")
                 if r["route_id"] in selected_routes}
        stops = {r["stop_id"]: r for r in _table(archive, "stops.txt")}
        frequencies = _table(archive, "frequencies.txt", False)
        times = defaultdict(list)
        for row in _table(archive, "stop_times.txt"):
            if row["trip_id"] in trips:
                times[row["trip_id"]].append(row)
        feed = _table(archive, "feed_info.txt", False)
    patterns, prepared = defaultdict(list), {}
    for trip_id, rows in times.items():
        ordered = sorted(rows, key=lambda r: int(r["stop_sequence"]))
        departures = [time_seconds(r.get("departure_time") or r.get("arrival_time")) for r in ordered]
        if len(ordered) < 2 or any(a > b for a, b in zip(departures, departures[1:])):
            raise BaselineUnavailable(f"GTFS trip {trip_id} has an invalid stop timetable")
        pattern = tuple(r["stop_id"] for r in ordered)
        prepared[trip_id] = (pattern, departures)
    origin_day = date.fromisoformat(service_date)
    # Do not present absent calendar coverage as known zero service. Feed_info
    # may advertise a much later end date than the actual calendar rows (the
    # supplied feed does), so calendar/calendar_dates are authoritative here.
    coverage_ranges = []
    for row in calendar:
        beginning, ending = _parse_date(row.get("start_date")), _parse_date(row.get("end_date"))
        if beginning is None or ending is None or ending < beginning:
            raise BaselineUnavailable("GTFS calendar contains an invalid service date range")
        coverage_ranges.append((beginning, ending))
    exception_dates = {_parse_date(row.get("date")) for row in exceptions} - {None}
    if not coverage_ranges and exception_dates:
        # A calendar_dates-only feed enumerates active services within its dated
        # extent. A gap inside that extent means no scheduled service.
        coverage_ranges.append((min(exception_dates), max(exception_dates)))
    unsupported = []
    first_visible = math.floor(start_seconds / 86400)
    last_visible = math.ceil((start_seconds + duration_seconds) / 86400) - 1
    for offset in range(first_visible, last_visible + 1):
        requested_date = origin_day + timedelta(days=offset)
        if requested_date not in exception_dates and not any(begin <= requested_date <= end for begin, end in coverage_ranges):
            unsupported.append(requested_date.isoformat())
    if unsupported:
        raise BaselineUnavailable("GTFS calendar does not cover requested dates: " + ", ".join(unsupported)
                                  + ". Select a window within the source calendar; missing coverage is not zero service.")
    latest_first = max((values[1][0] for values in prepared.values()), default=0)
    first_offset = math.floor((start_seconds - latest_first) / 86400)
    last_offset = math.ceil((start_seconds + duration_seconds) / 86400) - 1
    daily, any_active = {}, False
    frequency_trips = {row["trip_id"] for row in frequencies}
    for offset in range(first_offset, last_offset + 1):
        current_date = (origin_day + timedelta(days=offset)).isoformat()
        active = active_services(calendar, exceptions, current_date)
        day_start, day_end = offset * 86400, (offset + 1) * 86400
        visible = day_start < start_seconds + duration_seconds and day_end > start_seconds
        if visible:
            daily[current_date] = {"date": current_date, "service_date": current_date,
                                   "active_service_ids": sorted(active), "scheduled_runs": 0,
                                   "route_ids": [], "status": "scheduled" if active else "no_active_service"}
            any_active = any_active or bool(active)
        daily_routes = set()
        for trip_id, (pattern, departures) in prepared.items():
            trip = trips[trip_id]
            absolute = offset * 86400 + departures[0]
            if trip["service_id"] not in active or not start_seconds <= absolute < start_seconds + duration_seconds:
                continue
            if trip_id in frequency_trips:
                raise BaselineUnavailable("Selected service uses frequency-based GTFS trips; an explicit timetable is required.")
            patterns[(trip["route_id"], pattern)].append({
                "trip_id": trip_id, "service_date": current_date,
                "departure_seconds": [offset * 86400 + value - start_seconds for value in departures],
                "block_id": trip.get("block_id", ""),
            })
            daily_routes.add(trip["route_id"])
            if visible:
                daily[current_date]["scheduled_runs"] += 1
        if visible:
            daily[current_date]["route_ids"] = sorted(daily_routes)
            if active and not daily[current_date]["scheduled_runs"]:
                daily[current_date]["status"] = "no_scheduled_trips"
    if not patterns:
        if not any_active:
            raise BaselineUnavailable(f"No GTFS service is active in the selected window starting {service_date}.")
        raise BaselineUnavailable(f"Route selection {route_id} has no departures in the selected date/window.")
    return {"patterns": patterns, "stops": stops, "routes": routes,
            "route": routes.get(str(route_id)), "selected_route_ids": sorted(selected_routes),
            "daily_service": list(daily.values()),
            "feed_version": feed[0].get("feed_version") if feed else None}


def select_longest_patterns(schedule):
    """One deterministic longest stop sequence per route, with its real runs.

    Distinct stops define coverage; total occurrences break ties, followed by
    lexicographic stop IDs. Repeated terminals cannot inflate distinct coverage.
    """
    by_route = defaultdict(list)
    for key in schedule["patterns"]:
        by_route[key[0]].append(key)
    selected = {}
    selection = []
    for route, keys in sorted(by_route.items()):
        key = min(keys, key=lambda item: (-len(set(item[1])), -len(item[1]), item[1]))
        selected[key] = schedule["patterns"][key]
        selection.append({"route_id": route, "source_pattern_count": len(keys),
                          "source_scheduled_runs": sum(len(schedule["patterns"][candidate]) for candidate in keys),
                          "selected_distinct_stops": len(set(key[1])), "selected_stop_occurrences": len(key[1]),
                          "selected_scheduled_runs": len(selected[key])})
    daily = []
    for row in schedule["daily_service"]:
        runs = [(route, run) for (route, _), values in selected.items() for run in values
                if run["service_date"] == row["service_date"]]
        daily.append({**row, "source_scheduled_runs": row["scheduled_runs"], "scheduled_runs": len(runs),
                      "route_ids": sorted({route for route, _ in runs}),
                      "status": "scheduled" if runs else "no_scheduled_trips"})
    return {**schedule, "patterns": selected, "daily_service": daily,
            "pattern_selection": selection,
            "selection_method": "Most distinct stops, then most total stop occurrences, then lexicographic stop IDs"}


def _projector(network_file):
    network = Path(network_file)
    if not network.is_file():
        raise BaselineUnavailable("The real-data baseline requires the Birmingham SUMO network; "
                                  "install it or provide --network-file.")
    projection = None
    with network.open("rb") as source:
        for _, element in ET.iterparse(source, events=("start",)):
            if element.tag == "location":
                projection = element.get("projParameter")
                break
    if not projection or projection in {"!", "-", "."}:
        raise BaselineUnavailable("A geographic SUMO projection is required for the real-data baseline.")
    from pyproj import Transformer
    return Transformer.from_crs("EPSG:4326", projection, always_xy=True)


def _main_component(roads):
    """Largest strongly connected component, without recursion on large maps."""
    visited, order = set(), []
    for origin in sorted(roads):
        if origin in visited:
            continue
        stack = [(origin, False)]
        while stack:
            node, finish = stack.pop()
            if finish:
                order.append(node)
            elif node not in visited:
                visited.add(node)
                stack.append((node, True))
                stack.extend((n, False) for n in roads[node].get("next", []) if n in roads and n not in visited)
    reverse = defaultdict(list)
    for node, road in roads.items():
        for following in road.get("next", []):
            if following in roads:
                reverse[following].append(node)
    visited, largest = set(), set()
    for origin in reversed(order):
        if origin in visited:
            continue
        component, stack = set(), [origin]
        visited.add(origin)
        while stack:
            node = stack.pop()
            component.add(node)
            for previous in reverse[node]:
                if previous not in visited:
                    visited.add(previous)
                    stack.append(previous)
        if len(component) > len(largest):
            largest = component
    return {key: roads[key] for key in sorted(largest) if roads[key].get("stop_eligible")}


def snap_to_road(x, y, roads):
    """Closest point on an eligible road polyline, using projected meters."""
    best = None
    for road in roads.values():
        for a, b in zip(road["shape"], road["shape"][1:]):
            dx, dy = b[0] - a[0], b[1] - a[1]
            length2 = dx * dx + dy * dy
            t = min(1, max(0, ((x - a[0]) * dx + (y - a[1]) * dy) / length2)) if length2 else 0
            sx, sy = a[0] + t * dx, a[1] + t * dy
            distance = math.hypot(x - sx, y - sy)
            if best is None or distance < best["distance_m"]:
                best = {"road_id": road["id"], "x": sx, "y": sy, "distance_m": distance}
    if best is None:
        raise BaselineUnavailable("No connected roads are available for mapping observed stops and trips.")
    return best


class _RoadSnapper:
    """Small spatial grid avoids scanning the city for every recorded endpoint."""
    def __init__(self, roads, radius):
        self.roads, self.radius, self.cells, self.cache = roads, radius, defaultdict(set), {}
        for identifier, road in roads.items():
            for a, b in zip(road["shape"], road["shape"][1:]):
                for gx in range(math.floor(min(a[0], b[0]) / radius), math.floor(max(a[0], b[0]) / radius) + 1):
                    for gy in range(math.floor(min(a[1], b[1]) / radius), math.floor(max(a[1], b[1]) / radius) + 1):
                        self.cells[gx, gy].add(identifier)

    def snap(self, x, y):
        key = (x, y)
        if key not in self.cache:
            gx, gy = math.floor(x / self.radius), math.floor(y / self.radius)
            candidates = set()
            for ix in range(gx - 1, gx + 2):
                for iy in range(gy - 1, gy + 2):
                    candidates.update(self.cells.get((ix, iy), ()))
            if not candidates:
                raise ValueError("Outside the mapped network")
            self.cache[key] = snap_to_road(x, y, {k: self.roads[k] for k in sorted(candidates)})
        return self.cache[key]


def load_baseline(network_file, road_index, data_root=None,
                  service_date=None, start_time=DEFAULT_START_TIME,
                  duration_seconds=DEFAULT_DURATION_SECONDS, route_id="all", max_snap_m=500,
                  demand_mode="annual", mean_requests_per_day=None, daily_cv=None, demand_seed=42,
                  annual_model_path=None, bus_supply="auto", gps_gap_policy="timetable", bus_gps_path=None):
    """Return ``{scenario, demand, metadata}`` for the shared dashboard service.

    The default uses one longest pattern per route and generated demand drawn
    from an annual empirical model. This is a reproducible scenario, not
    a claim that the simulation has already been calibrated.
    """
    duration_seconds = float(duration_seconds)
    if not math.isfinite(duration_seconds) or not 0 < duration_seconds <= 31 * 86400:
        raise ValueError("Baseline duration must be positive and at most 31 days")
    if not math.isfinite(float(max_snap_m)) or max_snap_m <= 0:
        raise ValueError("Maximum mapping distance must be positive and finite")
    root = discover_data_root(data_root)
    if bus_supply not in {"auto", "observed", "recovered", "gtfs"}:
        raise ValueError("Bus supply must be auto, observed, recovered or gtfs")
    if bus_supply == "gtfs" and bus_gps_path is not None:
        raise ValueError("A bus GPS bundle cannot be combined with explicit GTFS-only supply")
    from .observed_baseline import observed_path, build_observed_bundle
    prepared_gps = Path(bus_gps_path) if bus_gps_path is not None else observed_path(root)
    use_observed = bus_supply in {"observed", "recovered"} or bus_gps_path is not None
    if bus_supply == "auto" and prepared_gps.is_file():
        if service_date is None:
            use_observed = True
        else:
            # Existing explicit historical commands retain their dated GTFS
            # source; never silently shift an observed GPS week to another year.
            import json
            from zoneinfo import ZoneInfo
            summary_path = prepared_gps.parent / "summary.json"
            if summary_path.is_file():
                summary = json.loads(summary_path.read_text(encoding="utf-8"))
                requested = datetime.fromisoformat(service_date).replace(tzinfo=ZoneInfo(summary["timezone"])).timestamp()
                use_observed = summary["first_epoch"] - 86400 <= requested <= summary["last_epoch"]
    if use_observed:
        if demand_mode != "annual":
            raise ValueError("Observed bus supply currently combines with the annual empirical microtransit model")
        bundle = build_observed_bundle(network_file, road_index, root, service_date=service_date,
            start_time=start_time, duration_seconds=duration_seconds, route_id=route_id,
            annual_model_path=annual_model_path, mean_requests_per_day=mean_requests_per_day,
            daily_cv=daily_cv, demand_seed=demand_seed, max_snap_m=max_snap_m,
            gap_policy=gps_gap_policy, gps_path=prepared_gps)
        if bus_supply == "recovered":
            from .recovered_schedule import recover_schedule_bundle
            return recover_schedule_bundle(bundle, road_index)
        return bundle
    service_date = service_date or DEFAULT_SERVICE_DATE
    day = date.fromisoformat(service_date)
    start = time_seconds(start_time)
    gtfs_path, demand_path = _source_paths(root)
    enriched = demand_path.name == ENRICHED_DEMAND_NAME.name
    window_start = datetime.combine(day, time()) + timedelta(seconds=start)
    window_end = window_start + timedelta(seconds=duration_seconds)
    calendar_days = [(window_start.date() + timedelta(days=i)).isoformat()
                     for i in range((window_end - timedelta(microseconds=1)).date().toordinal()
                                    - window_start.date().toordinal() + 1)]
    schedule = select_longest_patterns(read_schedule(gtfs_path, service_date, start, duration_seconds, route_id))
    transform = _projector(network_file)
    roads = _main_component(road_index)
    snapper = _RoadSnapper(roads, max_snap_m)
    stops, lines, fixed_ids = [], [], {}
    snap_distances = []

    def mapped_stop(lon, lat, identifier, name, kind):
        lon, lat = float(lon), float(lat)
        if not math.isfinite(lon) or not math.isfinite(lat) or not -180 <= lon <= 180 or not -90 <= lat <= 90:
            raise ValueError("Invalid geographic coordinates")
        try:
            x, y = transform.transform(lon, lat, errcheck=True)
        except Exception as exc:
            raise ValueError("Coordinates cannot be projected onto this network") from exc
        point = snapper.snap(x, y)
        if point["distance_m"] > max_snap_m:
            raise ValueError("Outside the mapped network")
        return {"id": identifier, "name": name, "road_id": point["road_id"],
                "x": point["x"], "y": point["y"], "kind": kind,
                "snap_distance_m": point["distance_m"]}

    # Check every required fixed stop before constructing lines. A small/cropped
    # network must never silently remove an entire route or its intermediate stops.
    required_stops = defaultdict(set)
    for (source_route, pattern) in schedule["patterns"]:
        for source_id in pattern:
            required_stops[source_id].add(source_route)
    mapped_fixed, mapping_errors = {}, []
    for source_id in sorted(required_stops):
        source = schedule["stops"][source_id]
        try:
            mapped_fixed[source_id] = mapped_stop(source["stop_lon"], source["stop_lat"],
                                                 f"gtfs-{source_id}", source["stop_name"], "fixed_transit")
        except ValueError as exc:
            mapping_errors.append({"stop_id": source_id, "name": source["stop_name"],
                                   "route_ids": sorted(required_stops[source_id]), "reason": str(exc)})
    if mapping_errors:
        affected = sorted({route for item in mapping_errors for route in item["route_ids"]})
        details = "; ".join(f"{item['stop_id']} ({','.join(item['route_ids'])})" for item in mapping_errors)
        error = BaselineUnavailable(f"{len(mapping_errors)} GTFS stops on routes {', '.join(affected)} "
                                    f"cannot be mapped within {max_snap_m:g} m. No routes were silently removed. "
                                    "Use the bundled full Birmingham connected network or a compatible complete map. "
                                    f"Unmapped stop IDs (routes): {details}")
        error.mapping_audit = mapping_errors
        raise error
    route_patterns = Counter()
    for (source_route, pattern), runs in sorted(schedule["patterns"].items()):
        route_patterns[source_route] += 1
        number = route_patterns[source_route]
        stop_ids, occurrences = [], Counter()
        for source_id in pattern:
            occurrences[source_id] += 1
            key = (source_id, occurrences[source_id])
            if key not in fixed_ids:
                identifier = f"gtfs-{source_id}" + (f"-{key[1]}" if key[1] > 1 else "")
                stop = dict(mapped_fixed[source_id], id=identifier, source_stop_id=source_id)
                fixed_ids[key] = identifier
                stops.append(stop)
                snap_distances.append(stop["snap_distance_m"])
            stop_ids.append(fixed_ids[key])
        runs.sort(key=lambda r: (r["departure_seconds"][0], r["trip_id"]))
        blocks_by_day = defaultdict(set)
        for run in runs:
            if run["block_id"]:
                blocks_by_day[run["service_date"]].add(run["block_id"])
        headways = [b["departure_seconds"][0] - a["departure_seconds"][0] for a, b in zip(runs, runs[1:])
                    if a["service_date"] == b["service_date"]]
        source = schedule["routes"][source_route]
        lines.append({"id": f"gtfs-{source_route}-{number}", "route_id": source_route,
                      "route_short_name": source.get("route_short_name") or source_route,
                      "name": f"{source.get('route_short_name') or source_route} {source.get('route_long_name', '')}".strip(),
                      "stops": stop_ids, "buses": max([1] + [len(values) for values in blocks_by_day.values()]), "runs": len(runs),
                      "headway_seconds": max(1, statistics.median(headways) if headways else 600),
                      "schedule": [{"trip_id": r["trip_id"], "service_date": r["service_date"],
                                    "departure_seconds": r["departure_seconds"]} for r in runs]})
    fixed_count = len(stops)
    if demand_mode == "annual":
        from demo.transit_dashboard.annual_demand import load_annual_model, generate_annual_demand
        annual_path = Path(annual_model_path) if annual_model_path is not None else _annual_path(root)
        annual = load_annual_model(annual_path,
                                   lambda lon, lat: mapped_stop(lon, lat, "pending", "pending", "paratransit"))
        generated = generate_annual_demand(annual["model"], service_date=service_date,
                                           start_time=start_time, duration_seconds=duration_seconds,
                                           mean_requests_per_day=mean_requests_per_day,
                                           daily_cv=daily_cv, seed=demand_seed)
        stops.extend(annual["stops"])
        if len(stops) > 10000 or len(lines) > 500:
            raise BaselineUnavailable("This scenario exceeds the interactive stop/route limits")
        all_runs = [run for line in lines for run in line["schedule"]]
        route_coverage = [{"route_id": line["route_id"], "name": line["name"],
                           "pattern_count": 1, "stop_count": len(line["stops"]),
                           "scheduled_runs": len(line["schedule"]), "unmapped_stop_count": 0,
                           "status": "included"} for line in lines]
        metadata = {
            "status": "ready", "title": "Birmingham route planning with annual demand",
            "service_date": service_date, "start_time": _clock(start),
            "end_date": window_end.date().isoformat(), "end_time": window_end.strftime("%H:%M:%S"),
            "duration_seconds": duration_seconds, "route_id": str(route_id),
            "route_ids": schedule["selected_route_ids"], "feed_version": schedule["feed_version"],
            "sources": [{"name": "BJCTA GTFS timetable", "path": str(gtfs_path), "kind": "fixed_transit"},
                        {"name": "Annual Ecolane empirical demand model", "path": str(annual_path), "kind": "demand_model"}],
            "fixed_transit": {"route_count": len(lines), "line_count": len(lines), "stop_count": fixed_count,
                              "source_stop_count": len(required_stops), "route_coverage": route_coverage,
                              "pattern_selection": schedule["pattern_selection"],
                              "selection_method": schedule["selection_method"],
                              "daily_service": schedule["daily_service"], "scheduled_runs": len(all_runs),
                              "bus_count": sum(line["buses"] for line in lines),
                              "first_departure": (window_start + timedelta(seconds=min(r["departure_seconds"][0] for r in all_runs))).isoformat(),
                              "last_departure": (window_start + timedelta(seconds=max(r["departure_seconds"][0] for r in all_runs))).isoformat()},
            "demand_model": generated["demand_model"], "annual_training": annual["audit"],
            "observed": {"source_format": "annual_empirical", "requests": None, "passengers": None,
                         "hourly_requests": [], "daily_requests": []},
            "filters": annual["audit"]["filters"],
            "mapping": {"max_snap_m": max_snap_m, "demand_zone_cell_m": 20,
                        "demand_zones": len(annual["stops"]), "fixed_stops_unmapped": [], "excluded_routes": [],
                        "fixed_stop_max_snap_m": max(p["snap_distance_m"] for p in mapped_fixed.values()),
                        "annual_demand_mean_snap_m": annual["audit"]["mapping"]["mean_snap_m"],
                        "annual_demand_max_snap_m": annual["audit"]["mapping"]["largest_snap_m"]},
            "suggested_taxi_count": 20,
            "limitations": [
                "Each GTFS route uses its longest distinct-stop pattern, with total stop occurrences and stop IDs as deterministic tie-breakers. Only actual dated trips belonging to that pattern are scheduled; this is not the complete agency timetable.",
                "Demand uses weekday-specific volumes and joint origin/destination, time-of-day and passenger-count frequencies from the annual observations. It is not a replay of the selected historical operations week.",
                "Default mean and variability use network-retained requests per day with source records. Missing historical dates do not become observed zero-demand days.",
                "Weekday means and within-weekday variability use source-present dates after road and capacity filters. Missing weekdays use an audited pooled fallback; sparse weekend profiles carry explicit evidence warnings.",
                "Requests with more than six passengers or unmappable/same-zone endpoints are excluded from the training model and audited. Modeled vehicles have six seats; the starting fleet of 20 is a scenario assumption.",
                "Desired pickup time provides the time-of-day profile; booking/order creation time is not modeled. Locations use 20 m road cells and times are sampled within 15-minute bins.",
                "No observed fixed-route passenger OD table is supplied, and no bus passenger requests are invented. Native achieved departures and service outcomes still require simulation validation.",
            ],
        }
        return {"scenario": {"stops": stops, "lines": lines}, "demand": generated["demand"],
                "metadata": metadata, "annual_model": annual["model"]}
    if demand_mode != "replay":
        raise ValueError("demand_mode must be annual or replay")
    counts, events, source_histogram, retained_histogram = Counter(), [], Counter(), Counter()
    demand_zones, run_ids, dates = {}, set(), {}
    source_daily_rows, window_daily_rows, status_counts, retained_statuses, passenger_histogram = Counter(), Counter(), Counter(), Counter(), Counter()
    daily_runs, calibration_values, time_bases = defaultdict(set), defaultdict(list), Counter()
    with demand_path.open(encoding="utf-8-sig", newline="") as source:
        reader = csv.DictReader(source)
        required = {"trip_date", "pickup_time", "pickup_lat", "pickup_lon", "dropoff_lat", "dropoff_lon", "data_source"}
        if enriched:
            required.update({"passengers", "status_group", "pickup_time_basis"})
        if not required.issubset(reader.fieldnames or []):
            raise BaselineUnavailable("Demand CSV is missing required date/time/OD/source columns")
        for row in reader:
            counts["source_rows"] += 1
            if str(row["data_source"] or "").strip().lower() != "ecolane":
                counts["excluded_other_sources"] += 1
                continue
            if row["trip_date"] not in dates:
                dates[row["trip_date"]] = _parse_date(row["trip_date"])
            row_date = dates[row["trip_date"]]
            if row_date is None or not (window_start.date() - timedelta(days=1) <= row_date
                                       <= (window_end - timedelta(microseconds=1)).date()):
                counts["excluded_other_dates"] += 1
                continue
            row_day = row_date.isoformat()
            if row_day in calendar_days:
                source_daily_rows[row_day] += 1
            counts["selected_date_rows"] += 1
            try:
                pickup = time_seconds(row["pickup_time"])
            except ValueError:
                counts["excluded_invalid_time"] += 1
                continue
            elapsed_pickup = (row_date - day).days * 86400 + pickup - start
            if not 0 <= elapsed_pickup < duration_seconds:
                counts["excluded_outside_window"] += 1
                continue
            counts["selected_window_rows"] += 1
            actual_clock = window_start + timedelta(seconds=elapsed_pickup)
            hour_key = (actual_clock.date().isoformat(), actual_clock.hour)
            window_daily_rows[hour_key[0]] += 1
            status = str(row.get("status_group") or "unknown").strip().lower()
            status_counts[status] += 1
            if enriched and status not in {"completed", "supply_issue"}:
                counts[f"excluded_status_{status or 'unknown'}"] += 1
                continue
            counts["eligible_window_rows"] += 1
            source_histogram[hour_key] += 1
            try:
                passengers = float(row.get("passengers", 1)) if enriched else 1.0
                if not math.isfinite(passengers) or not passengers.is_integer() or passengers < 1 or passengers > 100:
                    raise ValueError
                passengers = int(passengers)
            except (TypeError, ValueError):
                counts["excluded_invalid_passengers"] += 1
                continue
            endpoints = []
            try:
                for prefix in ("pickup", "dropoff"):
                    # Snap both endpoints before adding either so rejected trips
                    # cannot leave unused demand zones in the simulated fleet.
                    endpoints.append(mapped_stop(row[f"{prefix}_lon"], row[f"{prefix}_lat"],
                                                 "pending", "pending", "paratransit"))
            except (TypeError, ValueError, OverflowError) as exc:
                counts["excluded_unmapped_or_invalid_od"] += 1
                counts["excluded_outside_network" if "Outside the mapped network" in str(exc)
                       else "excluded_invalid_or_unprojectable_coordinates"] += 1
                continue
            # The simulator operates zone-to-zone. A shared 20 m road cell is a
            # deliberately small aggregation, distinct from fixed bus stops.
            keys = [(p["road_id"], round(p["x"] / 20), round(p["y"] / 20)) for p in endpoints]
            if keys[0] == keys[1]:
                counts["excluded_same_zone"] += 1
                continue
            ids = []
            for key, point in zip(keys, endpoints):
                snap_distances.append(point["snap_distance_m"])
                if key not in demand_zones:
                    identifier = f"drt-{len(demand_zones) + 1}"
                    point.update(id=identifier, name=f"Paratransit zone {len(demand_zones) + 1}")
                    demand_zones[key] = identifier
                    stops.append(point)
                ids.append(demand_zones[key])
            events.append({"time_seconds": elapsed_pickup, "origin": ids[0], "destination": ids[1],
                           "passengers": passengers, "mode": "taxi"})
            retained_histogram[hour_key] += 1
            passenger_histogram[hour_key] += passengers
            retained_statuses[status] += 1
            time_bases[row.get("pickup_time_basis") or "reported_or_scheduled_departure_proxy"] += 1
            if row.get("run_id"):
                run_ids.add(row["run_id"])
                daily_runs[hour_key[0]].add(row["run_id"])
            if enriched and status == "completed":
                for source_key, metric in (("actual_trip_minutes", "in_vehicle_minutes"),
                                           ("detour_ratio", "detour_ratio"),
                                           ("pickup_lateness_minutes", "pickup_lateness_minutes")):
                    try:
                        value = float(row.get(source_key, ""))
                    except (TypeError, ValueError):
                        continue
                    if math.isfinite(value) and (metric == "pickup_lateness_minutes" or value > 0):
                        calibration_values[metric].append(value)
    if not events:
        raise BaselineUnavailable(f"No mappable Ecolane trips in the selected {service_date} window.")
    if len(stops) > 10000 or len(lines) > 500 or len(events) > 200000:
        raise BaselineUnavailable("This baseline exceeds the interactive limits; select a shorter time window.")
    events.sort(key=lambda e: e["time_seconds"])
    all_runs = [run for line in lines for run in line["schedule"]]
    hourly_rows = []
    current_hour = window_start.replace(minute=0, second=0, microsecond=0)
    while current_hour < window_end:
        current_day, hour = current_hour.date().isoformat(), current_hour.hour
        key = (current_day, hour)
        hourly_rows.append({"date": current_day, "service_date": current_day, "hour": f"{hour:02d}:00",
                            "requests": retained_histogram[key], "passengers": passenger_histogram[key],
                            "source_requests": source_histogram[key],
                            "coverage": "records_present" if source_daily_rows[current_day] else "no_source_rows"})
        current_hour += timedelta(hours=1)
    daily_rows = [{"date": current_day, "service_date": current_day,
                   "requests": sum(v for (d, _), v in retained_histogram.items() if d == current_day),
                   "passengers": sum(v for (d, _), v in passenger_histogram.items() if d == current_day),
                   "source_requests": sum(v for (d, _), v in source_histogram.items() if d == current_day),
                   "source_rows": window_daily_rows[current_day],
                   "coverage": "records_present" if source_daily_rows[current_day] else "no_source_rows"}
                  for current_day in calendar_days]
    route_coverage = []
    for source_route in schedule["selected_route_ids"]:
        route_lines = [line for line in lines if line["route_id"] == source_route]
        route_coverage.append({"route_id": source_route,
                               "name": schedule["routes"][source_route].get("route_long_name", source_route),
                               "pattern_count": len(route_lines),
                               "stop_count": len({stop for line in route_lines for stop in line["stops"]}),
                               "scheduled_runs": sum(len(line["schedule"]) for line in route_lines),
                               "unmapped_stop_count": 0,
                               "status": "included" if route_lines else "no_scheduled_trips"})
    calibration = {metric: {"n": len(values), "mean": statistics.mean(values), "median": statistics.median(values)}
                   for metric, values in calibration_values.items() if values}
    limitations = [
        "Demand endpoints are snapped to connected roads and grouped in 20 m road cells; fixed bus stops retain GTFS names and ordered stop timetables.",
        "All selected routes are retained. Service calendars are evaluated separately for each date; zero scheduled service is not replaced by repeated weekday trips.",
        "A date with no source demand rows is reported as missing source coverage, not proof that no requests occurred.",
        "No observed fixed-route passenger OD table is supplied to this replay; bus timetables run without invented bus demand.",
        "The maximum daily count of retained recorded run IDs is a fleet-size starting assumption, not a measured simultaneous fleet. Bus block counts are allocated per stop pattern.",
    ]
    if enriched:
        limitations.extend([
            "Demand uses requested pickup time, with documented planned-time fallbacks, rather than booking/order creation time. Cancelled and no-show requests are excluded; completed and documented supply-side issue statuses are eligible.",
            "Passenger counts come from the source extract. Records with missing or invalid counts are excluded and audited.",
            "The source workbook has completed, cancelled and no-show records but no identified supply-side failure class; missing unmet demand cannot be reconstructed.",
            "Observed onboard duration, detour and signed pickup lateness use retained mapped completed records with valid source values. Pickup lateness is not request waiting time; these targets do not establish model calibration.",
        ])
    else:
        limitations.extend([
            "Legacy combined CSV: pickup times are reported departures with scheduled-departure fallback, used as request-time proxies; request creation times are unavailable.",
            "One passenger per retained row is assumed. The combined source omits statuses and passenger counts, so cancellations, no-shows, completion and unmet demand cannot be calibrated from it.",
            "Azuga ignition segments describe vehicle movements rather than passenger requests and are excluded. BJCTA rows have different pickup/deadline semantics and are excluded.",
        ])
    metadata = {
        "status": "ready", "title": "Birmingham observed service baseline",
        "service_date": service_date, "start_time": _clock(start),
        "end_date": window_end.date().isoformat(), "end_time": window_end.strftime("%H:%M:%S"),
        "duration_seconds": duration_seconds, "route_id": str(route_id),
        "route_ids": schedule["selected_route_ids"], "feed_version": schedule["feed_version"],
        "sources": [{"name": "BJCTA GTFS timetable", "path": str(gtfs_path), "kind": "fixed_transit"},
                    {"name": "Ecolane requests from original workbook" if enriched else "Legacy combined Ecolane observations",
                     "path": str(demand_path), "kind": "demand"}],
        "fixed_transit": {"route_count": len(route_patterns), "line_count": len(lines), "stop_count": fixed_count,
                          "source_stop_count": len(required_stops), "route_coverage": route_coverage,
                          "daily_service": schedule["daily_service"],
                          "scheduled_runs": len(all_runs), "bus_count": sum(l["buses"] for l in lines),
                          "first_departure": (window_start + timedelta(seconds=min(r["departure_seconds"][0] for r in all_runs))).isoformat(),
                          "last_departure": (window_start + timedelta(seconds=max(r["departure_seconds"][0] for r in all_runs))).isoformat()},
        "observed": {"requests": len(events), "passengers": sum(event["passengers"] for event in events),
                     "source_rows": counts["selected_window_rows"], "retained_rows": len(events),
                     "eligible_source_requests": counts["eligible_window_rows"],
                     "hourly_requests": hourly_rows, "daily_requests": daily_rows,
                     "distinct_runs": len(run_ids), "peak_daily_recorded_runs": max([0] + [len(v) for v in daily_runs.values()]),
                     "source_status_counts": dict(status_counts), "retained_status_counts": dict(retained_statuses),
                     "pickup_time_bases": dict(time_bases), "calibration": calibration,
                     "source_format": "ecolane_workbook_extract" if enriched else "legacy_combined_csv"},
        "filters": dict(counts), "mapping": {"max_snap_m": max_snap_m, "demand_zone_cell_m": 20,
                                               "demand_zones": len(demand_zones),
                                               "fixed_stops_unmapped": [], "excluded_routes": [],
                                               "fixed_stop_max_snap_m": max(p["snap_distance_m"] for p in mapped_fixed.values()),
                                               "mean_snap_m": statistics.mean(snap_distances),
                                               "largest_snap_m": max(snap_distances)},
        "suggested_taxi_count": max([1] + [len(v) for v in daily_runs.values()]),
        "limitations": limitations,
    }
    return {"scenario": {"stops": stops, "lines": lines},
            "demand": {"mode": "events", "max_wait_seconds": 1800, "events": events},
            "metadata": metadata}
