"""Load the portable weekday effective-patience reference without hiding fit limits."""
from __future__ import annotations
import hashlib
import json
import math
from datetime import date
from pathlib import Path
from demo.transit_dashboard.helpers.transit_patience import validate_patience


def _number(value, label, lower, upper, integer=False):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{label} must be a numeric value between {lower} and {upper}")
    if not lower <= value <= upper or not math.isfinite(value) or (integer and int(value) != value):
        raise ValueError(f"{label} must be {'an integer' if integer else 'finite'} between {lower} and {upper}")
    return int(value) if integer else float(value)

def load_weekday_profile(path):
    path = Path(path)
    if not path.is_file():
        return None
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict) or value.get("schema_version") != 1 or value.get("kind") != "weekday_effective_patience":
        raise ValueError("Invalid weekday effective-patience reference")
    if not isinstance(value.get("fit_status"), str) or value["fit_status"] not in {"validated_proxy", "qualified_fit"}:
        raise ValueError("Weekday fit_status must be validated_proxy or qualified_fit")
    for key in ("message", "qualification"):
        if not isinstance(value.get(key), str) or not value[key].strip():
            raise ValueError(f"Weekday reference requires a nonempty {key}")
    if not isinstance(value.get("evaluation"), dict) or not value["evaluation"]:
        raise ValueError("Weekday reference requires recorded evaluation evidence")
    for key in ("period", "parameters", "inputs", "patience_policy"):
        if not isinstance(value.get(key), dict):
            raise ValueError(f"Weekday reference requires a {key} object")
    try:
        value["patience_policy"] = validate_patience(value["patience_policy"])
    except TypeError:
        raise ValueError("Weekday reference has malformed patience settings") from None
    if value["patience_policy"]["family"] == "disabled":
        raise ValueError("Weekday reference must specify an active patience model")
    try:
        monday = date.fromisoformat(value["period"]["service_date"]).weekday() == 0
    except (KeyError, TypeError, ValueError):
        raise ValueError("Weekday reference requires an ISO Monday service date") from None
    period = value["period"]
    if not monday or period.get("duration_seconds") != 432000 or period.get("start_time", "00:00:00") not in ("00:00", "00:00:00"):
        raise ValueError("Weekday reference must span Monday through Friday")
    parameters = value["parameters"]
    parameters["taxi_count"] = _number(parameters.get("taxi_count"), "Weekday taxi_count", 0, 1000, integer=True)
    parameters["dispatch_interval_seconds"] = _number(parameters.get("dispatch_interval_seconds"), "Weekday dispatch interval", .1, 3600)
    parameters["simulation_seed"] = _number(parameters.get("simulation_seed", 42), "Weekday simulation seed", 0, 2147483647, integer=True)
    parameters["demand_seed"] = _number(parameters.get("demand_seed", 42), "Weekday demand seed", 0, 4294967295, integer=True)
    for key in ("annual_model", "bus_gps"):
        entry = value["inputs"].get(key)
        if not isinstance(entry, dict) or not isinstance(entry.get("path"), str) or not entry["path"]:
            raise ValueError(f"Weekday {key} requires an input path")
        expected = entry.get("sha256")
        if not isinstance(expected, str) or len(expected) != 64 or any(c not in "0123456789abcdef" for c in expected.lower()):
            raise ValueError(f"Weekday {key} requires a SHA-256 input fingerprint")
        filename = (path.parent / entry["path"]).resolve()
        if not filename.is_file():
            raise ValueError(f"Weekday {key} input is unavailable: {filename}")
        if hashlib.sha256(filename.read_bytes()).hexdigest() != expected.lower():
            raise ValueError(f"Weekday {key} differs from the fitted reference")
        entry["resolved_path"] = str(filename)
    value["source_path"] = str(path.resolve())
    return value

def apply_default_arguments(args, profile, explicit):
    """Respect explicit CLI overrides while making the weekday study the default."""
    defaults = {
        "service_date": profile["period"]["service_date"], "days": 5,
        "start_time": profile["period"].get("start_time", "00:00:00"),
        "annual_model": Path(profile["inputs"]["annual_model"]["resolved_path"]),
        "bus_gps_path": Path(profile["inputs"]["bus_gps"]["resolved_path"]),
        "bus_supply": "observed", "gps_gap_policy": "unavailable",
        "taxi_count": profile["parameters"]["taxi_count"],
        "dispatch_interval_seconds": profile["parameters"]["dispatch_interval_seconds"],
        "simulation_seed": profile["parameters"].get("simulation_seed",42),
        "demand_seed": profile["parameters"].get("demand_seed",42),
        "max_wait_seconds": 86400,
        "feeder_distance_ratio": .75,
    }
    for name, value in defaults.items():
        explicit_gtfs = "--bus-supply" in explicit and getattr(args,"bus_supply",None) == "gtfs"
        different_date = ("--service-date" in explicit and
                          getattr(args,"service_date",None) != profile["period"]["service_date"])
        if name == "bus_gps_path" and (explicit_gtfs or different_date):
            continue
        if name == "bus_supply" and different_date and "--bus-supply" not in explicit:
            continue
        if name == "days" and "--duration-hours" in explicit:
            continue
        if "--"+name.replace("_","-") not in explicit:
            setattr(args,name,value)
    # Applying a fitted law to modified inputs is permitted, but its recorded
    # evaluation describes the reference settings, not this changed run.
    relevant = {"--" + name.replace("_", "-") for name in defaults} | {
        "--duration-hours", "--network-file", "--transit-data", "--route-id",
        "--mean-daily-requests", "--daily-demand-cv", "--demand-multiplier",
        "--service-strategy", "--feeder-fleet-policy", "--feeder-reuse-radius-miles",
        "--detour-ratio", "--transfer-buffer-seconds", "--max-bus-wait-seconds",
        "--connection-selection", "--reservation-lookahead-seconds",
    }
    profile["overrides"] = sorted(relevant & set(explicit))
    return args
