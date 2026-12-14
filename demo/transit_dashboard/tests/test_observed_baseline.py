import copy
import json
from pathlib import Path
import tempfile
import unittest

from demo.transit_dashboard.observed_baseline import (_clip_run, assign_timetable_resources,
    stop_aliases, trace_distances, _scheduled_trajectory, clip_trace)
from demo.transit_dashboard.tests.test_transit import FakeClient, NETWORK
from demo.transit_dashboard.helpers.transit import TransitService
from demo.transit_dashboard.helpers.transit_observed import native_records, validate_schedule


class ObservedClient(FakeClient):
    def query_capabilities(self):
        return {**super().query_capabilities(), "transitObservedBusVersion": 1}

    def add_observed_bus_runs(self, data):
        self.commands.append(("observed", copy.deepcopy(data)))
        return self.result("observed", [{"busId": 50, "sourceVehicleId": row["sourceVehicleId"],
            "addedRunIds": [run["sourceRunId"] for run in row["runs"]], "status": "ok"} for row in data])


class ObservedBaselineTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        network = Path(temp.name) / "network.xml"
        network.write_text(NETWORK)
        self.client = ObservedClient()
        self.service = TransitService(client=self.client, network_file=network, fixed_routes=True)
        stops = copy.deepcopy(self.service.stops)
        line = {**self.service.lines[0], "supply_mode": "observed_replay"}
        self.run = {"source_run_id": "gps-run", "source_vehicle_id": "1900", "source_kind": "gps",
            "line_id": line["id"], "stop_ids": [stops[0]["id"], stops[2]["id"]],
            "arrival_seconds": [0, 60], "departure_seconds": [1, 62],
            "arrival_distance_m": [0, 200], "departure_distance_m": [1, 200],
            "trajectory": [[0, 0, 0], [1, 1, 0], [60, 200, 0], [62, 200, 0]]}
        line["schedule"] = [{"trip_id": self.run["source_run_id"], **{key: self.run[key] for key in
            ("stop_ids", "arrival_seconds", "departure_seconds", "arrival_distance_m", "departure_distance_m")}}]
        self.bundle = {"scenario": {"stops": stops, "lines": [line]},
            "demand": {"mode": "events", "events": [], "max_wait_seconds": 600},
            "metadata": {"status": "ready", "duration_seconds": 300},
            "bus_supply": {"mode": "observed_replay", "max_interpolation_gap_seconds": 90, "runs": [self.run]}}

    def test_sparse_replay_creates_one_native_bus_without_holding_or_physical_runs(self):
        self.service.set_baseline(self.bundle)
        self.service.deploy(0)
        kinds = [command[0] for command in self.client.commands]
        self.assertNotIn("bus", kinds)
        self.assertNotIn("runs", kinds)
        self.assertEqual(kinds.count("route"), 1)
        record = next(command[1][0] for command in self.client.commands if command[0] == "observed")
        self.assertEqual(record["sourceVehicleId"], "1900")
        self.assertEqual(record["runs"][0]["stopZoneIds"], [1, 3])
        self.assertEqual(record["runs"][0]["arrivalTicks"], [1, 300])
        self.assertEqual(self.service.observed_bus_registry, {"1900": 50})
        self.assertNotIn('"trajectory"', json.dumps(self.service.state()))
        self.assertNotIn("schedule", self.service.state()["lines"][0])
        self.assertTrue(self.service.state()["lines"][0]["timetable_available"])
        self.assertEqual(self.service.export()["state"]["lines"][0]["schedule"][0]["stop_ids"], self.run["stop_ids"])

    def test_missing_native_capability_rejected_before_any_mutation(self):
        self.service.set_baseline(self.bundle)
        self.client.query_capabilities = lambda: {"transitBusFutureScheduleVersion": 1}
        with self.assertRaisesRegex(ValueError, "GPS replay"):
            self.service.deploy(0)
        self.assertEqual(self.client.commands, [])

    def test_missing_parking_safeguard_is_rejected_before_fleet_creation(self):
        self.service.set_baseline(self.bundle)
        caps = self.client.query_capabilities()
        caps.pop("taxiIdleParkingVersion")
        self.client.query_capabilities = lambda: caps
        with self.assertRaisesRegex(ValueError, "idle-parking"):
            self.service.deploy(1)
        self.assertEqual(self.client.commands, [])

    def test_missing_approachable_pickup_mapping_is_rejected_before_mutation(self):
        self.service.set_baseline(self.bundle)
        caps = self.client.query_capabilities()
        caps.pop("transitTaxiPickupEndpointVersion")
        self.client.query_capabilities = lambda: caps
        with self.assertRaisesRegex(ValueError, "pickup roads"):
            self.service.deploy(1)
        self.assertEqual(self.client.commands, [])

    def test_topology_is_fixed_and_failed_replacement_retains_replay(self):
        self.service.set_baseline(self.bundle)
        with self.assertRaisesRegex(ValueError, "tied to its mapped stops"):
            self.service.set_scenario(self.bundle["scenario"])
        broken = copy.deepcopy(self.bundle)
        broken["bus_supply"]["runs"][0]["trajectory"] = []
        with self.assertRaisesRegex(ValueError, "trajectory evidence"):
            self.service.set_baseline(broken)
        self.assertEqual(self.service._bus_supply, self.bundle["bus_supply"])

    def test_observed_plan_cannot_silently_be_imported_as_physical_gtfs_service(self):
        with self.assertRaisesRegex(ValueError, "GPS replay bundle"):
            self.service.set_scenario(self.bundle["scenario"])
        self.assertIsNone(self.service._bus_supply)

    def test_replay_rejects_overlapping_vehicle_runs(self):
        self.bundle["bus_supply"]["runs"].append({**self.run, "source_run_id": "overlap"})
        with self.assertRaisesRegex(ValueError, "overlapping runs"):
            self.service.set_baseline(self.bundle)
        self.assertIsNone(self.service._bus_supply)

    def test_bad_gap_or_duplicate_run_identity_fails_before_native_creation(self):
        self.bundle["bus_supply"]["max_interpolation_gap_seconds"] = 20
        with self.assertRaisesRegex(ValueError, "interpolation gap"):
            self.service.set_baseline(self.bundle)
        self.bundle["bus_supply"]["max_interpolation_gap_seconds"] = 90
        self.bundle["bus_supply"]["runs"].append({**self.run, "source_vehicle_id": "other"})
        with self.assertRaisesRegex(ValueError, "globally unique"):
            self.service.set_baseline(self.bundle)
        self.assertEqual(self.client.commands, [])

    def test_sparse_events_cannot_move_backwards_or_overlap_dwell(self):
        line = copy.deepcopy(self.bundle["scenario"]["lines"][0])
        line["schedule"][0]["stop_ids"].reverse()
        with self.assertRaisesRegex(ValueError, "ordered subset"):
            validate_schedule(line)
        line = copy.deepcopy(self.bundle["scenario"]["lines"][0])
        line["schedule"][0]["arrival_seconds"] = [0, .5]
        with self.assertRaisesRegex(ValueError, "overlap"):
            validate_schedule(line)

    def test_fallback_resource_partition_does_not_change_published_times(self):
        runs = [{"source_kind": "timetable", "source_vehicle_id": "scheduled-block-X", "source_run_id": str(i),
                 "arrival_seconds": [a], "departure_seconds": [b]} for i, (a, b) in enumerate([(1, 10), (3, 8), (11, 20)])]
        gps = {**runs[0], "source_kind": "gps", "source_vehicle_id": "1900"}
        result = assign_timetable_resources([*runs, gps])
        self.assertEqual(result["overlapping_blocks_split"], 1)
        self.assertEqual([r["source_vehicle_id"] for r in runs], ["scheduled-block-X-slot-1", "scheduled-block-X-slot-2", "scheduled-block-X-slot-1"])
        self.assertEqual(gps["source_vehicle_id"], "1900")
        self.assertEqual(runs[0]["departure_seconds"], [10])

    def test_trace_distance_uses_positions_at_arrival_and_departure(self):
        self.assertEqual(trace_distances([[0, 0, 0], [10, 100, 0], [20, 100, 100]], [0, 5, 10, 15, 20]), [0, 50, 100, 150, 200])
        with self.assertRaisesRegex(ValueError, "outside"):
            trace_distances([[0, 0, 0], [10, 100, 0]], [11])

    def test_stop_aliases_keep_repeated_physical_visits_distinct(self):
        source = {"id": "a", "name": "A", "network_mapping": "mapped", "road_id": "a", "x": 0, "y": 0, "road_snap_distance_m": 2}
        ids, mapped = stop_aliases({"stops": ["a", "a"]}, {"a": source})
        self.assertEqual(ids, ["a", "a-visit-2"])
        self.assertEqual([r["source_stop_id"] for r in mapped], ["a", "a"])

    def test_window_clip_preserves_sparse_supported_stops_only(self):
        run = {"id": "r", "source_vehicle_id": "v", "pattern_id": "line", "service_date": "2025-02-18",
            "stop_events": [{"arrival_epoch": t, "departure_epoch": t + 1, "pattern_index": i, "cumulative_distance_m": i * 10}
                            for i, t in enumerate([90, 100, 110, 120])],
            "trace": [[t, t, 0] for t in range(90, 123)]}
        result = _clip_run(run, 100, 120, ["a", "b", "c", "d"])
        self.assertEqual(result["stop_ids"], ["b", "c"])
        self.assertEqual(result["arrival_seconds"], [0, 10])
        self.assertEqual(result["trajectory"][0][0], 0)

    def test_window_boundaries_retain_surrounding_gps_evidence_without_extrapolation(self):
        points = [[90, 0, 0], [110, 20, 40], [130, 40, 80]]
        self.assertEqual(clip_trace(points, 100, 120), [[100, 10, 20], [110, 20, 40], [120, 30, 60]])
        self.assertEqual(clip_trace(points, 80, 100), [[90, 0, 0], [100, 10, 20]])
        self.assertEqual(clip_trace(points, 100, 120, max_gap=10), [[110, 20, 40]])


if __name__ == "__main__":
    unittest.main()
