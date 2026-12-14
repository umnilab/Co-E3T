import copy
import gzip
import json
from pathlib import Path
import tempfile
import unittest

from demo.transit_dashboard.matching_routes import NativeRouteCollector
from models.query_APIs.query_routing import QueryRoutingMixin


class FakeClient:
    def __init__(self):
        self.tick, self.calls, self.closed = 0, [], False
        self.fail_distance = self.advance = False

    def query_tick(self):
        return self.tick

    def query_route_between_roads(self, origins, destinations, **kwargs):
        self.calls.append((origins, destinations, kwargs))
        if self.advance:
            self.tick += 1
        rows = []
        for origin, destination in zip(origins, destinations):
            if destination == "missing":
                rows.append({"status": "error", "originRoadId": origin})
            else:
                rows.append({"segmentIds": [origin, "connector", destination], "roadDistance": 20.,
                             "connectorDistance": 3., "distance": 99. if self.fail_distance else 23.,
                             "travelTime": 4., "roadTravelTime": 3., "connectorTravelTime": 1.})
        return {"messageType": "routesBwRoads", "tick": self.tick, "data": rows}

    def query_routing_topology(self, offset, **kwargs):
        assert kwargs["compact"] is False and kwargs["include_center"] is False
        return {"offset": offset, "count": 2, "total": 2, "topologyVersion": 9,
                "data": [{"roadId": "a", "downstreamRoadId": ["b"], "length": 10.},
                         {"roadId": "b", "downstreamRoadId": [], "length": 11.}]}

    _static_topology_records = QueryRoutingMixin._static_topology_records

    def close(self):
        self.closed = True


class NativeRouteCollectorTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.context = {"preview": False, "native_runtime": {"image": "native-image", "verified": True},
                        "source_hashes": {"network": "network-hash", "runtime_config": "runtime-hash"}}
        self.collector = NativeRouteCollector(self.context, self.temp.name)
        self.client = FakeClient()
        self.collector.client, self.collector.start_tick = self.client, 0
        self.collector.session = {"start_tick": 0}

    @staticmethod
    def request(identifier="one", destination="b", x=1):
        return {"id": identifier, "origin": {"road_id": "a", "x": x, "y": 2},
                "destination": {"road_id": destination, "x": 3, "y": 4}}

    def test_aliases_deduplicate_native_road_queries_and_retain_inputs(self):
        actual = self.collector.query_pairs([self.request(), self.request("alias", x=100)])
        self.assertEqual(len(self.client.calls), 1)
        self.assertEqual(self.client.calls[0], (["a"], ["b"], {"access_category": "taxi"}))
        self.assertEqual(actual["one"]["distance"], 23)
        self.assertEqual(actual["alias"]["input"]["origin"]["x"], 100)
        self.assertEqual(actual["one"]["cache_key"], actual["alias"]["cache_key"])
        with gzip.open(Path(self.temp.name) / actual["one"]["raw_batch_file"], "rt") as stream:
            raw = json.load(stream)
        self.assertEqual(raw["raw_response"]["data"][0]["segmentIds"], ["a", "connector", "b"])
        self.collector.query_pairs([self.request()])
        self.assertEqual(len(self.client.calls), 1)

    def test_resume_hash_and_id_collision_checks(self):
        self.collector.query_pairs([self.request()])
        self.collector.close()
        self.assertTrue(self.client.closed)
        resumed = NativeRouteCollector(self.context, self.temp.name, resume=True)
        actual = resumed.query_pairs([self.request()])  # Entirely cached; no native session needed.
        self.assertEqual(actual["one"]["native_tick"], 0)
        with self.assertRaisesRegex(ValueError, "reused"):
            resumed.query_pairs([self.request(x=100)])
        context = copy.deepcopy(self.context)
        context["source_hashes"]["network"] = "changed"
        with self.assertRaisesRegex(ValueError, "identity differs"):
            NativeRouteCollector(context, self.temp.name, resume=True)

    def test_explicit_unreachable_route_is_cached_not_fabricated(self):
        actual = self.collector.query_pairs([self.request(destination="missing")])["one"]
        self.assertEqual(actual["status"], "unreachable")
        self.assertIsNone(actual["distance"])
        self.assertEqual(actual["segmentIds"], [])

    def test_malformed_distance_and_advancing_native_time_are_rejected(self):
        self.client.fail_distance = True
        with self.assertRaisesRegex(RuntimeError, "does not reconcile"):
            self.collector.query_pairs([self.request()])
        self.assertFalse(list(Path(self.temp.name).glob("batch-*")))
        self.client.fail_distance, self.client.advance = False, True
        with self.assertRaisesRegex(RuntimeError, "time advanced"):
            self.collector.query_pairs([self.request()])

    def test_native_topology_is_persisted_with_full_native_lengths(self):
        snapshot = self.collector.snapshot_topology()
        self.assertEqual(snapshot["metadata"]["network_sha256"], "network-hash")
        self.assertEqual(snapshot["records"][0], {"segmentId": "a", "downstreamIds": ["b"], "length": 10.})
        graph = self.collector.routing_graph()
        self.assertEqual(graph.edges["a", "b"]["distance"], 10.)
        self.assertEqual(graph.nodes["b"]["length"], 11.)
        resumed = NativeRouteCollector(self.context, self.temp.name, resume=True)
        self.assertEqual(resumed.snapshot_topology(), snapshot)

    def test_corrupted_compressed_cache_is_rejected(self):
        row = self.collector.query_pairs([self.request()])["one"]
        path = Path(self.temp.name) / row["raw_batch_file"]
        with path.open("ab") as stream:
            stream.write(b"corruption")
        with self.assertRaises((ValueError, OSError, EOFError)):
            NativeRouteCollector(self.context, self.temp.name, resume=True)


if __name__ == "__main__":
    unittest.main()
