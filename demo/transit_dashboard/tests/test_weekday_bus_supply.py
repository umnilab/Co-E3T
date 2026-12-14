import copy
from datetime import datetime
from pathlib import Path
import unittest
from zoneinfo import ZoneInfo

from demo.transit_dashboard.weekday_bus_supply import build_bundle, DEFAULT_MAPPING
from demo.transit_dashboard.observed_baseline import _clip_run


class WeekdaySupplyTests(unittest.TestCase):
    def fixture(self):
        zone = ZoneInfo("America/Chicago")
        dates = ["2025-02-17", *sorted(DEFAULT_MAPPING.values()), "2025-02-22", "2025-02-23"]
        runs, daily, activity = [], [], []
        for i, day in enumerate(dates):
            epoch = datetime.fromisoformat(day + "T08:00:00").replace(tzinfo=zone).timestamp()
            runs.append({"id": f"original-{i}", "source_run_id": f"telemetry-{i}",
                         "source_vehicle_id": "bus-1", "pattern_id": "pattern-1",
                         "service_date": day, "first_epoch": epoch, "last_epoch": epoch + 30,
                         "trace": [[epoch, 1, 2], [epoch + 30, 3, 4]],
                         "stop_events": [{"arrival_epoch": epoch + 3,
                                          "departure_epoch": epoch + 7,
                                          "arrival_lower_epoch": epoch,
                                          "arrival_upper_epoch": epoch + 10,
                                          "departure_lower_epoch": epoch + 5,
                                          "departure_upper_epoch": epoch + 12,
                                          "cumulative_distance_m": 17}]})
            daily.append({"date": day, "coverage_status": "observed",
                          "first_gps_epoch": epoch, "last_gps_epoch": epoch + 30,
                          "observed_vehicle_ids": ["bus-1"], "observed_route_ids": ["route-1"]})
            activity.append({"date": day, "start_epoch": epoch, "end_epoch": epoch + 1800})
        return {"timezone": "America/Chicago", "runs": runs,
                "summary": {"daily": daily, "activity_bins": activity, "quality": {"whole_source": 1}},
                "patterns": [{"id": "pattern-1", "geometry": [[1, 2], [3, 4]]}],
                "stops": [{"id": "stop-1"}], "network": {"sha256": "same-network"},
                "gtfs_file": "gtfs_2025.zip", "limitations": []}

    def test_exact_shift_bounds_and_provenance(self):
        source = self.fixture()
        original = copy.deepcopy(source)
        result = build_bundle(source, Path("unused/source.json.gz"))
        self.assertEqual(source, original)
        self.assertEqual(len(result["runs"]), 5)
        for run in result["runs"]:
            before = next(r for r in source["runs"] if r["id"] == run["id"])
            delta = -7 * 86400 if before["service_date"] == "2025-02-24" else 0
            self.assertEqual(run["source_run_id"], before["source_run_id"])
            self.assertEqual(run["source_service_date"], before["service_date"])
            self.assertEqual(run["source_first_epoch"], before["first_epoch"])
            self.assertEqual(run["first_epoch"], before["first_epoch"] + delta)
            self.assertEqual(run["trace"], [[r[0] + delta, *r[1:]] for r in before["trace"]])
            for key, value in before["stop_events"][0].items():
                self.assertEqual(run["stop_events"][0][key], value + delta if key.endswith("_epoch") else value)
        for key in ("patterns", "stops", "network"):
            self.assertEqual(result[key], source[key])
        self.assertEqual(result["default_duration_seconds"], 432000)
        self.assertTrue(Path(result["gtfs_file"]).is_absolute())

    def test_only_five_weekdays_coverage_and_activity(self):
        result = build_bundle(self.fixture(), "source.json.gz")
        for rows in (result["summary"]["daily"], result["summary"]["activity_bins"]):
            self.assertEqual([row["date"] for row in rows], sorted(DEFAULT_MAPPING))
            self.assertTrue(all(datetime.fromisoformat(row["date"]).weekday() < 5 for row in rows))
            self.assertEqual(rows[0]["source_date"], "2025-02-24")
        self.assertEqual(result["summary"]["daily"][0]["simulation_epoch_shift_seconds"], -604800)
        self.assertEqual(result["summary"]["activity_bins"][0]["start_local"], "2025-02-17T08:00:00-06:00")
        self.assertNotIn("quality", result["summary"])
        self.assertEqual(result["source_bundle_summary"]["quality"], {"whole_source": 1})

    def test_partial_or_wrong_weekday_rejected(self):
        source = self.fixture()
        next(row for row in source["summary"]["daily"] if row["date"] == "2025-02-24")["coverage_status"] = "partial_collection_endpoint"
        with self.assertRaisesRegex(ValueError, "complete observed"):
            build_bundle(source, "source.json.gz")
        mapping = {**DEFAULT_MAPPING, "2025-02-17": "2025-02-22"}
        with self.assertRaisesRegex(ValueError, "same weekday"):
            build_bundle(self.fixture(), "source.json.gz", mapping)

    def test_native_preparation_retains_real_source_day(self):
        run = {"id": "original-Monday-run", "source_vehicle_id": "bus-1", "pattern_id": "line-1",
               "service_date": "2025-02-17", "source_service_date": "2025-02-24",
               "trace": [[100, 1, 2], [130, 3, 4]],
               "stop_events": [{"arrival_epoch": 105, "departure_epoch": 106, "pattern_index": 0,
                                "cumulative_distance_m": 0},
                               {"arrival_epoch": 125, "departure_epoch": 126, "pattern_index": 1,
                                "cumulative_distance_m": 100}]}
        prepared = _clip_run(run, 100, 150, ["stop-1", "stop-2"])
        self.assertEqual(prepared["source_run_id"], "original-Monday-run")
        self.assertEqual(prepared["source_service_date"], "2025-02-24")
        self.assertEqual(prepared["service_date"], "2025-02-17")
        self.assertEqual(prepared["arrival_seconds"], [5, 25])


if __name__ == "__main__":
    unittest.main()
