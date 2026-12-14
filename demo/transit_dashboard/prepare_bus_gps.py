"""Build the portable observed bus-service bundle from raw MAX GPS records."""
from __future__ import annotations

import argparse
import csv
import gzip
import json
from pathlib import Path
from demo import HPC_ROOT
import zipfile

from demo.transit_dashboard.bus_gps import Settings, reconstruct, source_record

HERE = Path(__file__).resolve().parent
DEFAULT_SOURCE = Path(r"D:\OneDrive\OneDrive - purdue.edu\1_Project\Co-E3T\Transit_data")
DEFAULT_NETWORK = HPC_ROOT / "data/Birmingham/facility/road/birmingham_transit_connected.net.xml"
DEFAULT_OUTPUT = HERE / "baseline_data/bus_gps"


def prepare(source=DEFAULT_SOURCE, network=DEFAULT_NETWORK, output=DEFAULT_OUTPUT, settings=Settings()):
    from demo.transit_dashboard.baseline import _projector, _RoadSnapper, _main_component
    from demo.transit_dashboard.helpers.transit import load_network
    source, network, output = Path(source), Path(network), Path(output)
    print("Loading the connected native road map...", flush=True)
    roads = {road["id"]: road for road in load_network(network)}
    projector = _projector(network)
    snapper = _RoadSnapper(_main_component(roads), settings.max_stop_snap_m)
    def progress(stage, values):
        if stage == "cleaned" or stage == "vehicle" and int(values["runs_retained"]) % 100 < 30:
            print(json.dumps({"stage": stage, **values}), flush=True)
    bundle = reconstruct(source / "BJCTA_max_real_time_locations_one_week.csv",
        source / "Data/Data/GTFS data/Birmingham Max GTFS", projector.transform, snapper.snap,
        settings=settings, progress=progress)
    bundle["sources"].append(source_record(network))
    bundle["analysis_code"] = [source_record(HERE / "bus_gps.py"), source_record(Path(__file__))]
    bundle["network"] = source_record(network)
    output.mkdir(parents=True, exist_ok=True)
    gtfs_archive = output / "gtfs_2025.zip"
    with zipfile.ZipFile(gtfs_archive, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
        for path in sorted((source / "Data/Data/GTFS data/Birmingham Max GTFS").glob("*.txt")):
            entry = zipfile.ZipInfo(path.name, date_time=(1980, 1, 1, 0, 0, 0))
            entry.compress_type = zipfile.ZIP_DEFLATED
            content = path.read_bytes()
            if path.name == "shapes.txt" and content.startswith(b")shape_id,"):
                content = content[1:]
            archive.writestr(entry, content)
    bundle["gtfs_file"] = gtfs_archive.name
    bundle["gtfs_archive"] = source_record(gtfs_archive)
    payload = json.dumps(bundle, separators=(",", ":"), allow_nan=False).encode()
    # mtime=0 makes the portable payload byte reproducible for equal inputs.
    target = output / "observed_service.json.gz"
    target.write_bytes(gzip.compress(payload, compresslevel=9, mtime=0))
    summary = {key: value for key, value in bundle.items() if key not in {"runs", "patterns", "stops", "gtfs_trip_membership"}}
    summary["bundle"] = source_record(target)
    (output / "summary.json").write_text(json.dumps(summary, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    daily = bundle["summary"]["daily"]
    fields = [key for key in daily[0] if not isinstance(daily[0][key], list)]
    with (output / "daily_activity.csv").open("w", newline="", encoding="utf-8") as stream:
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        writer.writerows({key: day[key] for key in fields} for day in daily)
    bins = bundle["summary"]["activity_bins"]
    fields = [key for key in bins[0] if not isinstance(bins[0][key], list)]
    with (output / "observed_fleet_30min.csv").open("w", newline="", encoding="utf-8") as stream:
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        writer.writerows({key: row[key] for key in fields} for row in bins)
    print(json.dumps({"bundle": str(target), "compressed_bytes": target.stat().st_size,
        **{key: value for key, value in bundle["summary"].items() if key not in {"daily", "quality", "observed_vehicle_ids", "activity_bins"}}}, indent=2))
    return bundle


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--transit-data", type=Path, default=DEFAULT_SOURCE)
    parser.add_argument("--network-file", type=Path, default=DEFAULT_NETWORK)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--max-gap-seconds", type=float, default=90)
    parser.add_argument("--max-staleness-seconds", type=float, default=120)
    args = parser.parse_args()
    prepare(args.transit_data, args.network_file, args.output,
        Settings(max_interpolation_gap_seconds=args.max_gap_seconds, max_staleness_seconds=args.max_staleness_seconds))


if __name__ == "__main__":
    main()
