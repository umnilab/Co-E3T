"""Recovered clocks must remain evidence, while native buses own movement."""
import copy
from pathlib import Path
import tempfile
import unittest

from demo.transit_dashboard.baseline import BaselineUnavailable
from demo.transit_dashboard.helpers.transit import TransitService
from demo.transit_dashboard.helpers.transit_intermodal import _scheduled_run
from demo.transit_dashboard.recovered_schedule import recover_schedule_bundle, recover_run
from demo.transit_dashboard.tests.test_transit import FakeClient, NETWORK


class RecoveredScheduleTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        path = Path(temporary.name) / "network.xml"
        path.write_text(NETWORK.replace('</net>', '<connection from="d" to="a"/></net>'))
        self.client = FakeClient()
        self.service = TransitService(self.client, network_file=path)
        self.stops = copy.deepcopy(self.service.stops)
        self.ids = [stop["id"] for stop in self.stops]
        self.line = {**copy.deepcopy(self.service.lines[0]), "route_id": "1", "supply_mode": "observed_replay"}
        runs = [self.source_run("full", self.ids, [100, 130, 160, 190]),
                self.source_run("sparse", [self.ids[0], self.ids[3]], [300, 390])]
        self.line["schedule"] = [{"trip_id": run["source_run_id"], **{key: copy.deepcopy(run[key])
            for key in ("stop_ids", "arrival_seconds", "departure_seconds", "source_kind", "service_date")}} for run in runs]
        self.bundle = {"scenario": {"stops": self.stops, "lines": [self.line]},
            "demand": {"mode": "events", "events": [], "max_wait_seconds": 600},
            "metadata": {"status": "ready", "duration_seconds": 1000, "service_date": "2025-02-17",
                         "fixed_transit": {}, "bus_supply": {"mode": "observed_replay", "gps_runs": 2}, "limitations": []},
            "bus_supply": {"mode": "observed_replay", "max_interpolation_gap_seconds": 90, "runs": runs}}

    def source_run(self, identifier, ids, arrivals):
        # No trajectory is needed for recovery: only cleaned stop events matter.
        return {"source_run_id": identifier, "source_vehicle_id": "bus-" + identifier,
                "line_id": self.line["id"], "service_date": "2025-02-17", "source_service_date": "2025-02-24",
                "source_kind": "gps", "stop_ids": ids, "arrival_seconds": arrivals,
                "departure_seconds": [value + 5 for value in arrivals],
                "trajectory": [[value, index * 100, 0] for index, value in enumerate(arrivals)],
                "stop_evidence": [{"method": "near_stop_stationary_observations"} for _ in ids]}

    def recover(self):
        return recover_schedule_bundle(self.bundle, self.service.road_index)

    def test_recovery_preserves_source_anchors_marks_inference_and_does_not_modify_source(self):
        original = copy.deepcopy(self.bundle)
        recovered = self.recover()
        self.assertEqual(original, self.bundle)
        self.assertNotIn("bus_supply", recovered)
        line = recovered["scenario"]["lines"][0]
        self.assertEqual(line["stops"], self.ids)
        self.assertEqual(line["supply_mode"], "recovered_schedule")
        self.assertNotIn("geometry", line)
        full, sparse = line["schedule"]
        self.assertEqual(full["arrival_seconds"], [100, 130, 160, 190])
        self.assertEqual([sparse["arrival_seconds"][index] for index in (0, 3)], [300, 390])
        self.assertEqual([sparse["departure_seconds"][index] for index in (0, 3)], [305, 395])
        self.assertEqual([row["basis"] for row in sparse["stop_evidence"]],
                         ["cleaned_gps_stop_event", "within_run_interpolation", "within_run_interpolation", "cleaned_gps_stop_event"])
        self.assertEqual(sparse["source_service_date"], "2025-02-24")
        self.assertNotIn("trajectory", sparse)
        self.assertIsNone(_scheduled_run(sparse, 1, self.ids, False)["observed_run_id"])
        report = recovered["metadata"]["bus_supply"]["recovery"]
        self.assertEqual(report["stop_time_evidence_counts"], {"cleaned_gps_stop_event": 6, "within_run_interpolation": 2})
        self.assertEqual(report["status"], "recovered_unvalidated")
        self.assertEqual(line["buses"], 1)

    def test_native_deployment_uploads_complete_timetables_without_replay_or_observed_binding(self):
        recovered = self.recover()
        self.service.set_baseline(recovered)
        self.assertEqual(self.service.state()["bus_supply_mode"], "recovered_schedule")
        self.assertNotIn("schedule", self.service.state()["lines"][0])
        self.assertEqual(len(self.service.export()["state"]["lines"][0]["schedule"]), 2)
        self.service.deploy(0)
        commands = self.client.commands
        batches = [row for row in commands if row[0] == "runs"]
        self.assertEqual(len(batches), 1)
        expected = [[max(1, __import__('math').ceil(value / .2 - 1e-8)) for value in row["departure_seconds"]]
                    for row in recovered["scenario"]["lines"][0]["schedule"]]
        self.assertEqual(batches[0][2], expected)
        self.assertEqual([row for row in commands if row[0] == "bus"], [("bus", "__transit_start__line-1", 1)])
        self.assertNotIn("observed", [row[0] for row in commands])
        self.assertEqual(self.service.results()["bus_supply_mode"], "recovered_schedule")

    def test_endpoint_extrapolation_is_bounded_and_outside_window_is_excluded(self):
        run = {"trip_id": "partial", "indices": [1, 3], "arrival_seconds": [100, 160], "departure_seconds": [100, 160], "source_kind": "gps"}
        profile = {"first": 0, "last": 3, "running": [30, 30, 30], "dwell": [0, 0, 0, 0]}
        recovered = recover_run(self.line, run, profile, 1000, 30)
        self.assertEqual(recovered["arrival_seconds"], [70, 100, 130, 160])
        self.assertEqual(recovered["stop_evidence"][0]["basis"], "pattern_median_extrapolation")
        with self.assertRaisesRegex(ValueError, "extrapolation_exceeds"):
            recover_run(self.line, run, profile, 1000, 29)
        with self.assertRaisesRegex(ValueError, "outside_window"):
            recover_run(self.line, {**run, "arrival_seconds": [10, 70], "departure_seconds": [10, 70]}, profile, 1000, 30)

    def test_invalid_source_clock_is_audited_and_never_reordered_into_evidence(self):
        self.bundle["scenario"]["lines"][0]["schedule"][1]["arrival_seconds"] = [300, 200]
        result = self.recover()
        report = result["metadata"]["bus_supply"]["recovery"]
        self.assertEqual(report["recovered_runs"], 1)
        self.assertEqual(report["excluded_runs"], 1)
        self.assertEqual(report["exclusions"], {"invalid_or_nonmonotonic_stop_evidence": 1})

    def test_disconnected_native_return_is_not_treated_as_trajectory_replay(self):
        roads = copy.deepcopy(self.service.road_index)
        roads["d"]["next"] = ["exit"]
        with self.assertRaisesRegex(BaselineUnavailable, "connected native"):
            recover_schedule_bundle(self.bundle, roads)

    def test_published_fallback_stays_distinct_from_gps_and_uses_native_service(self):
        self.bundle["scenario"]["lines"][0]["schedule"][0]["source_kind"] = "timetable"
        result = self.recover()["scenario"]["lines"][0]["schedule"][0]
        self.assertEqual(result["source_kind"], "published_timetable")
        self.assertTrue(all(row["basis"] == "published_timetable" for row in result["stop_evidence"]))
        self.assertIsNone(_scheduled_run(result, 0, self.ids, False)["observed_run_id"])

    def test_recovered_topology_is_locked_and_invalid_replacement_is_atomic(self):
        recovered = self.recover()
        self.service.set_baseline(recovered)
        with self.assertRaisesRegex(ValueError, "tied to their source"):
            self.service.set_scenario(recovered["scenario"])
        broken = copy.deepcopy(recovered)
        broken["scenario"]["lines"][0]["schedule"][0]["departure_seconds"] = [0]
        with self.assertRaises(ValueError):
            self.service.set_baseline(broken)
        self.assertEqual(self.service.state()["bus_supply_mode"], "recovered_schedule")
        self.assertEqual(self.service.lines, recovered["scenario"]["lines"])

    def test_fleet_counts_overlap_not_all_source_vehicle_ids_over_a_week(self):
        line = self.bundle["scenario"]["lines"][0]
        line["schedule"].append({**copy.deepcopy(line["schedule"][0]), "trip_id": "overlap"})
        result = self.recover()
        self.assertEqual(result["scenario"]["lines"][0]["buses"], 2)


if __name__ == "__main__":
    unittest.main()
