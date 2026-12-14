"""Calendar-length runs retain exact demand timing and bounded native commands."""
import copy
import gzip
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from demo.transit_dashboard import network_data
from demo.transit_dashboard.tests.test_transit import FakeClient, NETWORK
from demo.transit_dashboard.helpers.transit import TransitService
from demo.transit_dashboard.helpers.transit_routes import road_components


class WeeklyServiceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        network = Path(self.temp.name) / "network.xml"
        network.write_text(NETWORK)
        self.network = network

    def bundle(self, service, duration=604800):
        event = {"origin": service.stops[0]["id"], "destination": service.stops[1]["id"],
                 "passengers": 1, "mode": "taxi"}
        return {"scenario": {"stops": service.stops, "lines": service.lines},
                "metadata": {"status": "ready", "service_date": "2023-06-05",
                             "start_time": "00:00:00", "duration_seconds": duration},
                "demand": {"mode": "events", "events": [dict(event, time_seconds=t)
                           for t in (0, 86400, 5 * 86400, 604799.8, 604800)]}}

    def test_week_ends_exactly_and_does_not_repeat_events_or_wrap_days(self):
        service = TransitService(network_file=self.network, refresh_interval_seconds=600)
        service.set_baseline(self.bundle(service))
        service.deploy(0)
        for _ in range(168):
            service.step(3600)
        state = service.state()
        self.assertTrue(state["at_horizon"])
        self.assertEqual(state["seconds"], 604800)
        self.assertEqual(state["remaining_seconds"], 0)
        self.assertEqual(state["metrics"]["generated_requests"], 4)
        self.assertEqual(service.step(3600)["seconds"], 604800)
        self.assertIsNone(state["metrics"]["completed_passengers"])
        self.assertEqual(state["calibration"]["replay"]["request_gap"], 0)
        self.assertEqual(len(state["history"]), 1000)
        exported = service.export()
        self.assertGreater(len(exported["history"]), 1000)
        self.assertEqual(len(exported["state"]["calibration"]["history_checks"]), len(exported["history"]))

    def test_horizon_clamps_last_step_and_compact_state_keeps_runtime_metrics(self):
        service = TransitService(network_file=self.network)
        bundle = self.bundle(service, duration=45)
        bundle["demand"]["events"] = []
        service.set_baseline(bundle)
        service.deploy(0)
        state = service.step(3600, compact=True)
        self.assertEqual(state["seconds"], 45)
        self.assertTrue(state["partial_state"])
        self.assertNotIn("lines", state)
        self.assertNotIn("demand", state)
        self.assertIn("metrics", state)
        self.assertIn("lines", service.export()["state"])

    def test_weekly_native_timetables_are_batched_without_changing_times(self):
        client = FakeClient()
        service = TransitService(client, network_file=self.network)
        plan = {"stops": copy.deepcopy(service.stops), "lines": copy.deepcopy(service.lines)}
        plan["lines"][0]["schedule"] = [{"trip_id": f"trip-{i}", "departure_seconds": [i * 3600 + j * 10 for j in range(4)]}
                                            for i in range(168)]
        service.set_scenario(plan)
        service.deploy(0)
        batches = [command[2] for command in client.commands if command[0] == "runs"]
        self.assertEqual([len(batch) for batch in batches], [50, 50, 50, 18])
        self.assertEqual(batches[-1][-1], [round((167 * 3600 + j * 10) / .2) for j in range(4)])
        self.assertEqual(len([command for command in client.commands if command[0] == "bus"]), 1)

    def test_compact_state_does_not_copy_omitted_weekly_inputs(self):
        service = TransitService(network_file=self.network)
        service.set_baseline(self.bundle(service))
        static_inputs = (service.lines, service.demand, service.baseline_metadata)
        original = copy.deepcopy
        with patch("demo.transit_dashboard.helpers.transit.copy.deepcopy", wraps=original) as copying:
            compact = service.state(compact=True)
        self.assertTrue(compact["partial_state"])
        self.assertFalse(any(call.args and any(call.args[0] is value for value in static_inputs)
                             for call in copying.call_args_list))
        full = service.state()
        self.assertEqual(compact["calibration"], full["calibration"])
        self.assertIsNot(full["lines"], service.lines)
        self.assertIsNot(full["demand"], service.demand)
        self.assertIsNot(full["baseline"], service.baseline_metadata)

    def test_city_size_limits_and_internal_steps_avoid_full_state_copies(self):
        service = TransitService(network_file=self.network)
        plan = {"stops": [{**service.stops[0], "id": f"zone-{i}"} for i in range(1200)],
                "lines": [{**service.lines[0], "id": f"route-{i}", "stops": ["zone-0", "zone-1"]} for i in range(57)]}
        service.set_scenario(plan)
        service.set_demand({"mode": "events", "events": []})
        service.deploy(0)
        with patch.object(service, "state", wraps=service.state) as state:
            service.step(3600)
        self.assertEqual(state.call_count, 1)
        self.assertEqual(len(service.history), 121)

    def test_road_components_distinguish_one_way_connection_from_return_path(self):
        roads = {"a": {"next": ["b"]}, "b": {"next": ["a", "c"]},
                 "c": {"next": ["d"]}, "d": {"next": ["c"]}}
        labels = road_components(roads)
        self.assertEqual(labels["a"], labels["b"])
        self.assertEqual(labels["c"], labels["d"])
        self.assertNotEqual(labels["a"], labels["c"])


class BundledNetworkTests(unittest.TestCase):
    def test_extraction_is_checked_and_custom_networks_are_untouched(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            target, manifest, archive = root / "data/network.xml", root / "network_manifest.json", root / "network.gz"
            raw = NETWORK.encode()
            archive.write_bytes(gzip.compress(raw))
            metadata = {"archive": archive.name, "sha256": hashlib.sha256(raw).hexdigest(), "uncompressed_bytes": len(raw)}
            manifest.write_text(json.dumps(metadata))
            with patch.object(network_data, "DEFAULT_NETWORK_PATH", target), patch.object(network_data, "MANIFEST_PATH", manifest):
                self.assertEqual(network_data.prepare_bundled_network(target), target)
                self.assertEqual(target.read_bytes(), raw)
                custom = root / "custom.xml"
                custom.write_text("custom")
                self.assertEqual(network_data.prepare_bundled_network(custom), custom)
                self.assertEqual(custom.read_text(), "custom")
                target.write_text("corrupted")
                network_data.prepare_bundled_network(target)
                self.assertEqual(target.read_bytes(), raw)
                target.unlink()
                metadata["sha256"] = "0" * 64
                manifest.write_text(json.dumps(metadata))
                with self.assertRaisesRegex(ValueError, "checksum"):
                    network_data.prepare_bundled_network(target)
                self.assertFalse(target.exists())
                self.assertEqual(list(target.parent.glob("*.tmp")), [])


if __name__ == "__main__":
    unittest.main()
