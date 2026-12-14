"""Imported timetables must survive validation, deployment and export."""
import copy
from pathlib import Path
import tempfile
import unittest

from demo.transit_dashboard.tests.test_transit import FakeClient, NETWORK
from demo.transit_dashboard.helpers.transit import TransitService


class TimetableTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        network = Path(self.temp.name) / "network.xml"
        network.write_text(NETWORK)
        self.client = FakeClient()
        self.client.current_tick = 100
        self.service = TransitService(self.client, network_file=network, step_size=0.2)
        self.plan = {"stops": copy.deepcopy(self.service.stops), "lines": copy.deepcopy(self.service.lines)}
        self.plan["lines"][0]["schedule"] = [
            {"trip_id": "second", "departure_seconds": [60, 70, 80, 90]},
            {"trip_id": "first", "departure_seconds": [0, 10.01, 20, 30]},
        ]

    def test_exact_per_stop_timetable_uses_holding_route_and_ceil_tick(self):
        self.service.set_scenario(self.plan)
        self.service.deploy(0)
        commands = self.client.commands
        runs = next(command for command in commands if command[0] == "runs")
        self.assertEqual(runs[1], ["line-1", "line-1"])
        self.assertEqual(runs[2], [[101, 151, 200, 250], [400, 450, 500, 550]])
        self.assertEqual([command for command in commands if command[0] == "bus"],
                         [("bus", "__transit_start__line-1", 2)])
        self.assertEqual(self.service.lines[0]["runs"], 2)
        self.assertEqual(self.service.export()["state"]["lines"][0]["schedule"][0]["trip_id"], "first")

    def test_invalid_timetables_leave_plan_and_simulator_untouched(self):
        for schedule in ([None], [], [{"departure_seconds": [0, 2]}],
                         [{"departure_seconds": [0, 2, 1, 3]}],
                         [{"departure_seconds": [False, 1, 2, 3]}],
                         [{"departure_seconds": [0, 1, 2, float("inf")]}]):
            with self.subTest(schedule=schedule):
                self.plan["lines"][0]["schedule"] = schedule
                with self.assertRaises(ValueError):
                    self.service.set_scenario(self.plan)
                self.assertNotIn("schedule", self.service.lines[0])
                self.assertEqual(self.client.commands, [])

    def test_holding_route_collision_is_preflight_failure(self):
        self.service.set_scenario(self.plan)
        self.client.query_bus_route = lambda: {"routeNames": ["__transit_start__line-1"]}
        with self.assertRaisesRegex(ValueError, "already contains"):
            self.service.deploy(0)
        self.assertFalse(self.service.deployment_started)
        self.assertEqual(self.client.commands, [])

    def test_baseline_reference_ignores_live_counters_but_tracks_input_edits(self):
        bundle = {"scenario": self.plan, "demand": {"mode": "events", "events": []},
                  "metadata": {"status": "ready", "service_date": "2023-06-01"}}
        self.service.set_baseline(bundle)
        self.assertFalse(self.service.state()["baseline_modified"])
        self.service.stops[0]["waiting"] = 8
        self.service.stops[0]["zone_id"] = 20
        self.assertFalse(self.service.state()["baseline_modified"])
        self.service.lines[0]["buses"] = 3
        self.assertTrue(self.service.state()["baseline_modified"])
        self.assertFalse(self.service.state()["calibration"]["source_comparison_available"])

    def test_invalid_baseline_is_atomic(self):
        old = self.service.state()
        with self.assertRaises(ValueError):
            self.service.set_baseline({"scenario": self.plan, "demand": {"mode": "invalid"}, "metadata": {}})
        current = self.service.state()
        for key in ("stops", "lines", "demand", "baseline"):
            self.assertEqual(old[key], current[key])


if __name__ == "__main__":
    unittest.main()
