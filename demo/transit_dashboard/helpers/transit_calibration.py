"""Auditable calibration ingredients for a recorded transit-demand replay.

This module measures input fidelity. It does not fit a model or interpret a
pending passenger's wait as the waiting time of a completed historical trip.
All output is JSON-compatible, and absent evidence stays ``None``.
"""
from __future__ import annotations

import math
from bisect import bisect_left, bisect_right
from datetime import date, timedelta


def _number(value):
    if isinstance(value, bool):
        return None
    try:
        value = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return value if math.isfinite(value) else None


def _clock_seconds(value):
    try:
        parts = [float(part) for part in str(value).split(":")]
        if len(parts) not in (2, 3):
            return 0.0
        return parts[0] * 3600 + parts[1] * 60 + (parts[2] if len(parts) == 3 else 0)
    except ValueError:
        return 0.0


def _injection_time(event_seconds, step_size):
    # An event between ticks is injected on the next tick, never before it.
    if step_size is not None and step_size > 0:
        event_seconds = math.ceil(event_seconds / step_size - 1e-8) * step_size
    return event_seconds


def _count_bounds(before, through, policy):
    if policy == "exclusive":
        return before, before
    if policy == "inclusive":
        return through, through
    return before, through


def _exact(bounds):
    return bounds[0] if bounds[0] == bounds[1] else None


def _interval_gap(actual, bounds):
    if actual is None:
        return None
    return actual - min(max(actual, bounds[0]), bounds[1])


def _service_hour(value):
    """Accept numeric hours and importer clock labels without wrapping at 24."""
    hour = _number(value)
    if hour is None and isinstance(value, str):
        parts = value.split(":")
        if len(parts) in (2, 3) and all(_number(part) == 0 for part in parts[1:]):
            hour = _number(parts[0])
    return int(hour) if hour is not None and hour >= 0 and hour.is_integer() else None


def _date(value):
    try:
        return date.fromisoformat(str(value))
    except (TypeError, ValueError):
        return None


_UNKNOWN_COVERAGE = {"no_source_rows", "no_data", "missing", "unavailable", "unknown"}
_REPLAY_COUNTS = ("planned_requests", "planned_passengers", "due_requests", "due_passengers",
                  "due_requests_min", "due_requests_max", "due_passengers_min", "due_passengers_max")


def _coverage(row):
    value = row.get("coverage", row.get("status"))
    if isinstance(value, dict):
        value = value.get("status")
    return str(value).lower() if value is not None else None


