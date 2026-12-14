"""Map an annual empirical demand profile and sample configurable service days.

The training distribution is observed; generated requests are a modeled scenario.
Missing historical calendar dates are never filled with invented observations.
"""
from __future__ import annotations

from bisect import bisect_right
from collections import Counter
from datetime import date, datetime, time, timedelta
import json
import math
from pathlib import Path
import random
import statistics

MAX_GENERATED_EVENTS = 200000
PARATRANSIT_CAPACITY = 6
GENERATOR_VERSION = "annual_weekday_v2"
CALENDAR_POLICY_VERSION = "explicit_weekday_selection_v1"
WEEKDAY_NAMES = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")


def _cumulative(weights):
    result, running = [], 0
    for weight in weights:
        running += weight
        result.append(running)
    return result


def _integer(value, name, minimum=0):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or int(value) != value or value < minimum:
        raise ValueError(f"{name} must be an integer of at least {minimum}")
    return int(value)


def load_annual_model(filename, map_location):
    """Return mapped model and anonymous zones using the supplied map callback.

    ``map_location(lon, lat)`` returns road_id/x/y/snap_distance_m or raises a
    ValueError for an unmappable endpoint. Only locations used by retained atoms
    become zones, so rejected demand does not create unused vehicle depots.
    """
    filename = Path(filename)
    source = json.loads(filename.read_text(encoding="utf-8"))
    if source.get("schema_version") != 1:
        raise ValueError("Unsupported annual demand model schema")
    weekday_only = source.get("source", {}).get("weekday_only") is True
    active_weekdays = list(range(5 if weekday_only else 7))
    bin_seconds = _integer(source.get("bin_seconds"), "Annual time-bin seconds", 1)
    if 86400 % bin_seconds:
        raise ValueError("Annual time bins must divide a 24-hour day")
    mapped = []
    for location in source.get("locations", []):
        if not isinstance(location, list) or len(location) != 2:
            raise ValueError("Annual locations must be [longitude, latitude] pairs")
        try:
            mapped.append(map_location(*location))
        except (TypeError, ValueError, OverflowError):
            mapped.append(None)
    atoms, zones, zone_ids, retained_indices, filters = [], [], {}, {}, Counter()
    weighted_snap_sum = weighted_endpoint_count = 0
    largest_snap = 0.0
    total_passengers = 0
    for index, atom in enumerate(source.get("atoms", [])):
        if not isinstance(atom, list) or len(atom) != 5:
            raise ValueError("Annual atoms must contain origin, destination, time bin, passengers and count")
        origin, destination, time_bin, passengers, count = (
            _integer(value, "Annual atom value", 1 if i in (3, 4) else 0) for i, value in enumerate(atom))
        if origin >= len(mapped) or destination >= len(mapped) or time_bin >= 86400 // bin_seconds:
            raise ValueError("Annual atom references an invalid location or time bin")
        filters["source_valid_requests"] += count
        if passengers > PARATRANSIT_CAPACITY:
            filters["excluded_party_over_capacity"] += count
            continue
        points = [mapped[origin], mapped[destination]]
        if any(point is None for point in points):
            filters["excluded_unmapped_or_invalid_od"] += count
            continue
        keys = [(p["road_id"], round(p["x"] / 20), round(p["y"] / 20)) for p in points]
        if keys[0] == keys[1]:
            filters["excluded_same_zone"] += count
            continue
        ids = []
        for key, point in zip(keys, points):
            if key not in zone_ids:
                identifier = f"drt-{len(zone_ids) + 1}"
                zone_ids[key] = identifier
                zones.append({"id": identifier, "name": f"Paratransit zone {len(zone_ids)}",
                              "kind": "paratransit", "road_id": point["road_id"],
                              "x": point["x"], "y": point["y"],
                              "snap_distance_m": point.get("snap_distance_m", 0)})
            ids.append(zone_ids[key])
            distance = float(point.get("snap_distance_m", 0))
            weighted_snap_sum += count * distance
            weighted_endpoint_count += count
            largest_snap = max(largest_snap, distance)
        retained_indices[index] = len(atoms)
        atoms.append({"origin": ids[0], "destination": ids[1], "time_bin": time_bin,
                      "passengers": passengers, "weight": count})
        total_passengers += passengers * count
    if not atoms:
        raise ValueError("No annual demand remains after network and six-seat capacity filters")
    days, day_atoms = source.get("days", []), source.get("day_atoms", [])
    if len(days) != len(day_atoms):
        raise ValueError("Annual day metadata and sparse atom counts must align")
    training_indices = source.get("training_day_indices", [])
    if not training_indices or len(set(training_indices)) != len(training_indices):
        raise ValueError("Annual model needs unique observed training-day indices")
    daily_counts, seen_dates = [], set()
    weekday_counts = [[] for _ in range(7)]
    weekday_atoms = [Counter() for _ in range(7)]
    weekday_source_rows = [0] * 7
    weekday_status_counts = [Counter() for _ in range(7)]
    calendar_weekdays = Counter(date.fromisoformat(day["date"]).weekday() for day in days)
    counted_atoms = Counter()
    for value in training_indices:
        index = _integer(value, "Training-day index")
        if index >= len(days) or days[index].get("source_rows", 0) <= 0:
            raise ValueError("Training days must refer to dates with source records")
        service_date = date.fromisoformat(days[index]["date"])
        if service_date in seen_dates:
            raise ValueError("Observed training dates must be unique")
        seen_dates.add(service_date)
        weekday = service_date.weekday()
        if weekday not in active_weekdays:
            raise ValueError("A weekday-only study model cannot contain observed weekend training dates")
        weekday_source_rows[weekday] += days[index]["source_rows"]
        weekday_status_counts[weekday].update(days[index].get("status_counts", {}))
        count = 0
        for atom_index, atom_count in day_atoms[index]:
            atom_index = _integer(atom_index, "Daily atom index")
            atom_count = _integer(atom_count, "Daily atom count", 1)
            if atom_index >= len(source["atoms"]):
                raise ValueError("Daily count references an unknown annual atom")
            if atom_index in retained_indices:
                count += atom_count
                mapped_index = retained_indices[atom_index]
                weekday_atoms[weekday][mapped_index] += atom_count
                counted_atoms[mapped_index] += atom_count
        weekday_counts[weekday].append(count)
        daily_counts.append({"date": service_date.isoformat(), "weekday": weekday, "requests": count})
    total_weight = sum(atom["weight"] for atom in atoms)
    if any(counted_atoms[index] != atom["weight"] for index, atom in enumerate(atoms)):
        raise ValueError("Annual retained atom weights do not reconcile with observed training-day counts")
    pooled_mean = statistics.mean(day["requests"] for day in daily_counts)
    pooled_std = statistics.pstdev(day["requests"] for day in daily_counts)
    profiles, warnings = [], []
    for weekday, counts in enumerate(weekday_counts):
        active = weekday in active_weekdays
        observed = bool(counts)
        mean = (statistics.mean(counts) if observed else pooled_mean) if active else 0.0
        std = (statistics.pstdev(counts) if observed else pooled_std) if active else 0.0
        weights = (weekday_atoms[weekday] if observed else Counter({i: a["weight"] for i, a in enumerate(atoms)})) if active else Counter()
        indices = sorted(weights)
        positive_days = sum(count > 0 for count in counts)
        profile_warnings = []
        if active and not observed:
            profile_warnings.append(f"{WEEKDAY_NAMES[weekday]} has no source-present training dates; pooled retained volume and joint trips are an explicit fallback.")
        elif active and (positive_days < 5 or len(counts) < 5):
            profile_warnings.append(f"{WEEKDAY_NAMES[weekday]} has {positive_days} positive retained-demand days among {len(counts)} source-present dates; its weekday estimate is sparse.")
        if observed and not weights:
            profile_warnings.append(f"{WEEKDAY_NAMES[weekday]} has zero retained eligible requests on observed dates; generated mean is zero, which does not establish zero true demand.")
        warnings.extend(profile_warnings)
        profiles.append({
            "weekday": weekday, "weekday_name": WEEKDAY_NAMES[weekday],
            "active": active,
            "training_day_count": len(counts), "positive_demand_day_count": positive_days,
            "missing_source_day_count": calendar_weekdays[weekday] - len(counts) if active else 0,
            "excluded_calendar_day_count": 0 if active else calendar_weekdays[weekday],
            "source_rows": weekday_source_rows[weekday], "source_status_counts": dict(weekday_status_counts[weekday]),
            "profile_basis": "excluded_by_study_design" if not active else "weekday_observed" if observed else "pooled_fallback_no_observed_days",
            "empirical_mean_requests_per_day": mean, "empirical_std_requests_per_day": std,
            "empirical_daily_cv": std / mean if mean else 0.0,
            "retained_requests": sum(weights.values()) if observed else 0,
            "retained_atoms": len(weights) if observed else 0, "warnings": profile_warnings,
            "atom_indices": indices, "cumulative_weights": _cumulative(weights[i] for i in indices),
            "total_weight": sum(weights.values()),
        })
    active_profiles = [profile for profile in profiles if profile["active"]]
    mean = statistics.mean(profile["empirical_mean_requests_per_day"] for profile in active_profiles)
    residual_std = math.sqrt(statistics.mean(profile["empirical_std_requests_per_day"] ** 2 for profile in active_profiles))
    cv = residual_std / mean if mean else 0.0
    # Source-present cancellation-only dates count as observed zero eligible
    # demand, but are not proof that all unmet demand was recorded.
    warnings.append("Source-present zero days include cancellation-only or filtered dates; absent dates are excluded."
                    + (" Saturday and Sunday are intentionally excluded by this study design."
                       if weekday_only else " Sparse weekend observations do not establish complete weekend demand coverage."))
    weekday_scope = "five Monday-Friday" if weekday_only else "seven weekday"
    active_calendar_days = sum(calendar_weekdays[wd] for wd in active_weekdays)
    cumulative = _cumulative(atom["weight"] for atom in atoms)
    public_profiles = [{key: value for key, value in profile.items()
                        if key not in {"atom_indices", "cumulative_weights", "total_weight"}} for profile in profiles]
    audit = {
        "source": source.get("source", {}), "profile_source": "Annual Ecolane weekday-conditioned OD / time / party profile",
        "generator_version": GENERATOR_VERSION,
        "calendar_policy_version": CALENDAR_POLICY_VERSION,
        "weekday_only": weekday_only, "active_weekdays": active_weekdays,
        "source_path": str(filename), "calendar_day_count": len(days),
        "source_counts": source.get("counts", {}), "source_summary": source.get("summary", {}),
        "training_day_count": len(daily_counts), "missing_source_day_count": active_calendar_days - len(daily_counts),
        "active_calendar_day_count": active_calendar_days, "excluded_calendar_day_count": len(days) - active_calendar_days,
        "mean_denominator": f"Equal-weight mean of {weekday_scope} means; each observed active weekday mean includes source-present zero retained-demand dates and excludes missing dates. Unobserved active weekdays use the audited pooled fallback. Intentionally excluded weekdays never generate demand.",
        "retained_requests": total_weight, "retained_passengers": total_passengers,
        "retained_atoms": len(atoms), "demand_zones": len(zones), "bin_seconds": bin_seconds,
        "capacity": PARATRANSIT_CAPACITY, "filters": dict(filters),
        "empirical_mean_requests_per_day": mean, "empirical_daily_cv": cv,
        "empirical_residual_std_requests_per_day": residual_std,
        "pooled_observed_mean_requests_per_day": pooled_mean,
        "pooled_observed_std_requests_per_day": pooled_std,
        "pooled_observed_daily_cv": pooled_std / pooled_mean if pooled_mean else 0.0,
        "weekday_profiles": public_profiles, "warnings": warnings,
        "daily_training_counts": daily_counts,
        "mapping": {"mean_snap_m": weighted_snap_sum / weighted_endpoint_count,
                    "largest_snap_m": largest_snap},
        "source_preparation": {"definitions": source.get("definitions", {}),
                               "limitations": source.get("limitations", [])},
        "definitions": {
            "generation": "Weekday-conditioned annual joint OD/time/party sampling after road and six-seat filters; original dates describe training coverage, not historical replay.",
            "weekday_statistics": "Per-weekday population mean and standard deviation use source-present dates, including zero retained requests. Missing dates are excluded; an entirely unobserved weekday uses an audited pooled fallback.",
            "mean_normalization": f"Mean requests/day is the equal-weight average of {weekday_scope} conditional means; base mean and multiplier scale active weekdays proportionally.",
            "variability": f"Residual CV is the square root of the equally weighted {weekday_scope} within-weekday variances, divided by their mean; between-weekday mean differences are excluded.",
            "time_basis": source.get("definitions", {}).get("time_basis", "Source pickup-time basis"),
            "capacity": "Only mapped joint atoms with positive party sizes at most six are retained; larger parties are excluded rather than capped.",
        },
        "limitations": [item for item in source.get("limitations", [])
                        if "generating all simulation days from a pooled profile" not in item] + warnings,
    }
    return {"model": {"atoms": atoms, "cumulative_weights": cumulative, "total_weight": total_weight,
                      "generator_version": GENERATOR_VERSION, "weekday_profiles": profiles,
                      "calendar_policy_version": CALENDAR_POLICY_VERSION,
                      "weekday_only": weekday_only, "active_weekdays": active_weekdays,
                      "bin_seconds": bin_seconds, "default_params": {"mean_requests_per_day": mean,
                                                                       "daily_cv": cv, "seed": 42},
                      "audit": audit}, "stops": zones, "audit": audit}


