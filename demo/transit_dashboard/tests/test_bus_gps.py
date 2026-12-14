import csv
from datetime import date, datetime, timezone
from pathlib import Path
import tempfile
import unittest

from demo.transit_dashboard.bus_gps import (
    Settings, clean_gps, infer_stop_events, parse_gps_time, parse_poll_time,
    service_ids_on, split_vehicle_points, observed_activity_bins, read_table,
)


def point(t, x, y=0, **changes):
    return {"epoch": float(t), "x": float(x), "y": float(y), "speed_mph": 15,
            "route_id": "1", "direction": "O", "block_id": "1", "trip_id": "900", **changes}


def stop(identifier, x, y=0):
    return {"id": identifier, "gps_x": float(x), "gps_y": float(y)}


class BusGpsTests(unittest.TestCase):
    def test_epoch_suffix_is_not_applied_twice_and_poll_is_utc(self):
        value, offset = parse_gps_time("/Date(1739808411000-0600)/")
        self.assertEqual(offset, "-0600")
        self.assertEqual(datetime.fromtimestamp(value, timezone.utc).isoformat(), "2025-02-17T16:06:51+00:00")
        self.assertEqual(parse_poll_time("2025-02-17T16:07:01") - value, 10)

    def test_calendar_exception_prevents_claiming_sunday_zero_service(self):
        calendar = [{"service_id": "weekday", "start_date": "20250101", "end_date": "20251231",
                     **{day: "0" for day in ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")}}]
        exceptions = [{"service_id": "weekday", "date": "20250223", "exception_type": "1"}]
        self.assertEqual(service_ids_on(date(2025, 2, 23), calendar, exceptions), {"weekday"})

    def test_stream_deduplicates_and_excludes_stale_without_staff_fields(self):
        base = {"LastUpdated": "/Date(1739808411000-0600)/", "timestamp": "2025-02-17T16:07:01",
                "Latitude": "33.5", "Longitude": "-86.8", "Speed": "10", "VehicleId": "12",
                "GPSStatus": "2", "CommStatus": "GOOD", "RouteId": "1", "Direction": "O",
                "BlockFareboxId": "101", "TripId": "900", "RunId": "1", "StopId": "0", "DriverName": "private"}
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "gps.csv"
            with path.open("w", newline="") as stream:
                writer = csv.DictWriter(stream, fieldnames=list(base))
                writer.writeheader()
                writer.writerows([base, base, {**base, "timestamp": "2025-02-17T17:07:01"}])
            vehicles, audit = clean_gps(path, lambda x, y: (x, y))
        self.assertEqual(len(vehicles["12"]), 1)
        self.assertEqual(audit["counts"]["duplicate_vehicle_observation_time"], 1)
        self.assertEqual(audit["counts"]["excluded_stale_or_future_observation"], 1)
        self.assertNotIn("DriverName", vehicles["12"][0])

    def test_long_gaps_trip_changes_and_teleports_split(self):
        points = [point(0, 0), point(20, 50), point(200, 60), point(220, 65, trip_id="930"), point(221, 10000)]
        parts, reasons = split_vehicle_points(points)
        self.assertEqual([len(part) for part in parts], [2, 1, 1, 1])
        self.assertEqual(reasons["observation_gap"], 1)
        self.assertEqual(reasons["source_trip_or_direction_change"], 1)
        self.assertEqual(reasons["implausible_spatial_jump"], 1)

    def test_short_passage_interpolation_preserves_uncertainty_and_distance(self):
        events = infer_stop_events([point(0, 0), point(20, 200)], [stop("s", 100)])
        self.assertEqual(len(events), 1)
        event = events[0]
        self.assertEqual(event["method"], "short_segment_interpolated_passage")
        self.assertEqual(event["arrival_epoch"], 10)
        self.assertEqual((event["arrival_lower_epoch"], event["arrival_upper_epoch"]), (0, 20))
        self.assertEqual(event["arrival_epoch"], event["departure_epoch"])
        self.assertEqual(event["cumulative_distance_m"], 100)

    def test_long_gap_and_long_chord_do_not_create_a_stop_visit(self):
        self.assertEqual(infer_stop_events([point(0, 0), point(200, 200)], [stop("s", 100)]), [])
        self.assertEqual(infer_stop_events([point(0, 0), point(20, 1000)], [stop("s", 500)]), [])

    def test_supported_stationary_dwell_does_not_extend_beyond_samples(self):
        points = [point(0, -100), point(10, 0, speed_mph=0), point(30, 1, speed_mph=0), point(40, 100)]
        event = infer_stop_events(points, [stop("s", 0)])[0]
        self.assertEqual(event["method"], "near_stop_stationary_observations")
        self.assertEqual((event["arrival_epoch"], event["departure_epoch"]), (10, 30))
        self.assertEqual((event["arrival_lower_epoch"], event["departure_upper_epoch"]), (0, 40))

    def test_loop_occurrences_keep_distinct_pattern_indices_and_order(self):
        points = [point(0, 0), point(10, 200), point(20, 0)]
        events = infer_stop_events(points, [stop("shared", 0), stop("other", 200), stop("shared", 0)])
        self.assertEqual([event["pattern_index"] for event in events], [0, 1, 2])
        self.assertEqual([event["arrival_epoch"] for event in events], [0, 10, 20])
        self.assertEqual([event["cumulative_distance_m"] for event in events], [0, 200, 400])

    def test_invalid_parameters_fail(self):
        for value in (0, -1, float("nan"), True):
            with self.assertRaises(ValueError):
                Settings(max_interpolation_gap_seconds=value)

    def test_half_hour_fleet_bins_keep_gaps_unknown_and_boundaries_exclusive(self):
        bins = observed_activity_bins({"a": [point(0, 0), point(1800, 1), point(5400, 2)],
                                      "b": [point(1799, 2)]})
        self.assertEqual([row["observed_vehicle_count"] for row in bins], [2, 1, 0, 1])
        self.assertFalse(bins[2]["has_gps_observations"])
        self.assertEqual(bins[0]["end_epoch"], bins[1]["start_epoch"])

    def test_only_known_malformed_shapes_header_is_repaired(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "shapes.txt"
            path.write_text(")shape_id,shape_pt_lat,shape_pt_lon\nx,33.5,-86.8\n")
            self.assertEqual(read_table(path)[0]["shape_id"], "x")


if __name__ == "__main__":
    unittest.main()
