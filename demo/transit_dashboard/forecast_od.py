"""Validate forecast O/D marginals using only earlier weekday trip shares.

Daily request forecasts are allocated over historical joint O/D atoms. This is
a conditional spatial allocation, not an independently fitted destination model.
Only aggregate 2.75 km cells are published, using the calibration map extent.
"""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from datetime import date
import hashlib
import json
import math
from pathlib import Path

HERE = Path(__file__).resolve().parent
DEFAULT_EXTENT = [494000.0, 3684300.0, 538000.0, 3728300.0]
BREAKS = [0, .1, .5, 1, 2, 5, 10, 20, 100]
COLORS = ["#E0F1EA", "#C4E4D8", "#9ED3C3", "#70BBAA", "#42A18F", "#18816F", "#075B50", "#003A34"]


def build_spatial_report(source, mapper, forecast, *, project=None, extent=None, cell_m=2750):
    """Return training-only spatial predictions and later observed cell counts."""
    validation = forecast["validation"]
    if validation["status"] != "ready":
        raise ValueError("An observed chronological holdout is required for O/D validation")
    extent = list(DEFAULT_EXTENT if extent is None else extent)
    if not math.isfinite(cell_m) or cell_m <= 0 or len(extent) != 4 or not all(math.isfinite(v) for v in extent) or extent[0] >= extent[2] or extent[1] >= extent[3]:
        raise ValueError("Use a positive cell size and increasing map extent")
    first, cutoff = validation["training"]["window_start"], validation["start_date"]
    predictions = {row["date"]: row for row in validation["predictions"]}
    points, snapped = [], []
    for lon, lat in source["locations"]:
        points.append(project(lon, lat) if project else (lon, lat))
        try:
            snapped.append(mapper(lon, lat))
        except (ValueError, TypeError, OverflowError):
            snapped.append(None)
    atoms = {}
    for index, (origin, destination, _, party, _) in enumerate(source["atoms"]):
        a, b = snapped[origin], snapped[destination]
        if not 1 <= party <= 6 or a is None or b is None:
            continue
        key = lambda p: (p["road_id"], round(p["x"] / 20), round(p["y"] / 20))
        if key(a) == key(b):
            continue
        cells = tuple((math.floor((points[i][0] - extent[0]) / cell_m),
                       math.floor((points[i][1] - extent[1]) / cell_m)) for i in (origin, destination))
        atoms[index] = cells
    training = defaultdict(Counter)
    actual = Counter()
    active = set(forecast["active_weekdays"])
    training_dates = []
    actual_by_date = {}
    for day_index in source["training_day_indices"]:
        day = source["days"][day_index]["date"]
        weekday = date.fromisoformat(day).weekday()
        if weekday not in active:
            continue
        retained = Counter()
        for atom_index, count in source["day_atoms"][day_index]:
            if atom_index in atoms:
                retained[atoms[atom_index]] += count
        if first <= day < cutoff:
            training[weekday].update(retained)
            training_dates.append(day)
        elif day in predictions:
            actual.update(retained)
            actual_by_date[day] = sum(retained.values())
    coverage = validation["training"]
    if len(set(training_dates)) != len(training_dates):
        raise ValueError("Training O/D dates must be unique")
    for key, actual_value in (("observed_days", len(training_dates)),
                              ("first_observed_date", min(training_dates) if training_dates else None),
                              ("last_observed_date", max(training_dates) if training_dates else None)):
        if key in coverage and coverage[key] != actual_value:
            raise ValueError(f"Mapped O/D training coverage does not match forecast {key}")
    for day, row in predictions.items():
        if actual_by_date.get(day) != row["actual_requests"]:
            raise ValueError(f"Mapped O/D cohort does not match forecast observations on {day}")
    expected = Counter()
    pooled = sum(training.values(), Counter())
    warnings = []
    for day, row in predictions.items():
        weights = training[date.fromisoformat(day).weekday()]
        if not weights:
            weights = pooled
            warnings.append(f"{day}: no earlier weekday O/D requests; pooled training shares used")
        total = sum(weights.values())
        if not total and row["predicted_requests"]:
            raise ValueError("No earlier mapped O/D requests support the forecast")
        if total:
            for pair, count in weights.items():
                expected[pair] += row["predicted_requests"] * count / total

    def marginal(pairs, endpoint):
        counts = Counter()
        for pair, count in pairs.items():
            counts[pair[endpoint]] += count
        return counts

    def cells(counts):
        total = sum(counts.values())
        result = []
        for (column, row), count in sorted(counts.items()):
            x, y = extent[0] + column * cell_m, extent[1] + row * cell_m
            percentage = 100 * count / total if total else 0
            level = next((i for i, bound in enumerate(BREAKS[1:]) if percentage <= bound), len(COLORS) - 1)
            result.append({"column": column, "row": row, "requests": count, "percentage": percentage,
                           "bounds_epsg32616": [x, y, x + cell_m, y + cell_m],
                           "in_display_extent": x >= extent[0] and y >= extent[1] and x + cell_m <= extent[2] and y + cell_m <= extent[3],
                           "fill_hex": COLORS[level], "label": f"{percentage:.1f}%" if percentage >= 1 else "",
                           "text_hex": "white" if level >= 5 else "#103F38"})
        return {"total_requests": total, "cells": result,
                "outside_display_requests": sum(row["requests"] for row in result if not row["in_display_extent"])}

    result = {"schema_version": 1, "kind": "forecast_od_holdout", "training_start": first,
              "training_end": validation["training"]["last_observed_date"], "training_observed_days": len(training_dates),
              "holdout_start": cutoff, "holdout_end": validation["end_date"], "holdout_observed_days": len(predictions),
              "coordinates": {"crs": "EPSG:32616", "extent": extent, "north": "Up", "pixel_width": 1600, "pixel_height": 1600},
              "grid": {"cell_size_m": cell_m, "weight": "recorded requests, all trip statuses", "color_breaks_percent": BREAKS, "color_hex": COLORS},
              "method": "Earlier joint O/D shares by weekday multiplied by each held-out daily forecast. Holdout requests are used for evaluation only.",
              "source_workbook_sha256": source.get("source", {}).get("sha256"),
              "warnings": warnings, "panels": {}, "spatial_metrics": {}}
    for endpoint, name in enumerate(("origin", "destination")):
        observed, predicted = marginal(actual, endpoint), marginal(expected, endpoint)
        result["panels"][f"observed_{name}"] = cells(observed)
        result["panels"][f"predicted_{name}"] = cells(predicted)
        union = observed.keys() | predicted.keys()
        denominator_o, denominator_p = sum(observed.values()), sum(predicted.values())
        result["spatial_metrics"][name] = {
            "occupied_cells_union": len(union),
            "mae_requests_per_cell": sum(abs(predicted[c] - observed[c]) for c in union) / len(union) if union else 0,
            "total_variation_pct": 50 * sum(abs(observed[c] / denominator_o - predicted[c] / denominator_p) for c in union) if denominator_o and denominator_p else None,
        }
    return result


