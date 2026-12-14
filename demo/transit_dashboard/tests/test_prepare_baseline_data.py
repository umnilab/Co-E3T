from datetime import date, datetime, time
import csv
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from demo.transit_dashboard.prepare_baseline_data import (
    SOURCE_FIELDS, aggregate_annual_rows, normalize_request, prepare, prepare_annual, status_group,
)


class PrepareDemandTests(unittest.TestCase):
    def row(self, **updates):
        source = {"Trip Date": datetime(2023, 6, 5), "Trip Status": "comp", "Total Passengers": 3,
                  "Requested Pick-up Time": time(8, 0), "Earliest Pick-up": time(8, 15),
                  "Promised Pick-up Time": time(8, 30), "Reported Pick-up Arrival Time": time(8, 12),
                  "Reported Pick-up Departure Time": time(8, 15), "Reported Drop-Off Arrival Time": time(8, 45),
                  "Trip Act. OB-time (minutes)": 30, "Actual Trip Duration": 33,
                  "Direct Estimated Duration": 20, "Pick-up OTP (minutes)": -18,
                  "Pick-up Latitude": 33.5, "Pick-up Longitude": -86.8,
                  "Drop-off Latitude": 33.6, "Drop-off Longitude": -86.7,
                  "Customer Number": "private-person", "Trip ID": "private-trip", "Run ID": "private-run",
                  "Order Time": datetime(2023, 5, 20, 11), "Pick-up Street": "private-street"}
        source.update(updates)
        return source

    def test_desired_service_time_source_passengers_and_completed_metrics(self):
        row = normalize_request(self.row(), 7, "run-0001")
        self.assertEqual(row["trip_date"], "2023-06-05")
        self.assertEqual(row["pickup_time"], "08:00:00")
        self.assertEqual(row["pickup_time_basis"], "requested_pickup")
        self.assertEqual(row["passengers"], 3)
        self.assertEqual(row["actual_trip_minutes"], 30)
        self.assertEqual(row["actual_trip_duration_minutes"], 33)
        self.assertEqual(row["detour_ratio"], 1.5)
        self.assertEqual(row["pickup_lateness_minutes"], 12)
        self.assertEqual(row["source_pickup_otp_minutes"], -18)
        self.assertFalse(any("private" in str(value) for value in row.values()))
        self.assertEqual(row["request_id"], "ecolane-000007")

    def test_missing_requested_time_falls_back_to_earliest_then_promised(self):
        row = normalize_request(self.row(**{"Requested Pick-up Time": None}), 1)
        self.assertEqual(row["pickup_time"], "08:15:00")
        self.assertEqual(row["pickup_lateness_minutes"], -3)
        row = normalize_request(self.row(**{"Requested Pick-up Time": None, "Earliest Pick-up": None}), 1)
        self.assertEqual(row["pickup_time_basis"], "promised_pickup")

    def test_cancelled_trip_never_contributes_zero_or_stale_completed_metrics(self):
        row = normalize_request(self.row(**{"Trip Status": "cancel", "Actual Trip Duration": 0}), 1)
        self.assertEqual(row["status_group"], "cancel")
        for field in ("actual_trip_minutes", "actual_trip_duration_minutes", "detour_ratio",
                      "pickup_lateness_minutes", "source_pickup_otp_minutes"):
            self.assertIsNone(row[field])

    def test_invalid_passengers_and_durations_stay_unavailable(self):
        row = normalize_request(self.row(**{"Total Passengers": 0, "Trip Act. OB-time (minutes)": 0,
                                            "Direct Estimated Duration": float("nan")}), 1)
        self.assertIsNone(row["passengers"])
        self.assertIsNone(row["actual_trip_minutes"])
        self.assertIsNone(row["direct_estimated_minutes"])
        self.assertIsNone(row["detour_ratio"])
        self.assertIsNone(normalize_request(self.row(**{"Trip Date": None}), 1))

    def test_status_groups_preserve_supply_failures_and_exclude_no_shows(self):
        self.assertEqual(status_group("Seat Unavailable"), "supply_issue")
        self.assertEqual(status_group("no-show"), "no_show")
        self.assertEqual(status_group("new unknown code"), "unknown")

    def test_signed_pickup_delay_handles_midnight_without_clipping_early_pickups(self):
        row = normalize_request(self.row(**{"Requested Pick-up Time": time(23, 55),
                                            "Reported Pick-up Arrival Time": time(0, 10)}), 1)
        self.assertEqual(row["pickup_lateness_minutes"], 15)

    def test_preparation_filters_dates_deduplicates_and_records_empty_calendar_days(self):
        rows = [self.row(), self.row(), self.row(**{"Trip ID": "another", "Trip Status": "cancel"}),
                self.row(**{"Trip ID": "old", "Trip Date": date(2022, 7, 1)})]
        sheet = SimpleNamespace(iter_rows=lambda values_only: iter(
            [tuple(SOURCE_FIELDS)] + [tuple(row.get(key) for key in SOURCE_FIELDS) for row in rows]))
        class Book:
            def __getitem__(self, key):
                return sheet
            def close(self):
                pass
        reader = SimpleNamespace(load_workbook=lambda *args, **kwargs: Book())
        with tempfile.TemporaryDirectory() as folder, patch.dict("sys.modules", {"openpyxl": reader}):
            source, target = Path(folder) / "original.xlsx", Path(folder) / "requests.csv"
            source.write_bytes(b"source bytes used for provenance hash")
            manifest = prepare(source, target, "2023-06-05", "2023-06-11")
            with target.open(newline="", encoding="utf-8") as handle:
                prepared = list(csv.DictReader(handle))
            self.assertEqual(len(prepared), 2)
            self.assertEqual(manifest["counts"]["excluded_duplicate_trip_id"], 1)
            self.assertEqual(manifest["counts"]["excluded_outside_extract_dates"], 1)
            self.assertEqual(len(manifest["daily"]), 7)
            self.assertEqual(manifest["daily"][-1]["source_rows"], 0)
            self.assertEqual(manifest["exported_status_counts"], {"completed": 1, "cancel": 1})
            self.assertEqual(manifest["source"]["date_start"], "2022-07-01")
            self.assertNotIn("private", target.read_text())
            self.assertEqual(json.loads(target.with_suffix(".manifest.json").read_text()), manifest)
            self.assertFalse(target.with_suffix(".csv.preparing").exists())

    def test_annual_joint_atoms_preserve_od_time_and_party_correlation(self):
        rows = [self.row(**{"Trip ID": "a", "Trip Date": date(2022, 7, 1),
                            "Requested Pick-up Time": time(8, 1), "Total Passengers": 2}),
                self.row(**{"Trip ID": "b", "Trip Date": date(2022, 7, 1),
                            "Requested Pick-up Time": time(8, 14), "Total Passengers": 2}),
                self.row(**{"Trip ID": "c", "Trip Date": date(2022, 7, 4),
                            "Requested Pick-up Time": time(9), "Total Passengers": 7,
                            "Drop-off Longitude": -86.6})]
        model = aggregate_annual_rows(rows)
        self.assertEqual(len(model["atoms"]), 2)
        self.assertEqual(model["atoms"][0][2:], [32, 2, 2])
        self.assertEqual(model["atoms"][1][2:], [36, 7, 1])
        self.assertNotEqual(model["atoms"][0][1], model["atoms"][1][1])
        self.assertEqual(model["counts"]["valid_passengers"], 11)
        self.assertEqual(model["day_atoms"][0], [[0, 2]])
        self.assertEqual(model["day_atoms"][3], [[1, 1]])
        self.assertEqual(model["atom_metrics"][0]["in_vehicle_minutes"], {"n": 2, "sum": 60})
        self.assertNotIn("private", json.dumps(model))

    def test_annual_mean_includes_observed_zero_days_but_not_missing_dates(self):
        rows = [self.row(**{"Trip ID": "a", "Trip Date": date(2022, 7, 1)}),
                self.row(**{"Trip ID": "b", "Trip Date": date(2022, 7, 1)}),
                self.row(**{"Trip ID": "c", "Trip Date": date(2022, 7, 2), "Trip Status": "cancel"}),
                self.row(**{"Trip ID": "d", "Trip Date": date(2022, 7, 4)})]
        model = aggregate_annual_rows(rows)
        self.assertEqual(model["training_day_indices"], [0, 1, 3])
        self.assertEqual(model["days"][1]["valid_requests"], 0)
        self.assertEqual(model["days"][1]["coverage"], "records_present")
        self.assertEqual(model["days"][2]["coverage"], "no_source_rows")
        self.assertEqual(model["summary"]["observed_day_requests"]["mean"], 1)
        self.assertEqual(model["summary"]["calendar_day_requests"]["mean"], .75)
        self.assertEqual(model["summary"]["positive_day_requests"]["mean"], 1.5)
        self.assertEqual(model["source_status_counts"], {"completed": 3, "cancel": 1})

    def test_annual_exclusions_and_sparse_counts_support_mapped_moments(self):
        rows = [self.row(**{"Trip ID": "a", "Trip Date": date(2022, 7, 1), "Total Passengers": 2}),
                self.row(**{"Trip ID": "b", "Trip Date": date(2022, 7, 1), "Total Passengers": 7}),
                self.row(**{"Trip ID": "c", "Trip Date": date(2022, 7, 2), "Trip Status": "noshow"}),
                self.row(**{"Trip ID": "d", "Trip Date": date(2022, 7, 3), "Pick-up Latitude": float("nan")}),
                self.row(**{"Trip ID": "a", "Trip Date": date(2022, 7, 1)})]
        model = aggregate_annual_rows(rows)
        self.assertEqual(model["counts"]["excluded_duplicate_trip_id"], 1)
        self.assertEqual(model["counts"]["excluded_invalid_coordinates"], 1)
        self.assertEqual(model["counts"]["excluded_status_no_show"], 1)
        allowed = {i for i, atom in enumerate(model["atoms"]) if atom[3] <= 6}
        retained = [sum(n for atom, n in model["day_atoms"][day] if atom in allowed)
                    for day in model["training_day_indices"]]
        self.assertEqual(retained, [1, 0, 0])
        self.assertEqual(sum(model["atoms"][i][4] for i in allowed), sum(retained))

    def test_annual_preparation_exports_aggregate_model_and_manifest(self):
        source_rows = [self.row(**{"Trip Date": date(2022, 7, 1)})]
        sheet = SimpleNamespace(iter_rows=lambda values_only: iter(
            [tuple(SOURCE_FIELDS)] + [tuple(row.get(key) for key in SOURCE_FIELDS) for row in source_rows]))
        class Book:
            def __getitem__(self, key):
                return sheet
            def close(self):
                pass
        reader = SimpleNamespace(load_workbook=lambda *args, **kwargs: Book())
        with tempfile.TemporaryDirectory() as folder, patch.dict("sys.modules", {"openpyxl": reader}):
            source, output = Path(folder) / "source.xlsx", Path(folder) / "annual.json"
            source.write_bytes(b"original")
            manifest = prepare_annual(source, output)
            model = json.loads(output.read_text())
            self.assertEqual(model["kind"], "ecolane_annual_empirical")
            self.assertEqual(model["counts"]["source_rows"], 1)
            self.assertEqual(manifest["output"]["bytes"], output.stat().st_size)
            self.assertEqual(model["source"]["sha256"], manifest["source"]["sha256"])
            self.assertNotIn("private", output.read_text())
        with self.assertRaisesRegex(ValueError, "bin_seconds"):
            aggregate_annual_rows(source_rows, bin_seconds=1000)


if __name__ == "__main__":
    unittest.main()
