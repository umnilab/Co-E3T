"""Publish passenger-weighted pickup/dropoff percentage grids without points.

Run from the repository root. The observed mode uses the exact mapped,
six-seat, Monday-Friday all-attempt cohort from weekday_calibration_data.
An optional experiment export can be mapped using its requested zone centers.
"""
from __future__ import annotations

import argparse
from collections import Counter
import csv
import hashlib
import json
import math
from pathlib import Path
import shutil

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.patches import Rectangle, Patch
from pyproj import Transformer

from .prepare_calibration_targets import network_mapper, DEFAULT_NETWORK

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
DEFAULT_OUTPUT = ROOT / "output/transit_weekday_calibration_20261206/maps"
DEFAULT_MODEL = ROOT / "output/transit_weekday_calibration_20261206/data_audit.demand_model.json"
DEFAULT_REFERENCE = ROOT / "output/transit_slides_20261206/maps/map_data.json"
BREAKS = [0, 0.1, 0.5, 1, 2, 5, 10, 20, 100]
COLORS = ["#E0F1EA", "#C4E4D8", "#9ED3C3", "#70BBAA", "#42A18F", "#18816F", "#075B50", "#003A34"]


def checksum(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def observed_points(model_path, network):
    model = json.loads(Path(model_path).read_text(encoding="utf-8"))
    mapper = network_mapper(network)
    transformer = Transformer.from_crs("EPSG:4326", "EPSG:32616", always_xy=True)
    points, snapped = [], []
    for lon, lat in model["locations"]:
        points.append(transformer.transform(lon, lat))
        try:
            snapped.append(mapper(lon, lat))
        except (ValueError, TypeError, OverflowError):
            snapped.append(None)
    origins, destinations = Counter(), Counter()
    requests = passengers = 0
    for origin, destination, _, party, count in model["atoms"]:
        if party > 6 or snapped[origin] is None or snapped[destination] is None:
            continue
        keys = [(p["road_id"], round(p["x"] / 20), round(p["y"] / 20)) for p in (snapped[origin], snapped[destination])]
        if keys[0] == keys[1]:
            continue
        requests += count
        passengers += party * count
        origins[points[origin]] += party * count
        destinations[points[destination]] += party * count
    return origins, destinations, {
        "kind": "observed_weekday_all_attempts",
        "source_file": str(model_path), "source_sha256": checksum(model_path),
        "source_period": "2022-07-01 to 2023-06-30; Monday-Friday only",
        "requests": requests, "passengers": passengers,
        "coordinate_basis": "Recorded requested OD coordinates, rounded to five decimals and transformed to EPSG:32616. Network snapping defines cohort eligibility but does not replace the requested coordinate for grid aggregation.",
        "cohort": "Completed, canceled and no-show original request attempts with both endpoints mapped within 500 m to the main network, distinct model zones, and party size 1-6.",
        "interpretation": "Percent of recorded passenger attempts, not percent of completed rides or observed physical pickups. Corrections/rebookings may represent repeated attempts for one real journey.",
    }


def experiment_points(path):
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    state = data["state"]
    stops = {row["id"]: row for row in state["stops"]}
    events = state["demand"]["events"]
    origins, destinations = Counter(), Counter()
    for event in events:
        for name, counter in (("origin", origins), ("destination", destinations)):
            stop = stops[event[name]]
            counter[(stop["x"], stop["y"])] += event["passengers"]
    return origins, destinations, {
        "kind": "simulated_requested_locations", "source_file": str(path), "source_sha256": checksum(path),
        "requests": len(events), "passengers": sum(event["passengers"] for event in events),
        "coordinate_basis": "Exported requested demand-zone centers in EPSG:32616, not actual lane pickup/dropoff locations.",
        "cohort": "All generated original passenger requests in this experiment, regardless of outcome.",
        "interpretation": "Percent of generated passenger demand; not percent of served rides.",
    }


def aggregate_grid(points, extent, width, height, cell_m, total):
    xmin, ymin, xmax, ymax = extent
    cells = Counter()
    for (x, y), count in points.items():
        cells[(math.floor((x - xmin) / cell_m), math.floor((y - ymin) / cell_m))] += count
    result = []
    for (column, row), count in sorted(cells.items(), key=lambda item: (-item[1], item[0])):
        x0, y0 = xmin + column * cell_m, ymin + row * cell_m
        x1, y1 = x0 + cell_m, y0 + cell_m
        pct = 100 * count / total
        level = min(next((i for i, bound in enumerate(BREAKS[1:]) if pct <= bound), len(COLORS) - 1), len(COLORS) - 1)
        label = f"{pct:.1f}%" if pct >= 1 else f"{pct:.2f}%" if pct >= .01 else "<0.01%"
        pixel_x, pixel_y = (x0 - xmin) / (xmax - xmin) * width, (ymax - y1) / (ymax - ymin) * height
        pixel_w, pixel_h = cell_m / (xmax - xmin) * width, cell_m / (ymax - ymin) * height
        result.append({"column": column, "row": row, "passengers": count, "percentage": pct,
            "label": label, "bounds_epsg32616": [x0, y0, x1, y1],
            "pixel_rect": {"x": pixel_x, "y": pixel_y, "width": pixel_w, "height": pixel_h},
            "label_pixel": [pixel_x + pixel_w / 2, pixel_y + pixel_h / 2],
            "in_display_extent": x0 >= xmin and x1 <= xmax and y0 >= ymin and y1 <= ymax,
            "fill_hex": COLORS[level], "fill_opacity": .83,
            "stroke_hex": "#FFFFFF", "stroke_opacity": .9,
            "text_hex": "#FFFFFF" if level >= 5 else "#103F38"})
    assert sum(cell["passengers"] for cell in result) == total
    return result


def draw_map(ax, cells, extent, basemap, labels=True):
    xmin, ymin, xmax, ymax = extent
    if basemap is not None:
        ax.imshow(basemap, extent=(xmin, xmax, ymin, ymax), zorder=0)
    for cell in cells:
        if not cell["in_display_extent"]:
            continue
        x0, y0, x1, y1 = cell["bounds_epsg32616"]
        ax.add_patch(Rectangle((x0, y0), x1 - x0, y1 - y0,
                              facecolor=cell["fill_hex"], edgecolor="white", alpha=.83, linewidth=.55))
        if labels:
            ax.text((x0 + x1) / 2, (y0 + y1) / 2, cell["label"], ha="center", va="center",
                    color=cell["text_hex"], fontsize=8.5, fontweight="semibold", fontname="Arial")
    ax.set_xlim(xmin, xmax)
    ax.set_ylim(ymin, ymax)
    ax.set_aspect("equal")
    ax.axis("off")


def render(output, prefix, data, basemap_path):
    image = plt.imread(basemap_path)
    extent = data["coordinates"]["extent"]
    for key, title in (("pickup", "Requested pickup demand"), ("dropoff", "Requested drop-off demand")):
        cells = data[key]["cells"]
        for suffix, background in (("map", image), ("overlay", None)):
            fig = plt.figure(figsize=(8, 8), dpi=200)
            ax = fig.add_axes([0, 0, 1, 1])
            draw_map(ax, cells, extent, background)
            fig.savefig(output / f"{prefix}_{key}_{suffix}.png", dpi=200, transparent=background is None)
            plt.close(fig)
        fig = plt.figure(figsize=(10, 12.2), dpi=180, facecolor="#FAFCFA")
        ax = fig.add_axes([.035, .14, .93, .76])
        draw_map(ax, cells, extent, image)
        fig.text(.04, .975, title, fontsize=22, fontname="Arial", fontweight="bold", color="#143F39", va="top")
        scope = "Monday-Friday historical passenger attempts" if prefix == "observed" else "Generated passenger demand in the simulation"
        fig.text(.04, .935, f"{scope}  |  n = {data['provenance']['passengers']:,}",
                 fontsize=11, fontname="Arial", color="#47665D")
        legend = [Patch(facecolor=color, label=f"{BREAKS[i]:g}-{BREAKS[i + 1]:g}%") for i, color in enumerate(COLORS)]
        fig.legend(handles=legend, loc="lower center", bbox_to_anchor=(.5, .072), ncol=8,
                   frameon=False, fontsize=9, handlelength=1.1, columnspacing=1.1)
        fig.text(.04, .055, f"Each {data['grid']['cell_size_m']/1000:g} km cell = share of all passenger attempts; common scale in both maps.",
                 fontsize=10, fontname="Arial", color="#38574F")
        footnote = ("Completed + canceled + no-show records. Requested locations, not actual pickups. July 2022-June 2023."
                    if prefix == "observed" else "All original generated demand, including unserved requests. Requested zone centers, not actual pickups.")
        fig.text(.04, .032, footnote,
                 fontsize=9, fontname="Arial", color="#526A63")
        fig.savefig(output / f"{prefix}_{key}_preview.png", facecolor=fig.get_facecolor())
        plt.close(fig)


def prepare(model=DEFAULT_MODEL, network=DEFAULT_NETWORK, reference=DEFAULT_REFERENCE,
            output=DEFAULT_OUTPUT, cell_m=2750, experiment=None):
    output, reference = Path(output), Path(reference)
    previous = json.loads(reference.read_text(encoding="utf-8"))
    coordinates = previous["coordinates"]
    extent = coordinates["extent"]
    if cell_m <= 0 or any(abs(span / cell_m - round(span / cell_m)) > 1e-8
                          for span in (extent[2] - extent[0], extent[3] - extent[1])):
        raise ValueError("Cell width must divide the fixed reference extent exactly")
    print("Aggregating requested passenger locations into geographic cells", flush=True)
    origin, destination, provenance = experiment_points(experiment) if experiment else observed_points(model, network)
    prefix = "simulated" if experiment else "observed"
    output.mkdir(parents=True, exist_ok=True)
    basemap_path = reference.parent / "basemap_roads.png"
    shutil.copyfile(basemap_path, output / "basemap_roads.png")
    data = {"schema_version": 1, "provenance": provenance,
            "coordinates": coordinates,
            "basemap": {"source": str(basemap_path), "sha256": checksum(basemap_path),
                        "reference_map_data": str(reference), "network_sha256": checksum(network)},
            "grid": {"shape": "rectangular", "cell_size_m": cell_m,
                     "anchoring": "Southwest corner of the fixed reference extent; half-open cells",
                     "percentage_denominator": provenance["passengers"],
                     "percentage_weight": "Recorded party size; every passenger attempt contributes once per map",
                     "color_breaks_percent": BREAKS, "color_hex": COLORS,
                     "privacy": "Only aggregated cells exported; no individual points, addresses, or original IDs"},
            "editable_overlay_guidance": "Use basemap_roads.png at the stated extent. Each visible cell supplies pixel_rect, fill/stroke/text colors, opacity, label and label_pixel. Scale all pixel coordinates to the placed map image dimensions; create native PPTX rectangles and text boxes above the image."}
    for key, points in (("pickup", origin), ("dropoff", destination)):
        cells = aggregate_grid(points, extent, coordinates["pixel_width"], coordinates["pixel_height"], cell_m, provenance["passengers"])
        visible = [cell for cell in cells if cell["in_display_extent"]]
        data[key] = {"cells": cells, "occupied_cells": len(cells), "visible_cells": len(visible),
                     "visible_passengers": sum(cell["passengers"] for cell in visible),
                     "outside_display_passengers": sum(cell["passengers"] for cell in cells if not cell["in_display_extent"]),
                     "percentage_sum": sum(cell["percentage"] for cell in cells)}
        with (output / f"{prefix}_{key}_cells.csv").open("w", newline="", encoding="utf-8") as stream:
            writer = csv.DictWriter(stream, fieldnames=["column", "row", "passengers", "percentage", "label", "in_display_extent", "xmin", "ymin", "xmax", "ymax"])
            writer.writeheader()
            for cell in cells:
                writer.writerow({**{field: cell[field] for field in writer.fieldnames[:6]},
                                 **dict(zip(writer.fieldnames[6:], cell["bounds_epsg32616"]))})
    path = output / f"{prefix}_grid_data.json"
    path.write_text(json.dumps(data, indent=2), encoding="utf-8")
    render(output, prefix, data, basemap_path)
    print(json.dumps({"data": str(path), "provenance": provenance,
                      "coverage": {key: {k: v for k, v in data[key].items() if k != "cells"} for key in ("pickup", "dropoff")}}, indent=2))
    return data


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", type=Path, default=DEFAULT_MODEL)
    parser.add_argument("--network", type=Path, default=DEFAULT_NETWORK)
    parser.add_argument("--reference", type=Path, default=DEFAULT_REFERENCE)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--cell-m", type=float, default=2750)
    parser.add_argument("--experiment", type=Path)
    args = parser.parse_args(argv)
    prepare(args.model, args.network, args.reference, args.output, args.cell_m, args.experiment)


if __name__ == "__main__":
    main()
