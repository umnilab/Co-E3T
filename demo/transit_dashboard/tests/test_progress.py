"""Completed map frames remain readable while a long native step is running."""
import json
from pathlib import Path
import tempfile
import threading
import unittest
from urllib.request import Request, urlopen

from demo.transit_dashboard.server import make_server
from demo.transit_dashboard.tests.test_transit import FakeClient, NETWORK
from demo.transit_dashboard.helpers.transit import TransitService


class ProgressTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        network = Path(temporary.name) / "network.xml"
        network.write_text(NETWORK)
        self.client = FakeClient()
        self.client.query_vehicle = lambda ids, **kwargs: {"data": [
            {"vehicleId": 50, "x": self.client.current_tick * 10, "y": 0}]}
        self.service = TransitService(client=self.client, network_file=network,
                                      refresh_interval_seconds=1)

    def test_progress_is_unavailable_until_a_complete_snapshot(self):
        self.assertEqual(self.service.progress(), {"available": False})
        self.service.deploy(0)
        frame = self.service.progress()
        self.assertTrue(frame["available"])
        self.assertTrue(frame["partial_state"])
        self.assertNotIn("lines", frame)
        self.assertNotIn("demand", frame)
        frame["buses"][0]["x"] = -1000
        self.assertEqual(self.service.progress()["buses"][0]["x"], 0)

    def test_old_native_schedule_cannot_silently_leave_buses_parked(self):
        self.service.lines[0]["schedule"] = []
        self.client.query_capabilities = lambda: {}
        with self.assertRaisesRegex(ValueError, "future-run correction"):
            self.service.deploy(0)
        self.assertFalse(self.service.deployment_started)
        self.assertEqual(self.client.commands, [])

    def test_published_frame_keeps_old_history_and_stop_counts(self):
        self.service.deploy(0)
        frame = self.service._progress
        original = frame["history"][-1]["generated_requests"]
        self.service.generated_requests += 1
        self.service.stops[0]["waiting"] = 999
        self.service.snapshot(return_state=False)
        self.assertEqual(frame["history"][-1]["generated_requests"], original)
        self.assertNotEqual(frame["stops"][0]["waiting"], 999)

    def test_http_progress_reads_intermediate_positions_without_waiting_or_ticking(self):
        service = self.service
        service.deploy(0)
        blocked, release = threading.Event(), threading.Event()
        def tick(count):
            if self.client.current_tick == 5:
                blocked.set()
                if not release.wait(5):
                    raise RuntimeError("Test did not release the native step")
            self.client.current_tick += count
        self.client.tick = tick
        server = make_server(service, port=0)
        serving = threading.Thread(target=server.serve_forever, daemon=True)
        serving.start()
        base = f"http://127.0.0.1:{server.server_port}"
        result, errors = [], []
        def advance():
            try:
                request = Request(base + "/api/step", data=json.dumps({
                    "seconds": 3, "auto_dispatch": False, "compact": True,
                }).encode(), headers={"Content-Type": "application/json"})
                with urlopen(request, timeout=8) as response:
                    result.append(json.load(response))
            except Exception as error:
                errors.append(error)
        advancing = threading.Thread(target=advance, daemon=True)
        advancing.start()
        try:
            self.assertTrue(blocked.wait(2))
            with urlopen(base + "/api/progress", timeout=1) as response:
                intermediate = json.load(response)
            self.assertEqual(intermediate["tick"], 5)
            self.assertEqual(intermediate["seconds"], 1)
            self.assertEqual(intermediate["buses"][0]["x"], 50)
            self.assertEqual(self.client.current_tick, 5)
            self.assertTrue(advancing.is_alive())
            release.set()
            advancing.join(3)
            self.assertFalse(errors)
            self.assertEqual(result[0]["tick"], 15)
            self.assertEqual(result[0]["buses"][0]["x"], 150)
            self.assertGreater(result[0]["progress_revision"], intermediate["progress_revision"])
        finally:
            release.set()
            advancing.join(5)
            server.shutdown()
            server.server_close()
            serving.join(3)

    def test_failed_snapshot_keeps_last_complete_frame(self):
        self.service.deploy(0)
        previous = self.service.progress()
        self.client.current_tick = 10
        def fail(*args, **kwargs):
            raise RuntimeError("Incomplete native response")
        self.client.query_vehicle = fail
        with self.assertRaisesRegex(RuntimeError, "Incomplete native response"):
            self.service.snapshot()
        self.assertEqual(self.service.progress(), previous)

    def test_partial_vehicle_response_keeps_last_complete_frame(self):
        self.service.deploy(0)
        previous = self.service.progress()
        self.client.current_tick = 10
        self.client.query_vehicle = lambda *args, **kwargs: {"status": "partial", "data": []}
        with self.assertRaisesRegex(RuntimeError, "not fully accepted"):
            self.service.snapshot()
        self.assertEqual(self.service.progress(), previous)

    def test_failed_baseline_replacement_restores_progress(self):
        service = TransitService()
        service.snapshot()
        previous = service.progress()
        with self.assertRaises(ValueError):
            service.set_baseline({"metadata": {"duration_seconds": 86400},
                "scenario": service._plan_inputs(service.stops, service.lines),
                "demand": {"mode": "invalid"}})
        self.assertEqual(service.progress(), previous)


if __name__ == "__main__":
    unittest.main()
