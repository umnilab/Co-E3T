"""Validation and bounded native uploads for dated bus supply replay."""
from collections import defaultdict
import json
import math


def validate_schedule(line):
    schedule = line["schedule"]
    if not isinstance(schedule, list) or not 1 <= len(schedule) <= 10000:
        raise ValueError("A timetable needs 1–10,000 scheduled trips")
    full = line["stops"]
    for run in schedule:
        if not isinstance(run, dict):
            raise ValueError("Each scheduled trip must be an object")
        stops = run.get("stop_ids", full)
        if (not isinstance(stops, list) or len(stops) < 2 or len(set(stops)) != len(stops)
                or any(stop not in full for stop in stops)
                or [full.index(stop) for stop in stops] != sorted(full.index(stop) for stop in stops)):
            raise ValueError("Scheduled stop IDs must be an ordered subset of the route")
        def numbers(key, fallback=None):
            values = run.get(key, fallback)
            if (not isinstance(values, list) or len(values) != len(stops)
                    or any(isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) for v in values)):
                raise ValueError(f"Each scheduled trip needs one finite {key} value per served stop")
            if values[0] < 0 or any(b < a for a, b in zip(values, values[1:])):
                raise ValueError("Scheduled times and distances must be nonnegative and in stop order")
            return values
        departures = numbers("departure_seconds")
        arrivals = numbers("arrival_seconds", departures)
        if any(a > d for a, d in zip(arrivals, departures)) or any(d > a for d, a in zip(departures, arrivals[1:])):
            raise ValueError("Scheduled stop dwell intervals must not overlap")
        for key in ("stop_distance_m", "arrival_distance_m", "departure_distance_m"):
            if key in run:
                numbers(key)
    line["schedule"] = sorted(schedule, key=lambda row: row["departure_seconds"][0])
    line["runs"] = len(schedule)


def native_records(supply, lines, stops, start_tick, step_size):
    """Quantize every clock consistently; zero-relative arrivals begin next tick.

    No trajectory crosses the HTTP state boundary. Each native source vehicle
    persists across its dated route changes; split uploads retain that identity.
    """
    if supply.get("mode") != "observed_replay":
        raise ValueError("Unknown observed bus supply mode")
    zones = {stop["id"]: stop["zone_id"] for stop in stops}
    routes = {line["id"]: line for line in lines}
    gap = supply.get("max_interpolation_gap_seconds")
    if isinstance(gap, bool) or not isinstance(gap, (int, float)) or not math.isfinite(gap) or gap <= 0:
        raise ValueError("Observed interpolation gap must be positive and finite")
    gap_ticks = math.ceil(gap / step_size)
    def tick(seconds):
        if isinstance(seconds, bool) or not isinstance(seconds, (float, int)) or not math.isfinite(seconds) or seconds < 0:
            raise ValueError("Observed replay seconds must be finite and nonnegative")
        return start_tick + max(1, math.ceil(seconds / step_size - 1e-8))
    by_vehicle = defaultdict(list)
    run_ids = set()
    for source in supply["runs"]:
        identifier = source.get("source_run_id")
        if not isinstance(identifier, str) or not identifier.strip() or identifier in run_ids:
            raise ValueError("Observed source run IDs must be nonempty and globally unique")
        run_ids.add(identifier)
        vehicle_id = str(source["source_vehicle_id"])
        if not vehicle_id.strip() or len(vehicle_id) > 256 or source.get("source_kind") not in {"gps", "timetable"}:
            raise ValueError("Observed vehicle identity or source kind is invalid")
        if source["line_id"] not in routes:
            raise ValueError("Observed run refers to an unknown route")
        route = routes[source["line_id"]]
        check = {"stops": route["stops"], "schedule": [source]}
        validate_schedule(check)
        arrivals = list(map(tick, source["arrival_seconds"]))
        departures = list(map(tick, source["departure_seconds"]))
        if any(d >= a for d, a in zip(departures, arrivals[1:])):
            raise ValueError("Observed stop events collapse onto one native tick; use a smaller step size")
        points = []
        for seconds, x, y in source["trajectory"]:
            if not all(isinstance(v, (float, int)) and not isinstance(v, bool) and math.isfinite(v) for v in (x, y)):
                raise ValueError("Observed coordinates must be finite")
            row = [tick(seconds), x, y]
            if points and row[0] < points[-1][0]:
                raise ValueError("Observed trajectory must be ordered")
            if points and row[0] == points[-1][0]:
                points[-1] = row
            else:
                points.append(row)
        if not 2 <= len(points) <= 100000 or points[0][0] > arrivals[0] or points[-1][0] < departures[-1]:
            raise ValueError("Observed stop service must be bounded by trajectory evidence")
        if any(b[0] - a[0] > gap_ticks for a, b in zip(points, points[1:])):
            raise ValueError("Observed trajectory exceeds the bounded interpolation gap")
        by_vehicle[vehicle_id].append({
            "sourceRunId": source["source_run_id"], "routeName": source["line_id"],
            "sourceKind": source["source_kind"], "stopZoneIds": [zones[sid] for sid in source["stop_ids"]],
            "arrivalTicks": arrivals, "departureTicks": departures, "trajectory": points})
    for identifier, runs in sorted(by_vehicle.items()):
        runs.sort(key=lambda run: (run["arrivalTicks"][0], run["sourceRunId"]))
        if any(a["departureTicks"][-1] >= b["arrivalTicks"][0] for a, b in zip(runs, runs[1:])):
            raise ValueError(f"Observed vehicle {identifier} has overlapping runs")
        header = {"sourceVehicleId": identifier, "passengerCapacity": 40,
                  "transformCoordinates": True,
                  "maxInterpolationGapTicks": gap_ticks}
        chunk, size = [], 0
        for run in runs:
            length = len(json.dumps(run, separators=(",", ":")))
            if chunk and (size + length > 350000 or len(chunk) >= 1000):
                yield {**header, "runs": chunk}
                chunk, size = [], 0
            chunk.append(run)
            size += length
        if chunk:
            yield {**header, "runs": chunk}
