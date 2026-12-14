"""Exercise candidate inspection, application and experiment export over HTTP."""
import copy
import json
import tempfile
import threading
import unittest
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from demo.transit_dashboard.server import make_server
from demo.transit_dashboard.tests.test_transit import NETWORK, FakeClient
from demo.transit_dashboard.helpers.transit import TransitService


class InspectionRenderer:
    def __init__(self):
        self.inspections, self.selections = [], []

    def inspect_stop_site(self, assessment):
        self.inspections.append(copy.deepcopy(assessment))
        return {"available": True, "sidewalk_distance_m": 4.0}

    def select_vehicle(self, identifier):
        self.selections.append(identifier)

    def state(self):
        return {"inspection_render_frames": len(self.inspections)}


class StopWorkflowTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.network = Path(self.temp.name) / "test.net.xml"
        self.network.write_text(NETWORK)
        self.service = TransitService(city="Town12", network_file=self.network, default_taxi_count=0)
        self.plan = {"stops": [{"id": "first", "name": "Current stop", "x": 20, "y": 0, "road_id": "a"},
                               {"id": "last", "name": "Destination", "x": 220, "y": 0, "road_id": "c"}],
                     "lines": [{"id": "line", "name": "Directional", "stops": ["first", "last"]}]}
        self.service.set_scenario(self.plan)
        self.server = make_server(self.service, port=0)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.close_server)
        self.url = f"http://127.0.0.1:{self.server.server_port}"

    def close_server(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(5)

    def request(self, path, body=None, origin=None):
        headers = {"Content-Type": "application/json"}
        if origin:
            headers["Origin"] = origin
        request = Request(self.url + path, data=json.dumps(body).encode() if body is not None else None,
                          headers=headers)
        with urlopen(request, timeout=5) as response:
            return json.load(response)

    def inspect(self, x=145):
        return self.request("/api/stop_site", {"stop_id": "first", "x": x, "y": 8, "road_id": "b"})

    def test_inspect_apply_export_keeps_the_original_comparison(self):
        state = self.inspect()
        candidate = state["stop_selection"]["candidates"][0]
        self.assertEqual(state["stops"][0]["x"], 20)
        self.assertFalse(state["deployment_started"])
        self.assertEqual(candidate["candidate"], {"x": 145, "y": 0, "road_id": "b"})
        self.assertEqual(candidate["baseline"], {"x": 20, "y": 0, "road_id": "a"})
        self.assertEqual(candidate["metrics"]["road_snap_m"], 8)
        self.assertTrue(candidate["eligible"])
        self.assertNotIn("visualization", candidate)
        proposal = copy.deepcopy(self.plan)
        proposal["stops"][0].update(candidate["candidate"])
        applied = self.request("/api/scenario", proposal)
        self.assertEqual(applied["stops"][0]["x"], 145)
        exported = self.request("/api/export")["state"]
        self.assertEqual(exported["stops"][0]["road_id"], "b")
        self.assertEqual(exported["stop_selection"]["candidates"][0]["baseline"]["x"], 20)
        self.assertEqual(exported["tick"], 0)

    def test_live_inspection_invokes_renderer_without_native_commands(self):
        renderer, client = InspectionRenderer(), FakeClient()
        self.service.visualizer, self.service.client = renderer, client
        state = self.inspect()
        self.assertEqual(len(renderer.inspections), 1)
        self.assertEqual(state["stop_selection"]["candidates"][0]["visualization"]["sidewalk_distance_m"], 4)
        self.assertFalse(client.commands)
        self.assertEqual(client.current_tick, 0)
        self.request("/api/scenario", self.plan)
        self.assertEqual(renderer.selections, [None])
        self.assertFalse(client.commands)

    def test_invalid_and_cross_origin_inspections_do_not_change_candidates(self):
        self.inspect()
        for body in ({"stop_id": "missing", "x": 0, "y": 0},
                     {"stop_id": "first", "x": "nan", "y": 0},
                     {"stop_id": "first", "x": 0, "y": 0, "road_id": "absent"}):
            with self.subTest(body=body), self.assertRaises(HTTPError) as caught:
                self.request("/api/stop_site", body)
            self.assertEqual(caught.exception.code, 400)
        with self.assertRaises(HTTPError) as caught:
            self.request("/api/stop_site", {"stop_id": "first", "x": 0, "y": 0},
                         origin="https://unrelated.invalid")
        self.assertEqual(caught.exception.code, 403)
        self.assertEqual(len(self.service.stop_candidates), 1)
        self.assertEqual(self.service.stops[0]["x"], 20)

    def test_candidates_are_bounded_and_inspection_locks_after_deployment(self):
        for x in range(110, 180, 10):
            state = self.inspect(x)
        self.assertEqual(len(state["stop_selection"]["candidates"]), 6)
        self.assertEqual(state["stop_selection"]["candidates"][0]["candidate"]["x"], 120)
        self.request("/api/deploy", {"taxi_count": 0})
        with self.assertRaises(HTTPError) as caught:
            self.inspect()
        self.assertEqual(caught.exception.code, 400)
        self.assertEqual(len(self.service.stop_candidates), 6)


if __name__ == "__main__":
    unittest.main()
