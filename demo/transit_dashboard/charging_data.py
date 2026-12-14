"""Materialize the supplied modeled charging scenario in the simulator mount.

The source assigns charging ports to bus-stop locations. It is a reusable
simulation assumption, not an observed Birmingham charging inventory.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from demo import HPC_ROOT
import tempfile

HERE = Path(__file__).resolve().parent
DEFAULT_CHARGING_PATH = HPC_ROOT / "data/Birmingham/facility/charging_station/birmingham_transit_baseline_cs"
MANIFEST_PATH = HERE / "baseline_data/charging_stations/manifest.json"
_REQUIRED = {".shp", ".dbf", ".shx", ".prj", ".csv"}
_ALLOWED = _REQUIRED | {".cpg"}


def _matches(path, record):
    return (path.is_file() and path.stat().st_size == record["bytes"] and
            hashlib.sha256(path.read_bytes()).hexdigest() == record["sha256"])


def prepare_bundled_charging(charging_station_file):
    """Verify/copy the managed default's sidecars; leave custom prefixes alone.

    All replacement files are checked before replacing any destination. Copies
    live under ``data`` for the existing Docker input mount, and source files
    remain unchanged. A valid materialized bundle is reused without rewriting it.
    """
    target = Path(charging_station_file).resolve()
    if target != DEFAULT_CHARGING_PATH.resolve():
        return target
    manifest = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
    records = manifest["files"]
    if not _REQUIRED.issubset(records) or set(records) - _ALLOWED:
        raise ValueError("Bundled charging manifest must list the required shapefile and CSV sidecars")
    pending = []
    for extension, record in records.items():
        filename = record["file"]
        if Path(filename).name != filename or Path(filename).suffix != extension:
            raise ValueError("Bundled charging sidecar must be a matching filename")
        destination = target.with_suffix(extension)
        if not _matches(destination, record):
            pending.append((destination, MANIFEST_PATH.parent / filename, record))
    if not pending:
        return target
    target.parent.mkdir(parents=True, exist_ok=True)
    staged = []
    try:
        for destination, source, record in pending:
            if not _matches(source, record):
                raise ValueError(f"Bundled charging sidecar failed its checksum: {source.name}; restore the bundled scenario")
            with tempfile.NamedTemporaryFile(dir=target.parent, prefix="transit-chargers-", suffix=".tmp", delete=False) as output:
                temporary = Path(output.name)
                staged.append((temporary, destination))
                output.write(source.read_bytes())
            if not _matches(temporary, record):
                raise ValueError(f"Materialized charging sidecar failed its checksum: {destination.name}")
        for temporary, destination in staged:
            temporary.replace(destination)
    finally:
        for temporary, _ in staged:
            if temporary.exists():
                temporary.unlink()
    return target