def _hour_bucket(service_hour, base_date, is_events, coverage=None):
    day = base_date + timedelta(days=service_hour // 24) if base_date else None
    hour = service_hour % 24 if base_date else service_hour
    return {"date": day.isoformat() if day else None, "service_date": day.isoformat() if day else None,
            "weekday": day.strftime("%A") if day else None, "hour": hour, "service_hour": service_hour,
            "hour_label": f"{day.isoformat()} {hour:02d}:00" if day else f"{hour:02d}:00",
            "coverage": coverage or "unknown", "source_requests": None, "source_passengers": None,
            "raw_source_requests": None, "raw_source_rows": None,
            "retained_source_requests": None, "retained_source_passengers": None,
            **{key: 0 if is_events else None for key in _REPLAY_COUNTS}}


def _source_counts(bucket, row, coverage=None):
    coverage = _coverage(row) or coverage
    retained = _number(row.get("requests"))
    passengers = _number(row.get("passengers"))
    bucket["retained_source_requests"] = retained
    bucket["retained_source_passengers"] = passengers
    bucket["source_requests"] = None if coverage in _UNKNOWN_COVERAGE else retained
    bucket["source_passengers"] = None if coverage in _UNKNOWN_COVERAGE else passengers
    bucket["raw_source_requests"] = _number(row.get("source_requests"))
    bucket["raw_source_rows"] = _number(row.get("source_rows"))
    bucket["coverage"] = coverage or ("observed_records" if retained is not None else "unknown")
    if row.get("coverage_note"):
        bucket["coverage_note"] = str(row["coverage_note"])


def _calendar_buckets(metadata, observed, is_events):
    """Date-keyed coverage prevents one Monday's 08:00 overwriting Tuesday's."""
    base_date = _date(metadata.get("service_date"))
    daily_rows = observed.get("daily_requests", [])
    day_rows = {str(row.get("date", row.get("service_date"))): row for row in daily_rows}
    start = _clock_seconds(metadata.get("start_time", "00:00"))
    hourly = {}
    duration = _number(metadata.get("duration_seconds"))
    # The importer bounds the study window; also guard diagnostics against a
    # malformed unbounded duration supplied by an external manifest.
    if duration is not None and 0 < duration <= 31 * 86400:
        for hour in range(math.floor(start / 3600), math.ceil((start + duration) / 3600)):
            day = (base_date + timedelta(days=hour // 24)).isoformat() if base_date else None
            hourly[hour] = _hour_bucket(hour, base_date, is_events, _coverage(day_rows.get(day, {})))
    for row in observed.get("hourly_requests", []):
        hour = _service_hour(row.get("hour"))
        if hour is None:
            continue
        row_date = _date(row.get("date", row.get("service_date")))
        if row_date and base_date:
            hour += (row_date - base_date).days * 24
        if hour < 0:
            continue
        bucket = hourly.setdefault(hour, _hour_bucket(hour, base_date, is_events))
        _source_counts(bucket, row, _coverage(day_rows.get(bucket["date"], {})))
    return base_date, hourly, day_rows


def _daily_buckets(hourly, day_rows, base_date, is_events):
    daily = {}
    numeric = ("source_requests", "source_passengers", "raw_source_requests", "raw_source_rows",
               "retained_source_requests", "retained_source_passengers", *_REPLAY_COUNTS)
    for bucket in hourly:
        key = bucket["date"] or f"day-{bucket['service_hour'] // 24 + 1}"
        day = daily.setdefault(key, {"date": bucket["date"], "service_date": bucket["date"],
                                    "weekday": bucket["weekday"], "coverage": "unknown", "hours": []})
        day["hours"].append(bucket)
    # Retain explicit daily observations even when no hourly data was provided.
    for key in day_rows:
        parsed = _date(key)
        if parsed is not None:
            daily.setdefault(key, {"date": key, "service_date": key,
                                  "weekday": parsed.strftime("%A"), "coverage": "unknown", "hours": []})
    for key, day in daily.items():
        hours = day.pop("hours")
        for field in numeric:
            values = [row[field] for row in hours]
            day[field] = sum(values) if values and all(value is not None for value in values) else None
        coverage = {_coverage(row) for row in hours}
        day["coverage"] = (next(iter(coverage)) if len(coverage) == 1 else
                           "partial" if coverage & _UNKNOWN_COVERAGE else "observed_records")
        if key in day_rows:
            _source_counts(day, day_rows[key], day["coverage"])
        if not is_events:
            for field in _REPLAY_COUNTS:
                day[field] = None
        day["observed_hours"] = sum(row["source_requests"] is not None for row in hours)
        day["window_hours"] = len(hours)
    return [daily[key] for key in sorted(daily)]


def _measure(key, label, unit, observed=None, simulated=None, note="", comparable=False):
    observed, simulated = _number(observed), _number(simulated)
    gap = simulated - observed if comparable and observed is not None and simulated is not None else None
    return {"key": key, "label": label, "unit": unit, "observed": observed,
            "simulated": simulated, "gap": gap,
            "status": ("comparison" if gap is not None else "simulation_only" if simulated is not None
                       else "reference_only" if observed is not None else "unavailable"), "note": note}


def _injection_measure(key, label, unit, bounds, actual, is_events):
    note = "Input injection check; this is not a calibration of service performance."
    result = _measure(key, label, unit, _exact(bounds) if is_events else None,
                      actual, note, is_events)
    if is_events and bounds[0] != bounds[1]:
        result.update(expected_min=bounds[0], expected_max=bounds[1],
                      gap=_interval_gap(actual, bounds), status="boundary_ambiguous",
                      note=(f"Expected {bounds[0]:g}–{bounds[1]:g} {unit}: events fall on the current tick, "
                            "but its before/after-injection boundary policy was not supplied. "
                            "Difference measures only counts outside this interval; zero does not resolve endpoint timing."))
    return result


def calibration_report(metadata, demand, elapsed_seconds, metrics, history):
    """Return source coverage, time-aware replay checks, and service limitations.

    ``metadata`` is the baseline import manifest. Optional ``step_size`` ensures
    boundary checks use the simulator tick grid. Optional
    ``injection_boundary_policy`` is ``inclusive`` or ``exclusive``; absent or
    unknown policy produces a count interval at an event boundary. Events whose
    injection tick reaches the study horizon are excluded under either policy.
    ``baseline_modified`` suppresses
    source comparisons after the experiment's plan or demand has been edited.
    ``observed`` counts must describe the retained, mapped records, in the same
    service date/window as ``demand.events``. Raw source totals belong in filters.
    """
    metadata, demand, metrics = metadata or {}, demand or {}, metrics or {}
    observed = metadata.get("observed") or {}
    elapsed = max(0, _number(elapsed_seconds) or 0)
    step_size = _number(metadata.get("step_size"))
    policy = metadata.get("injection_boundary_policy")
    policy = policy if isinstance(policy, str) and policy in {"inclusive", "exclusive"} else "unknown"
    horizon = _number(metadata.get("duration_seconds"))
    horizon = horizon if horizon is not None and horizon > 0 else None
    modified = bool(metadata.get("baseline_modified"))
    annual_model = metadata.get("demand_model") or {}
    is_annual = annual_model.get("kind") == "annual_empirical"
    is_events = demand.get("mode") == "events"
    available = metadata.get("status") == "ready" and is_events
    comparable = available and not modified and not is_annual
    start = _clock_seconds(metadata.get("start_time", "00:00"))
    base_date, hourly, day_rows = _calendar_buckets(metadata, observed, is_events)
    if is_annual:
        for bucket in hourly.values():
            bucket["coverage"] = "modeled_from_annual_profile"
    total_requests = total_passengers = 0
    request_bounds, passenger_bounds = [0, 0], [0, 0]
    injection_times = []
    for event in demand.get("events", []) if is_events else []:
        seconds, passengers = _number(event.get("time_seconds")), _number(event.get("passengers", 1))
        if seconds is None or passengers is None:
            continue  # TransitService validates normal inputs; avoid NaN in exported diagnostics.
        hour = int((start + seconds) // 3600)
        bucket = hourly.setdefault(hour, _hour_bucket(hour, base_date, is_events))
        total_requests += 1
        total_passengers += passengers
        injection = _injection_time(seconds, step_size)
        within_horizon = horizon is None or injection < horizon - 1e-8
        if within_horizon:
            injection_times.append(injection)
        bucket["planned_requests"] += 1
        bucket["planned_passengers"] += passengers
        bounds = _count_bounds(int(within_horizon and elapsed > 0 and injection < elapsed - 1e-8),
                               int(within_horizon and injection <= elapsed + 1e-8), policy)
        for index, suffix in enumerate(("min", "max")):
            request_bounds[index] += bounds[index]
            passenger_bounds[index] += bounds[index] * passengers
            bucket[f"due_requests_{suffix}"] += bounds[index]
            bucket[f"due_passengers_{suffix}"] += bounds[index] * passengers

    injected_requests = _number(metrics.get("generated_requests"))
    injected_passengers = _number(metrics.get("generated_passengers"))
    hourly_rows = [hourly[hour] for hour in sorted(hourly)]
    for bucket in hourly_rows:
        for unit in ("requests", "passengers"):
            bucket[f"due_{unit}"] = _exact((bucket[f"due_{unit}_min"], bucket[f"due_{unit}_max"]))
    daily_rows = _daily_buckets(hourly_rows, day_rows, base_date, is_events)
    replay = {"expected_requests": _exact(request_bounds) if is_events else None,
              "expected_passengers": _exact(passenger_bounds) if is_events else None,
              "expected_requests_min": request_bounds[0] if is_events else None,
              "expected_requests_max": request_bounds[1] if is_events else None,
              "expected_passengers_min": passenger_bounds[0] if is_events else None,
              "expected_passengers_max": passenger_bounds[1] if is_events else None,
              "injected_requests": injected_requests, "injected_passengers": injected_passengers,
              "request_gap": _interval_gap(injected_requests, request_bounds) if is_events else None,
              "passenger_gap": _interval_gap(injected_passengers, passenger_bounds) if is_events else None,
              "injection_boundary_policy": policy,
              "boundary_status": "ambiguous" if is_events and request_bounds[0] != request_bounds[1] else "exact",
              "total_requests": total_requests if is_events else None,
              "total_passengers": total_passengers if is_events else None,
              "source_requests": _number(observed.get("requests")),
              "source_passengers": _number(observed.get("passengers")),
              "source_request_gap": total_requests - _number(observed.get("requests")) if comparable and _number(observed.get("requests")) is not None else None,
              "hourly": hourly_rows, "daily": daily_rows,
              "interval": ("[0, elapsed_seconds)" if policy == "exclusive" else "[0, elapsed_seconds]" if policy == "inclusive"
                           else "Current-tick injection policy unknown; counts range from strictly before through the current tick")
                          + "; non-grid events round up to the next simulator tick; horizon-tick events are excluded",
              "hourly_note": "Calendar dates and local service hours identify each bucket. Source requests/passengers are retained mapped inputs; raw source requests are eligible records before mapping, while raw source rows include excluded statuses. No-source days stay unavailable, not observed zero demand. Planned/due events are replay inputs, not measured service outcomes."}
    if is_annual:
        replay["hourly_note"] = ("Planned/due requests are a seeded sample from the annual empirical profile. "
                                 "All simulation days use the pooled observed-day distribution, including weekends. "
                                 "These dates are simulated inputs, not historical daily observations.")

    taxi_generated = _number(metrics.get("generated_taxi_passengers"))
    taxi_completed = _number(metrics.get("completed_taxi_passengers"))
    completion_percent = (100 * taxi_completed / taxi_generated
                          if taxi_generated and taxi_completed is not None else None)
    observed_statistics = {}
    for key, label, unit, definition in (
        ("in_vehicle_minutes", "Completed-trip in-vehicle time", "minutes",
         "Reported actual on-board duration for retained mapped completed trips."),
        ("detour_ratio", "Completed-trip detour ratio", "ratio",
         "Reported actual on-board duration divided by the source's direct estimated duration."),
        ("pickup_lateness_minutes", "Pickup lateness", "minutes",
         "Signed actual pickup arrival minus desired pickup time; this is not passenger waiting time."),
    ):
        raw = (observed.get("calibration") or {}).get(key) or {}
        observed_statistics[key] = {"label": label, "unit": unit, "n": _number(raw.get("n")),
                                    "mean": _number(raw.get("mean")), "median": _number(raw.get("median")),
                                    "definition": raw.get("definition") or definition}
    has_trip_outcomes = any(row["n"] and row["mean"] is not None for row in observed_statistics.values())
    measures = [
        _measure("demand_requests", "Imported demand records", "requests", observed.get("requests"),
                 total_requests if is_events else None, "Retained mapped records in the selected service window.", comparable),
        _injection_measure("injected_requests", "Demand requests due so far", "requests", request_bounds,
                           injected_requests, is_events),
        _injection_measure("injected_passengers", "Demand passengers due so far", "passengers", passenger_bounds,
                           injected_passengers, is_events),
        _measure("completed_taxi_passengers", "Completed paratransit passengers", "passengers", simulated=taxi_completed,
                 note=("These observed trip statistics describe completed requests only; they are not a completion-rate denominator. See the separate empirical service targets."
                       if has_trip_outcomes else "No matched historical passenger-completion target is supplied for this replay.")),
        _measure("completed_taxi_percent", "Paratransit passengers completed so far", "%", simulated=completion_percent,
                 note="Completed / injected taxi passengers. Pending trips can still finish; this is not a final completion rate."),
        _measure("abandoned_taxi_passengers", "Abandoned paratransit passengers", "passengers",
                 simulated=metrics.get("abandoned_taxi_passengers"),
                 note="Simulator abandonment is not the same classification as historical supply-side failures."),
        _measure("completed_trip_wait_minutes", "Completed-trip wait", "minutes",
                 note="Request-creation and actual pickup times are required. Current pending wait is a different population."),
        _measure("completed_trip_in_vehicle_minutes", "Completed-trip in-vehicle time", "minutes",
                 observed=observed_statistics["in_vehicle_minutes"]["mean"],
                 note=("Observed mean uses retained mapped completed trips. Matched simulated completed-trip durations are not available."
                       if observed_statistics["in_vehicle_minutes"]["mean"] is not None else
                       "Matched realized trip durations are required; scheduled or requested times are not substitutes.")),
        _measure("completed_trip_detour_ratio", "Completed-trip detour ratio", "ratio",
                 observed=observed_statistics["detour_ratio"]["mean"],
                 note=("Observed mean uses actual on-board time / source direct estimated time for each retained completed trip; simulated ratios are unavailable."
                       if observed_statistics["detour_ratio"]["mean"] is not None else
                       "Requires matched realized trip duration and a documented direct-trip reference for each trip.")),
        _measure("pickup_lateness_minutes", "Pickup lateness", "minutes",
                 observed=observed_statistics["pickup_lateness_minutes"]["mean"],
                 note="Signed actual arrival minus desired pickup time. Early pickup is negative. This is not passenger waiting time."),
    ]
    limitations = list(metadata.get("limitations") or [])
    if is_annual:
        limitations.append("Annual demand uses empirical OD/time/party frequencies and configurable daily volume.")
    limitations.append("This report supplies source statistics and demand-injection diagnostics only. "
                       "Calibration status and pass/fail evidence are provided separately by the native calibration runs.")
    if modified:
        limitations.append("The baseline plan or demand was edited. Source-to-plan comparisons are disabled; replay checks use the current demand.")
    if not available:
        limitations.append("A real-data event baseline is required for observed source comparisons.")
    if step_size is None:
        limitations.append("Simulator tick size was not supplied; due-event checks assume event timestamps lie on the tick grid.")
    if replay["boundary_status"] == "ambiguous":
        limitations.append("Current-tick injection order was not supplied. Due counts are an explicit range at this event boundary; no exact endpoint fidelity claim is made.")
    if any(row["coverage"] in _UNKNOWN_COVERAGE or row["coverage"] == "partial" for row in daily_rows):
        limitations.append("Some calendar periods have no verified source coverage. Zero replay events there do not establish zero real demand.")
    if has_trip_outcomes:
        limitations.append("Observed trip statistics describe retained mapped completed trips only. They exclude cancellations/no-shows and do not identify unmet demand or a population completion rate.")
    samples = []
    injection_times.sort()
    for item in history or []:
        seconds = _number(item.get("seconds"))
        values = item.get("metrics", item)
        actual = _number(values.get("generated_requests"))
        if is_events and seconds is not None and actual is not None:
            bounds = _count_bounds(bisect_left(injection_times, seconds - 1e-8) if seconds > 0 else 0,
                                   bisect_right(injection_times, seconds + 1e-8), policy)
            samples.append({"seconds": seconds, "expected_requests": _exact(bounds),
                            "expected_requests_min": bounds[0], "expected_requests_max": bounds[1],
                            "boundary_status": "ambiguous" if bounds[0] != bounds[1] else "exact",
                            "injected_requests": actual, "request_gap": _interval_gap(actual, bounds)})
    return {"status": "ingredients" if available else "unavailable", "title": "Baseline and calibration checks",
            "service_date": metadata.get("service_date"), "start_time": metadata.get("start_time"),
            "end_date": metadata.get("end_date"), "end_time": metadata.get("end_time"),
            "elapsed_seconds": elapsed, "baseline_modified": modified, "source_comparison_available": comparable,
            "replay": replay, "measures": measures, "observed_statistics": observed_statistics,
            "history_checks": samples,
            "demand_model": annual_model or None,
            "annual_training": metadata.get("annual_training"),
            "settings": {"seed": demand.get("seed"), "max_wait_seconds": demand.get("max_wait_seconds"),
                         "fixed_transit": metadata.get("fixed_transit", {})},
            "reference": {"source": "Calibration.pptx", "slide": 6,
                          "label": "Historical example from supplied slides; not targets for this imported cohort",
                          "completed_requests_percent": 65, "supply_side_issue_requests_percent": 35,
                          "completed_trip_in_vehicle_minutes": {"mean": 10.53, "median": 8.60},
                          "completed_trip_wait_minutes": {"mean": 15.46, "median": 14.32},
                          "completed_trip_detour_ratio": {"mean": 1.59, "median": 1.41},
                          "note": "Slide 3 defines demand as completed plus supply-side failures, excluding cancel/no-show. These slide figures are historical examples; the selected source cohort and service denominator are documented separately in the empirical targets."},
            "limitations": limitations}
