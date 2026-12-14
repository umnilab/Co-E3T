"""Portable aggregate observations; no workbook access at dashboard runtime."""
import json
from pathlib import Path

DATA = Path(__file__).parent / "baseline_data" / "observations"
NOTEBOOK = Path(__file__).parent / "notebooks" / "reneging_calibration.ipynb"


def load_observations(directory=DATA):
    directory = Path(directory)
    summary_path = directory / "summary.json"
    if not summary_path.is_file():
        return {"status": "unavailable", "message": "Annual observation aggregates have not been prepared."}
    summary = json.loads(summary_path.read_text(encoding="utf-8"))
    if summary.get("schema_version") != 1:
        raise ValueError("Unsupported observation summary schema")
    fit_path = directory / "reneging_fit.json"
    if fit_path.is_file():
        fit = json.loads(fit_path.read_text(encoding="utf-8"))
        if fit.get("source_sha256") != summary["source"]["sha256"]:
            raise ValueError("Reneging fit does not match the observation source")
        summary["reneging"] = fit
    return summary