def render_maps(report, network, output):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.collections import LineCollection
    from matplotlib.patches import Rectangle, Patch
    from demo.transit_dashboard.helpers.transit import load_network
    roads = load_network(network)
    extent = report["coordinates"]["extent"]
    def background(ax):
        ax.set_facecolor("#F5F8F8")
        ax.add_collection(LineCollection([r["shape"] for r in roads], colors="#BCC9CD", linewidths=.25, zorder=0))
        ax.set(xlim=(extent[0], extent[2]), ylim=(extent[1], extent[3]), aspect="equal")
        ax.axis("off")
    fig, ax = plt.subplots(figsize=(8, 8), dpi=200)
    fig.subplots_adjust(0, 0, 1, 1)
    background(ax)
    fig.savefig(output / "basemap_roads.png", dpi=200)
    plt.close(fig)
    fig, axes = plt.subplots(2, 2, figsize=(12, 12), dpi=150)
    order = ["observed_origin", "predicted_origin", "observed_destination", "predicted_destination"]
    for ax, name in zip(axes.flat, order):
        background(ax)
        panel = report["panels"][name]
        for cell in panel["cells"]:
            if not cell["in_display_extent"]:
                continue
            x, y, x1, y1 = cell["bounds_epsg32616"]
            ax.add_patch(Rectangle((x, y), x1-x, y1-y, facecolor=cell["fill_hex"], edgecolor="white", linewidth=.35, alpha=.84))
            if cell["label"]:
                ax.text((x+x1)/2, (y+y1)/2, cell["label"], ha="center", va="center", fontsize=7, color=cell["text_hex"], fontname="Arial")
        title = name.replace("_", " ").title()
        ax.set_title(f"{title} • {panel['total_requests']:,.0f} requests", fontsize=15, fontname="Arial", color="#102A43")
        ax.plot([extent[0]+1500, extent[0]+6500], [extent[1]+1500]*2, color="#102A43", lw=2)
        ax.text(extent[0]+4000, extent[1]+2200, "5 km", ha="center", fontsize=8, color="#102A43")
    fig.subplots_adjust(left=.025, right=.975, top=.94, bottom=.085, wspace=.07, hspace=.12)
    fig.suptitle(f"O/D demand • {report['holdout_start']} to {report['holdout_end']}", fontsize=19, fontname="Arial", color="#102A43")
    handles = [Patch(facecolor=c, label=f"{BREAKS[i]:g}–{BREAKS[i+1]:g}%") for i,c in enumerate(COLORS)]
    fig.legend(handles=handles, loc="lower center", ncol=8, frameon=False, fontsize=9, bbox_to_anchor=(.5,.035))
    fig.text(.5,.017,"Share of recorded requests per 2.75 km cell • north up • common scale", ha="center", fontsize=10)
    fig.savefig(output / "od_comparison.png", facecolor="white")
    plt.close(fig)


def main(argv=None):
    from .prepare_calibration_targets import network_mapper, DEFAULT_NETWORK
    from pyproj import Transformer
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=HERE / "baseline_data/weekday/all_attempts.json")
    parser.add_argument("--forecast", type=Path, default=HERE / "baseline_data/weekday/demand_forecast.json")
    parser.add_argument("--network", type=Path, default=DEFAULT_NETWORK)
    parser.add_argument("--output", type=Path, default=HERE / "baseline_data/weekday/forecast_od")
    args = parser.parse_args(argv)
    source = json.loads(args.source.read_text(encoding="utf-8"))
    forecast = json.loads(args.forecast.read_text(encoding="utf-8"))
    project = Transformer.from_crs("EPSG:4326", "EPSG:32616", always_xy=True).transform
    report = build_spatial_report(source, network_mapper(args.network), forecast, project=project)
    report["provenance"] = {key: {"file": path.name, "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}
                            for key, path in (("source", args.source), ("forecast", args.forecast), ("network", args.network))}
    args.output.mkdir(parents=True, exist_ok=True)
    (args.output / "od_report.json").write_text(json.dumps(report, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    render_maps(report, args.network, args.output)
    print(json.dumps({"output": str(args.output), "spatial_metrics": report["spatial_metrics"]}))
    return report


if __name__ == "__main__":
    main()