def _seconds(value):
    parts = str(value).split(":")
    if len(parts) not in (2, 3):
        raise ValueError("Start time must be HH:MM or HH:MM:SS")
    try:
        hour, minute = int(parts[0]), int(parts[1])
        second = int(parts[2]) if len(parts) == 3 else 0
    except ValueError:
        raise ValueError("Start time must contain whole hours, minutes and seconds") from None
    if hour < 0 or not 0 <= minute < 60 or not 0 <= second < 60:
        raise ValueError("Start time is outside the valid service clock")
    return hour * 3600 + minute * 60 + second


def generate_annual_demand(model, *, service_date, start_time, duration_seconds,
                           mean_requests_per_day=None, daily_cv=None, seed=42, multiplier=1):
    """Generate weekday-conditioned volume and joint OD/time/party requests.

    Global mean equally weights active weekdays (five in a weekday-only study,
    otherwise seven). Global CV is the
    RMS within-weekday standard deviation divided by that mean, excluding
    variation between weekday means. At default parameters each weekday uses
    its empirical mean and population standard deviation. Positive intensities
    are lognormal, with unbiased integer rounding and within-bin time jitter.
    Independent volume/trip streams for each date keep controls comparable.
    """
    defaults = model["default_params"]
    base_mean = float(defaults["mean_requests_per_day"] if mean_requests_per_day is None else mean_requests_per_day)
    scale = float(multiplier)
    if isinstance(multiplier, bool) or not math.isfinite(scale) or not 0 <= scale <= 3:
        raise ValueError("Demand multiplier must be between 0 and 3")
    mean = base_mean * scale
    cv = float(defaults["daily_cv"] if daily_cv is None else daily_cv)
    if isinstance(mean_requests_per_day, bool) or not math.isfinite(base_mean) or not 0 <= base_mean <= 5000 or not 0 <= mean <= 5000:
        raise ValueError("Mean requests per day must be between 0 and 5,000")
    cv_max = max(3.0, defaults["daily_cv"])
    if isinstance(daily_cv, bool) or not math.isfinite(cv) or not 0 <= cv <= cv_max:
        raise ValueError(f"Daily demand CV must be between 0 and {cv_max:g}")
    seed = _integer(seed, "Demand seed")
    if seed > 4294967295:
        raise ValueError("Demand seed must be at most 4294967295")
    duration = float(duration_seconds)
    if not math.isfinite(duration) or not 0 < duration <= 31 * 86400:
        raise ValueError("Demand window must be positive and at most 31 days")
    start = datetime.combine(date.fromisoformat(service_date), time()) + timedelta(seconds=_seconds(start_time))
    end = start + timedelta(seconds=duration)
    current = start.replace(hour=0, minute=0, second=0, microsecond=0)
    audit = model["audit"]
    active_weekdays = model.get("active_weekdays", list(range(7)))
    weekday_only = active_weekdays == list(range(5))
    profiles = model.get("weekday_profiles")
    warnings = list(audit.get("warnings", []))
    if profiles is None:
        # Compatibility for externally supplied in-memory models; never imply
        # that a legacy pooled profile contains weekday observations.
        warnings.append("This legacy model lacks weekday training counts; every weekday uses an explicit pooled fallback.")
        profiles = [{
            "weekday": weekday, "weekday_name": WEEKDAY_NAMES[weekday],
            "active": weekday in active_weekdays,
            "training_day_count": 0, "positive_demand_day_count": 0,
            "missing_source_day_count": 0, "source_rows": 0,
            "profile_basis": "legacy_pooled_fallback" if weekday in active_weekdays else "excluded_by_study_design",
            "empirical_mean_requests_per_day": defaults["mean_requests_per_day"] if weekday in active_weekdays else 0.0,
            "empirical_std_requests_per_day": defaults["mean_requests_per_day"] * defaults["daily_cv"] if weekday in active_weekdays else 0.0,
            "empirical_daily_cv": defaults["daily_cv"], "warnings": [warnings[-1]],
            "atom_indices": list(range(len(model["atoms"]))),
            "cumulative_weights": model["cumulative_weights"], "total_weight": model["total_weight"],
        } for weekday in range(7)]
    active_profiles = [profiles[wd] for wd in active_weekdays]
    reference_mean = statistics.mean(profile["empirical_mean_requests_per_day"] for profile in active_profiles)
    residual_std = math.sqrt(statistics.mean(profile["empirical_std_requests_per_day"] ** 2 for profile in active_profiles))
    deviation_shape = [profile["empirical_std_requests_per_day"] for profile in profiles]
    if not residual_std:
        deviation_shape = [profile["empirical_mean_requests_per_day"] for profile in profiles]
        residual_std = math.sqrt(statistics.mean(deviation_shape[wd] ** 2 for wd in active_weekdays))
        if cv:
            warnings.append("Empirical within-weekday variance is zero; requested positive variability allocates standard deviations proportional to weekday means.")
    effective_profiles = []
    for profile, deviation in zip(profiles, deviation_shape):
        effective = {key: value for key, value in profile.items()
                     if key not in {"atom_indices", "cumulative_weights", "total_weight"}}
        weekday_mean = mean * profile["empirical_mean_requests_per_day"] / reference_mean
        weekday_std = mean * cv * deviation / residual_std if residual_std else 0.0
        effective.update({"effective_mean_requests_per_day": weekday_mean,
                          "effective_std_requests_per_day": weekday_std,
                          "effective_daily_cv": weekday_std / weekday_mean if weekday_mean else 0.0})
        effective_profiles.append(effective)
    events, daily, sampled_total = [], [], 0
    while current < end:
        weekday = current.weekday()
        profile, effective = profiles[weekday], effective_profiles[weekday]
        weekday_mean = effective["effective_mean_requests_per_day"]
        weekday_cv = effective["effective_daily_cv"]
        sigma = math.sqrt(math.log1p(weekday_cv * weekday_cv)) if weekday_cv else 0.0
        mu = math.log(weekday_mean) - sigma * sigma / 2 if weekday_mean else 0.0
        rng_prefix = f"{GENERATOR_VERSION}:{seed}:{current.date().isoformat()}"
        volume_rng = random.Random(f"{rng_prefix}:volume")
        trip_rng = random.Random(f"{rng_prefix}:trips")
        intensity = volume_rng.lognormvariate(mu, sigma) if weekday_mean and weekday_cv else weekday_mean
        count = math.floor(intensity)
        fraction = intensity - count
        if fraction and volume_rng.random() < fraction:
            count += 1
        sampled_total += count
        if sampled_total > MAX_GENERATED_EVENTS:
            raise ValueError("Generated demand exceeds 200,000 requests; reduce the mean, variability or duration")
        retained_count = retained_passengers = 0
        for _ in range(count):
            position = bisect_right(profile["cumulative_weights"], trip_rng.random() * profile["total_weight"])
            index = profile["atom_indices"][position]
            atom = model["atoms"][index]
            clock = current + timedelta(seconds=atom["time_bin"] * model["bin_seconds"]
                                        + trip_rng.randrange(model["bin_seconds"]))
            if not start <= clock < end:
                continue
            events.append({"time_seconds": (clock - start).total_seconds(), "origin": atom["origin"],
                           "destination": atom["destination"], "passengers": atom["passengers"], "mode": "taxi"})
            retained_count += 1
            retained_passengers += atom["passengers"]
        daily.append({"date": current.date().isoformat(), "weekday": weekday,
                      "active": weekday in active_weekdays,
                      "weekday_name": WEEKDAY_NAMES[weekday], "requests": retained_count,
                      "passengers": retained_passengers, "sampled_day_requests": count,
                      "sampled_day_intensity": intensity, "expected_day_requests": weekday_mean,
                      "expected_day_std": effective["effective_std_requests_per_day"],
                      "profile_basis": profile["profile_basis"]})
        current += timedelta(days=1)
    events.sort(key=lambda event: event["time_seconds"])
    settings = {
        "kind": "annual_empirical", "mean_requests_per_day": mean, "daily_cv": cv, "seed": seed,
        "generator_version": GENERATOR_VERSION, "daily_cv_max": cv_max,
        "calendar_policy_version": CALENDAR_POLICY_VERSION,
        "weekday_only": weekday_only, "active_weekdays": list(active_weekdays),
        "base_mean_requests_per_day": base_mean, "multiplier": scale,
        "profile_source": audit["profile_source"], "generated_requests": len(events),
        "generated_passengers": sum(event["passengers"] for event in events), "daily_counts": daily,
        "training_day_count": audit["training_day_count"], "source": audit["source"],
        "empirical_mean_requests_per_day": defaults["mean_requests_per_day"],
        "empirical_daily_cv": defaults["daily_cv"], "bin_seconds": model["bin_seconds"],
        "weekday_profiles": effective_profiles, "warnings": warnings,
        "pooled_observed_mean_requests_per_day": audit.get("pooled_observed_mean_requests_per_day"),
        "pooled_observed_std_requests_per_day": audit.get("pooled_observed_std_requests_per_day"),
        "capacity": PARATRANSIT_CAPACITY,
        "description": "Generated requests use the calendar weekday's observed volume and joint origin/destination, time-of-day and party-size frequencies; this is not a historical week replay.",
        "normalization_definition": ("Mean requests/day is the equal-weight average of five Monday-Friday means; Saturday and Sunday are excluded from the study and always generate zero requests."
            if weekday_only else "Mean requests/day is the equal-weight average of seven weekday means.") + " The base mean and multiplier scale active weekday means proportionally, independently of the selected window's weekday mix.",
        "variability_definition": ("CV = sqrt(mean of five Monday-Friday within-weekday intensity variances) / mean of their five intensities;"
            if weekday_only else "CV = sqrt(mean of seven within-weekday intensity variances) / mean of seven weekday intensities;") + " between-weekday mean differences are excluded. It scales empirical weekday standard deviations proportionally. CV 0 fixes each active weekday intensity; unbiased fractional integer rounding adds at most 0.25 request-squared conditional variance.",
        "calendar_assumption": "Each active weekday uses its source-present dates, including zero retained eligible demand; missing dates are excluded. An active weekday without any source-present dates uses the explicitly audited pooled fallback. " + ("Saturday and Sunday are intentionally excluded; their zero simulated demand is a study restriction, not an observed no-demand claim."
            if weekday_only else "Sparse observed weekends are retained with coverage warnings, not inferred as complete demand coverage."),
        "rng_policy": "Independent seeded streams per calendar date for daily volume and joint trip/time sampling. At a fixed seed and CV, increasing the multiplier preserves each day's trip prefix and cannot reduce its request count.",
        "partial_day_assumption": "Mean requests/day describes a full 24 hours. Partial first/last days retain only sampled requests inside the selected time window.",
    }
    return {"demand": {"mode": "events", "max_wait_seconds": 1800, "seed": seed, "events": events},
            "demand_model": settings}
