import csv
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import zipfile

from demo.transit_dashboard.baseline import (
    BaselineUnavailable, DEFAULT_DATA_ROOT, _main_component, _RoadSnapper, _source_paths,
    active_services, discover_data_root, load_baseline, read_schedule, select_longest_patterns,
    snap_to_road, time_seconds,
)


def table(rows):
    stream = io.StringIO(newline="")
    writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
    writer.writeheader()
    writer.writerows(rows)
    return stream.getvalue()


class IdentityProjection:
    def transform(self, x, y, **_):
        return x, y


class BaselineTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.gtfs = self.root / "google_transit_Birmingham_AL.zip"
        self.calendar = [{"service_id": "weekday", "monday": "1", "tuesday": "1", "wednesday": "1",
                          "thursday": "1", "friday": "1", "saturday": "0", "sunday": "0",
                          "start_date": "20230501", "end_date": "20230630"}]
        self.tables = {
            "calendar.txt": self.calendar,
            "calendar_dates.txt": [{"service_id": "weekday", "date": "20230602", "exception_type": "2"}],
            "routes.txt": [{"route_id": "100", "route_long_name": "Test corridor"}],
            "stops.txt": [{"stop_id": "s1", "stop_name": "Station", "stop_lon": "0.1", "stop_lat": "0"},
                          {"stop_id": "s2", "stop_name": "Park", "stop_lon": "1.5", "stop_lat": "0"}],
            "trips.txt": [{"route_id": "100", "service_id": "weekday", "trip_id": f"t{i}", "block_id": "b1"}
                          for i in range(4)],
            "stop_times.txt": [{"trip_id": f"t{i}", "stop_id": f"s{j}", "stop_sequence": str(j),
                                "departure_time": f"{hour:02d}:{(j - 1) * 10:02d}:00"}
                               for i, hour in enumerate((5, 6, 7, 8)) for j in (1, 2)],
        }
        self.write_gtfs()
        self.roads = {
            "a": {"id": "a", "shape": [[0, 0], [1, 0]], "next": ["b"], "stop_eligible": True},
            "b": {"id": "b", "shape": [[1, 0], [2, 0]], "next": ["c"], "stop_eligible": True},
            "c": {"id": "c", "shape": [[2, 0], [0, 1]], "next": ["a"], "stop_eligible": True},
            "isolated": {"id": "isolated", "shape": [[20, 0], [21, 0]], "next": ["isolated"], "stop_eligible": True},
        }

    def write_gtfs(self):
        with zipfile.ZipFile(self.gtfs, "w") as archive:
            for name, rows in self.tables.items():
                archive.writestr(name, table(rows))

    def test_default_data_is_bundled_and_independent_of_working_directory(self):
        previous = Path.cwd()
        try:
            os.chdir(self.root)
            with patch.dict(os.environ, {"TRANSIT_DATA_DIR": ""}):
                root = discover_data_root()
                self.assertEqual(root, DEFAULT_DATA_ROOT)
                self.assertEqual(root, Path(__file__).resolve().parents[1] / "baseline_data")
                gtfs, demand = _source_paths(root)
                self.assertTrue(gtfs.is_file())
                self.assertTrue(demand.is_file())
                self.assertTrue(gtfs.is_relative_to(root))
                self.assertTrue(demand.is_relative_to(root))
        finally:
            os.chdir(previous)

    def test_explicit_and_environment_paths_override_the_bundle(self):
        environmental = self.root / "external"
        environmental.mkdir()
        with patch.dict(os.environ, {"TRANSIT_DATA_DIR": str(environmental)}):
            self.assertEqual(discover_data_root(), environmental)
            self.assertEqual(discover_data_root(self.root), self.root)

    def test_missing_override_is_reported_instead_of_silently_loading_bundle(self):
        missing = self.root / "missing"
        with patch.dict(os.environ, {"TRANSIT_DATA_DIR": str(missing)}):
            with self.assertRaisesRegex(BaselineUnavailable, "directory is unavailable"):
                discover_data_root()
        with self.assertRaisesRegex(BaselineUnavailable, "directory is unavailable"):
            discover_data_root(missing)

    def write_demand(self, rows):
        base = {"trip_date": "6/1/23", "pickup_time": "6:30", "dropoff_time": "7:00",
                "pickup_lat": "0", "pickup_lon": "0.2", "dropoff_lat": "0", "dropoff_lon": "1.8",
                "data_source": "ecolane", "run_id": "private-run-123", "customer": "private-name"}
        path = self.root / "paratransit_process/paratransit_demand.csv"
        path.parent.mkdir(exist_ok=True)
        path.write_text(table([dict(base, **r) for r in rows]), encoding="utf-8")

    def test_calendar_dates_override_weekly_service_and_validate_coverage(self):
        self.assertEqual(active_services(self.calendar, [], "2023-06-01"), {"weekday"})
        self.assertEqual(active_services(self.calendar, [], "2023-07-03"), set())
        self.assertEqual(active_services(self.calendar, self.tables["calendar_dates.txt"], "2023-06-02"), set())
        self.assertEqual(active_services(self.calendar, [{"service_id": "extra", "date": "20230604", "exception_type": "1"}], "2023-06-04"), {"extra"})

    def test_schedule_preserves_stop_times_and_half_open_window(self):
        data = read_schedule(self.gtfs, "2023-06-01", 6 * 3600, 2 * 3600)
        runs = list(data["patterns"].values())[0]
        self.assertEqual([r["trip_id"] for r in runs], ["t1", "t2"])
        self.assertEqual([r["departure_seconds"] for r in runs], [[0, 600], [3600, 4200]])
        with self.assertRaisesRegex(BaselineUnavailable, "No GTFS service"):
            read_schedule(self.gtfs, "2023-06-02", 0, 86400)

    def test_gtfs_after_midnight_and_invalid_times(self):
        self.assertEqual(time_seconds("25:05:30"), 90330)
        for bad in ("6:80", "-1:30", "6", "nan", "06:10:61"):
            with self.assertRaises(ValueError):
                time_seconds(bad)

    def test_invalid_external_feed_is_an_unavailable_baseline(self):
        with self.assertRaisesRegex(BaselineUnavailable, "invalid service date range"):
            active_services([dict(self.calendar[0], start_date="unknown")], [], "2023-06-01")
        self.gtfs.write_text("not a ZIP", encoding="utf-8")
        with self.assertRaisesRegex(BaselineUnavailable, "readable ZIP"):
            read_schedule(self.gtfs, "2023-06-01", 6 * 3600, 7200)

    def test_frequency_feed_is_not_misrepresented_as_exact_schedule(self):
        self.tables["frequencies.txt"] = [{"trip_id": "t1", "headway_secs": "900"}]
        self.write_gtfs()
        with self.assertRaisesRegex(BaselineUnavailable, "frequency"):
            read_schedule(self.gtfs, "2023-06-01", 6 * 3600, 7200)

    def test_mapping_uses_connected_component_and_nearest_segments(self):
        roads = _main_component(self.roads)
        self.assertEqual(set(roads), {"a", "b", "c"})
        grid = _RoadSnapper(roads, 2)
        for x, y in [(0.2, 0.1), (1.5, -0.1), (0.6, 0.8)]:
            self.assertEqual(grid.snap(x, y), snap_to_road(x, y, roads))
        with self.assertRaises(ValueError):
            grid.snap(30, 30)

    @patch("demo.transit_dashboard.baseline._projector", return_value=IdentityProjection())
    def test_real_rows_filtering_anonymous_zones_and_hourly_replay(self, _):
        self.write_demand([{}, {"pickup_time": "7:00"}, {"data_source": "azuga"},
                           {"trip_date": "6/2/23"}, {"pickup_time": "8:00"},
                           {"pickup_time": "bad"}, {"pickup_lon": "50", "pickup_lat": "50"},
                           {"dropoff_lon": "0.21"}])
        bundle = load_baseline("unused.net.xml", self.roads, self.root, demand_mode="replay", service_date="2023-06-01",
                               start_time="06:00:00", route_id="100", duration_seconds=7200, max_snap_m=2)
        events, meta = bundle["demand"]["events"], bundle["metadata"]
        self.assertEqual([r["time_seconds"] for r in events], [1800, 3600])
        self.assertTrue(all(r["passengers"] == 1 and r["mode"] == "taxi" for r in events))
        self.assertEqual(meta["observed"]["requests"], 2)
        self.assertEqual(meta["observed"]["source_rows"], 4)
        self.assertEqual([(r["date"], r["hour"], r["requests"], r["source_requests"])
                          for r in meta["observed"]["hourly_requests"]], [
            ("2023-06-01", "06:00", 1, 3), ("2023-06-01", "07:00", 1, 1)])
        self.assertEqual(meta["filters"]["excluded_other_sources"], 1)
        self.assertEqual(meta["filters"]["excluded_unmapped_or_invalid_od"], 1)
        self.assertEqual(meta["filters"]["excluded_same_zone"], 1)
        self.assertEqual(meta["suggested_taxi_count"], 1)
        self.assertEqual(len(bundle["scenario"]["stops"]), 4)
        self.assertEqual(bundle["scenario"]["lines"][0]["schedule"][0]["departure_seconds"], [0, 600])
        self.assertNotIn("private-name", json.dumps(bundle))
        self.assertNotIn("private-run-123", json.dumps(bundle))
        self.assertFalse(any(s["road_id"] == "isolated" for s in bundle["scenario"]["stops"]))

    @patch("demo.transit_dashboard.baseline._projector", return_value=IdentityProjection())
    def test_no_matching_demand_fails_clearly(self, _):
        self.write_demand([{"data_source": "azuga"}])
        with self.assertRaisesRegex(BaselineUnavailable, "No mappable Ecolane"):
            load_baseline("unused.net.xml", self.roads, self.root, demand_mode="replay", service_date="2023-06-01",
                          start_time="06:00:00", route_id="100", duration_seconds=7200, max_snap_m=2)

    @patch("demo.transit_dashboard.baseline._projector", return_value=IdentityProjection())
    def test_truncated_demand_row_does_not_abort_valid_replay(self, _):
        self.write_demand([{}])
        path = self.root / "paratransit_process/paratransit_demand.csv"
        with path.open("a", encoding="utf-8") as source:
            source.write("6/1/23,6:30\n")
        bundle = load_baseline("unused.net.xml", self.roads, self.root, demand_mode="replay", service_date="2023-06-01",
                               start_time="06:00:00", route_id="100", duration_seconds=7200, max_snap_m=2)
        self.assertEqual(len(bundle["demand"]["events"]), 1)
        self.assertEqual(bundle["metadata"]["filters"]["excluded_other_sources"], 1)

    def test_all_routes_weekly_calendar_exceptions_and_no_invented_sunday(self):
        self.tables["routes.txt"].append({"route_id": "20", "route_long_name": "Other corridor"})
        self.tables["trips.txt"].append({"route_id": "20", "service_id": "weekday", "trip_id": "other", "block_id": "b2"})
        self.tables["stop_times.txt"].extend([
            {"trip_id": "other", "stop_id": "s2", "stop_sequence": "1", "departure_time": "9:00:00"},
            {"trip_id": "other", "stop_id": "s1", "stop_sequence": "2", "departure_time": "9:10:00"}])
        self.tables["calendar_dates.txt"] = [
            {"service_id": "weekday", "date": "20230607", "exception_type": "2"},
            {"service_id": "weekday", "date": "20230610", "exception_type": "1"}]
        self.write_gtfs()
        data = read_schedule(self.gtfs, "2023-06-05", 0, 7 * 86400)
        self.assertEqual(data["selected_route_ids"], ["100", "20"])
        self.assertEqual(sum(len(runs) for runs in data["patterns"].values()), 25)
        self.assertEqual([row["scheduled_runs"] for row in data["daily_service"]], [5, 5, 0, 5, 5, 5, 0])
        runs = [run for runs in data["patterns"].values() for run in runs]
        self.assertEqual({run["service_date"] for run in runs},
                         {"2023-06-05", "2023-06-06", "2023-06-08", "2023-06-09", "2023-06-10"})
        self.assertTrue(all(0 <= run["departure_seconds"][0] < 7 * 86400 for run in runs))

    def test_previous_service_day_after_midnight_departure_is_included_once(self):
        self.tables["trips.txt"].append({"route_id": "100", "service_id": "overnight", "trip_id": "late", "block_id": "b3"})
        self.tables["stop_times.txt"].extend([
            {"trip_id": "late", "stop_id": "s1", "stop_sequence": "1", "departure_time": "25:00:00"},
            {"trip_id": "late", "stop_id": "s2", "stop_sequence": "2", "departure_time": "25:10:00"}])
        self.tables["calendar_dates.txt"].extend([
            {"service_id": "overnight", "date": "20230604", "exception_type": "1"},
            {"service_id": "overnight", "date": "20230611", "exception_type": "1"}])
        self.write_gtfs()
        data = read_schedule(self.gtfs, "2023-06-05", 0, 7 * 86400)
        late = [run for runs in data["patterns"].values() for run in runs if run["trip_id"] == "late"]
        self.assertEqual(len(late), 1)
        self.assertEqual(late[0]["service_date"], "2023-06-04")
        self.assertEqual(late[0]["departure_seconds"], [3600, 4200])

    def test_partial_window_outside_calendar_is_not_claimed_as_zero_service(self):
        with self.assertRaisesRegex(BaselineUnavailable, "missing coverage is not zero service"):
            read_schedule(self.gtfs, "2023-06-29", 0, 4 * 86400)
        # Ending exactly at July 1 midnight requests no time on July 1.
        data = read_schedule(self.gtfs, "2023-06-29", 0, 2 * 86400)
        self.assertEqual([row["date"] for row in data["daily_service"]], ["2023-06-29", "2023-06-30"])

    def test_calendar_dates_only_feed_keeps_internal_gap_as_no_service(self):
        del self.tables["calendar.txt"]
        self.tables["calendar_dates.txt"] = [
            {"service_id": "weekday", "date": "20230605", "exception_type": "1"},
            {"service_id": "weekday", "date": "20230607", "exception_type": "1"}]
        self.write_gtfs()
        data = read_schedule(self.gtfs, "2023-06-05", 0, 3 * 86400)
        self.assertEqual([row["scheduled_runs"] for row in data["daily_service"]], [4, 0, 4])
        with self.assertRaisesRegex(BaselineUnavailable, "does not cover requested dates"):
            read_schedule(self.gtfs, "2023-06-05", 0, 4 * 86400)

    def test_longest_pattern_keeps_real_runs_without_duplicate_stop_inflation(self):
        def run(identifier):
            return [{"trip_id": identifier, "service_date": "2023-06-05", "departure_seconds": [0, 30, 60]}]
        schedule = {"patterns": {
            ("1", ("a", "b", "a", "b", "a")): run("repeated"),
            ("1", ("a", "c", "b")): run("lexically-later"),
            ("1", ("a", "b", "c")): run("longest"),
            ("20", ("x", "y")): run("other-route")},
            "daily_service": [{"date": "2023-06-05", "service_date": "2023-06-05", "scheduled_runs": 4}]}
        selected = select_longest_patterns(schedule)
        self.assertEqual(set(selected["patterns"]), {("1", ("a", "b", "c")), ("20", ("x", "y"))})
        self.assertEqual(selected["patterns"][("1", ("a", "b", "c"))][0]["trip_id"], "longest")
        self.assertEqual(selected["daily_service"][0]["scheduled_runs"], 2)
        self.assertEqual(selected["daily_service"][0]["source_scheduled_runs"], 4)

    @patch("demo.transit_dashboard.baseline._projector", return_value=IdentityProjection())
    def test_default_annual_scenario_needs_no_historical_demand_csv(self, _):
        path = self.root / "paratransit_process/annual_demand_model.json"
        path.parent.mkdir()
        path.write_text(json.dumps({"schema_version": 1, "bin_seconds": 900,
                                    "locations": [[0.2, 0], [1.8, 0]], "atoms": [[0, 1, 24, 1, 2]],
                                    "days": [{"date": "2022-07-01", "source_rows": 2}],
                                    "day_atoms": [[[0, 2]]], "training_day_indices": [0],
                                    "source": {"date_start": "2022-07-01", "date_end": "2023-06-30"}}), encoding="utf-8")
        bundle = load_baseline("unused.net.xml", self.roads, self.root, max_snap_m=2)
        self.assertEqual(len(bundle["demand"]["events"]), 14)
        self.assertEqual([row["requests"] for row in bundle["metadata"]["demand_model"]["daily_counts"]], [2] * 7)
        self.assertEqual(bundle["metadata"]["demand_model"]["kind"], "annual_empirical")
        self.assertIsNone(bundle["metadata"]["observed"]["requests"])
        self.assertIn("annual_model", bundle)
        self.assertEqual(len(bundle["scenario"]["lines"]), 1)
        self.assertEqual(len(bundle["scenario"]["stops"]), 4)

    @patch("demo.transit_dashboard.baseline._projector", return_value=IdentityProjection())
    def test_weekly_enriched_rows_preserve_dates_passengers_statuses_and_targets(self, _):
        self.write_demand([{}])  # A richer extract must take priority over this legacy copy.
        source = self.root / "paratransit_process/ecolane_requests.csv"
        base = {"trip_date": "2023-06-05", "pickup_time": "06:00:00", "dropoff_time": "07:00:00",
                "pickup_lat": "0", "pickup_lon": "0.2", "dropoff_lat": "0", "dropoff_lon": "1.8",
                "data_source": "ecolane", "run_id": "private", "passengers": "3", "status_group": "completed",
                "pickup_time_basis": "requested_pickup", "actual_trip_minutes": "13", "detour_ratio": "1.3",
                "pickup_lateness_minutes": "-5"}
        source.write_text(table([base, dict(base, trip_date="2023-06-06", passengers="2"),
                                 dict(base, status_group="cancel"), dict(base, status_group="no_show"),
                                 dict(base, status_group="supply_issue", actual_trip_minutes=""),
                                 dict(base, passengers=""), dict(base, trip_date="2023-06-12", pickup_time="00:00:00")]),
                          encoding="utf-8")
        bundle = load_baseline("unused.net.xml", self.roads, self.root, demand_mode="replay", max_snap_m=2)
        events, meta = bundle["demand"]["events"], bundle["metadata"]
        self.assertEqual([event["time_seconds"] for event in events], [21600, 21600, 108000])
        self.assertEqual(meta["observed"]["passengers"], 8)
        self.assertEqual(meta["filters"]["excluded_status_cancel"], 1)
        self.assertEqual(meta["filters"]["excluded_status_no_show"], 1)
        self.assertEqual(meta["filters"]["excluded_invalid_passengers"], 1)
        self.assertEqual(len(meta["observed"]["hourly_requests"]), 168)
        self.assertEqual(len(meta["observed"]["daily_requests"]), 7)
        self.assertEqual(meta["observed"]["daily_requests"][0]["requests"], 2)
        self.assertEqual(meta["observed"]["daily_requests"][-1]["coverage"], "no_source_rows")
        self.assertEqual(meta["observed"]["calibration"]["in_vehicle_minutes"], {"n": 2, "mean": 13, "median": 13})
        self.assertEqual(meta["observed"]["calibration"]["pickup_lateness_minutes"]["mean"], -5)
        self.assertEqual(meta["end_date"], "2023-06-12")
        self.assertEqual(meta["end_time"], "00:00:00")
        self.assertNotIn("private", json.dumps(bundle))

    @patch("demo.transit_dashboard.baseline._projector", return_value=IdentityProjection())
    def test_unmapped_fixed_stops_report_routes_instead_of_dropping_them(self, _):
        self.tables["stops.txt"][1]["stop_lon"] = "50"
        self.write_gtfs()
        self.write_demand([{}])
        with self.assertRaisesRegex(BaselineUnavailable, "No routes were silently removed") as raised:
            load_baseline("unused.net.xml", self.roads, self.root, demand_mode="replay", max_snap_m=2)
        self.assertEqual(raised.exception.mapping_audit[0]["stop_id"], "s2")
        self.assertEqual(raised.exception.mapping_audit[0]["route_ids"], ["100"])


if __name__ == "__main__":
    unittest.main()
