from datetime import date, time
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from demo.transit_dashboard.prepare_calibration_targets import (
    SOURCE_FIELDS, aggregate_calibration_rows, calibration_status, prepare,
)


class CalibrationTargetPreparationTests(unittest.TestCase):
    def row(self, identifier="a", **changes):
        row = {"Trip ID": identifier, "Trip Date": date(2023, 6, 5), "Trip Status": "comp",
               "Cancel Type": None, "Total Passengers": 1,
               "Requested Pick-up Time": time(8), "Earliest Pick-up": time(8, 15),
               "Reported Pick-up Arrival Time": time(8, 1),
               "Pick-up Longitude": -86.8, "Pick-up Latitude": 33.5,
               "Drop-off Longitude": -86.7, "Drop-off Latitude": 33.6,
               "Customer Number": "private-customer", "Run ID": "private-run",
               "Pick-up Street": "private-street"}
        row.update(changes)
        return row

    def mapper(self, lon, lat):
        if lon < -87:
            raise ValueError("Outside map")
        return {"road_id": str(lon), "x": (lon + 87) * 10000, "y": lat * 10000,
                "snap_distance_m": 1}

    def test_explicit_denial_proxy_excludes_other_cancellations_and_no_shows(self):
        rows = [self.row("a"), self.row("b", **{"Trip Status": "cancel", "Cancel Type": "Denial"}),
                self.row("c", **{"Trip Status": "cancel", "Cancel Type": "External Reject"}),
                self.row("d", **{"Trip Status": "noshow"}),
                self.row("e", **{"Trip Status": "cancel", "Cancel Type": "Modified"})]
        model, target = aggregate_calibration_rows(rows, self.mapper)
        self.assertEqual(model["counts"]["valid_requests"], 2)
        self.assertEqual(model["source_status_counts"], {"completed": 1, "supply_issue": 1, "cancel": 2, "no_show": 1})
        self.assertEqual(target["service_reference"]["rate"], .5)
        self.assertEqual(target["waiting_reference"]["sample_count"], 1)
        self.assertEqual(model["source_audit"]["original_status_counts"], {"comp": 1, "cancel": 3, "noshow": 1})
        self.assertNotIn("private", json.dumps([model, target]))

    def test_negative_lateness_is_explicitly_clipped_and_signed_counts_preserved(self):
        rows = [self.row("a", **{"Reported Pick-up Arrival Time": time(7, 58)}),
                self.row("b", **{"Reported Pick-up Arrival Time": time(8, 2), "Total Passengers": 3})]
        _, target = aggregate_calibration_rows(rows, self.mapper)
        waiting = target["waiting_reference"]
        self.assertEqual(waiting["values_seconds"], [0, 120])
        self.assertEqual(waiting["counts"], [1, 1])
        self.assertEqual(waiting["mean_seconds"], 60)
        self.assertEqual(waiting["early_pickup_count"], 1)
        self.assertEqual(waiting["signed_reference"]["values_seconds"], [-120, 120])
        self.assertEqual(waiting["passenger_weighted_reference"]["counts"], [1, 3])
        self.assertEqual(waiting["passenger_weighted_reference"]["mean_seconds"], 90)
        self.assertEqual(target["recommended_tolerances"]["waiting_wasserstein_seconds"], 180)
        self.assertNotIn("cdf_max_gap", target["recommended_tolerances"])

    def test_mapping_and_party_filters_apply_to_both_rate_and_lateness_cohort(self):
        rows = [self.row("a"),
                self.row("b", **{"Trip Status": "cancel", "Cancel Type": "Denial"}),
                self.row("c", **{"Total Passengers": 7}),
                self.row("d", **{"Trip Status": "cancel", "Cancel Type": "Denial", "Pick-up Longitude": -88}),
                self.row("e", **{"Drop-off Longitude": -86.8, "Drop-off Latitude": 33.5}),
                self.row("f", **{"Trip Status": "cancel", "Cancel Type": "Denial", "Total Passengers": None})]
        model, target = aggregate_calibration_rows(rows, self.mapper)
        self.assertEqual(model["counts"]["excluded_invalid_passengers"], 1)
        self.assertEqual(target["cohort"]["retained_requests"], 2)
        self.assertEqual(target["cohort"]["filters"], {
            "excluded_party_over_capacity": 1, "excluded_unmapped_or_invalid_od": 1, "excluded_same_zone": 1})
        self.assertEqual(target["service_reference"]["rate"], .5)
        self.assertEqual(target["waiting_reference"]["sample_count"], 1)

    def test_deduplicate_original_ids_without_merging_distinct_rebooked_attempts(self):
        rows = [self.row("a", **{"Trip Date": None}), self.row("a"), self.row("a"),
                self.row("b", **{"Trip Status": "cancel", "Cancel Type": "Denial"})]
        model, target = aggregate_calibration_rows(rows, self.mapper)
        self.assertEqual(model["counts"]["excluded_invalid_date"], 1)
        self.assertEqual(model["counts"]["excluded_duplicate_trip_id"], 1)
        self.assertEqual(target["cohort"]["retained_requests"], 2)
        self.assertEqual(target["cohort"]["retained_explicit_denials"], 1)

    def test_zero_and_missing_lateness_are_not_confused(self):
        rows = [self.row("a", **{"Reported Pick-up Arrival Time": time(8)}),
                self.row("b", **{"Reported Pick-up Arrival Time": None})]
        _, target = aggregate_calibration_rows(rows, self.mapper)
        self.assertEqual(target["waiting_reference"]["counts"], [1])
        self.assertEqual(target["waiting_reference"]["missing_completed_lateness"], 1)
        self.assertEqual(target["service_reference"]["completed"], 2)

    def test_preparation_hashes_sources_and_reconciles_with_actual_runtime_loader(self):
        fields = [*SOURCE_FIELDS, "Cancel Type"]
        source_rows = [self.row("a"), self.row("b", **{"Trip Status": "cancel", "Cancel Type": "Denial"})]
        sheet = SimpleNamespace(iter_rows=lambda values_only: iter(
            [tuple(fields)] + [tuple(row.get(field) for field in fields) for row in source_rows]))
        class Book:
            def __getitem__(self, key):
                return sheet
            def close(self):
                pass
        reader = SimpleNamespace(load_workbook=lambda *args, **kwargs: Book())
        with tempfile.TemporaryDirectory() as folder, patch.dict("sys.modules", {"openpyxl": reader}), \
                patch("demo.transit_dashboard.prepare_calibration_targets.network_mapper", return_value=self.mapper):
            folder = Path(folder)
            source, network = folder / "source.xlsx", folder / "network.xml"
            source.write_bytes(b"original workbook")
            network.write_bytes(b"original network")
            target_path, model_path = folder / "targets.json", folder / "calibration_model.json"
            target = prepare(source, network, target_path, model_path)
            self.assertEqual(target["cohort"]["retained_requests"], 2)
            self.assertEqual(target["cohort"]["mean_requests_per_day"], 2)
            self.assertEqual(json.loads(target_path.read_text()), target)
            self.assertEqual(source.read_bytes(), b"original workbook")
            self.assertEqual(len(target["source"]["sha256"]), 64)
            self.assertEqual(len(target["demand_model"]["sha256"]), 64)
            self.assertEqual(len(target["network"]["sha256"]), 64)
            self.assertFalse(target_path.with_suffix(".json.preparing").exists())


if __name__ == "__main__":
    unittest.main()
