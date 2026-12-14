"""Display cells partition a bounded map without changing native demand zones."""
import json
import math
from types import SimpleNamespace
import threading
import unittest
from unittest.mock import patch
from urllib.request import urlopen

from demo.transit_dashboard.server import make_server
from demo.transit_dashboard.helpers import transit_voronoi as voronoi


def centers(points):
    return [{"id": str(index), "kind": "paratransit", "x": x, "y": y}
            for index, (x, y) in enumerate(points)]


def area(polygon):
    return abs(sum(a[0] * b[1] - b[0] * a[1] for a, b in zip(polygon, polygon[1:]))) / 2


class ServiceZoneGeometryTests(unittest.TestCase):
    def assert_partition(self, points, bounds=(0, 0, 10, 10)):
        result = voronoi.build_service_zones(centers(points), bounds)
        self.assertEqual(len(result["cells"]), len(set(points)))
        self.assertAlmostEqual(sum(area(cell["polygon"]) for cell in result["cells"]),
                               (bounds[2] - bounds[0]) * (bounds[3] - bounds[1]), places=6)
        for cell in result["cells"]:
            self.assertEqual(cell["polygon"][0], cell["polygon"][-1])
            self.assertGreater(area(cell["polygon"]), 0)
            for x, y in cell["polygon"]:
                self.assertTrue(math.isfinite(x) and math.isfinite(y))
                self.assertGreaterEqual(x + 1e-7, bounds[0])
                self.assertLessEqual(x - 1e-7, bounds[2])
                self.assertGreaterEqual(y + 1e-7, bounds[1])
                self.assertLessEqual(y - 1e-7, bounds[3])
                owner_distance = (x - cell["center"][0]) ** 2 + (y - cell["center"][1]) ** 2
                self.assertLessEqual(owner_distance, min((x - a) ** 2 + (y - b) ** 2 for a, b in points) + 1e-6)
        return result

    def test_single_two_collinear_and_duplicate_centers(self):
        for points in ([(5, 5)], [(2, 5), (8, 5)], [(1, 5), (3, 5), (7, 5), (9, 5)],
                       [(2, 2), (2, 2), (8, 2), (5, 8)]):
            with self.subTest(points=points):
                result = self.assert_partition(points)
                self.assertEqual(sum(len(cell["source_ids"]) for cell in result["cells"]), len(points))
        duplicate = voronoi.build_service_zones(centers([(2, 2), (2, 2)]), (0, 0, 10, 10))
        self.assertEqual(duplicate["duplicate_center_count"], 1)
        self.assertEqual(duplicate["cells"][0]["source_ids"], ["0", "1"])

    def test_spatial_cells_are_bounded_and_nearest_center_everywhere(self):
        points = [(1, 1), (2, 8), (5, 5), (8, 2), (9, 9), (6, 9), (1, 5)]
        self.assertEqual(self.assert_partition(points)["construction"], "voronoi_neighbors")
        # Translation does not change catchment areas or require geographic degrees.
        shifted = [(x + 500000, y + 3600000) for x, y in points]
        self.assert_partition(shifted, (500000, 3600000, 500010, 3600010))

    def test_only_finite_microtransit_centers_participate(self):
        stops = centers([(3, 3)]) + [{"id": "bus", "x": 9, "y": 9},
            {"id": "bad", "kind": "paratransit", "x": float("nan"), "y": 2}]
        result = voronoi.build_service_zones(stops, (0, 0, 10, 10))
        self.assertEqual(result["source_center_count"], 2)
        self.assertEqual(result["excluded_invalid_centers"], 1)
        self.assertEqual(result["unique_center_count"], 1)
        self.assertIn("not road-travel", result["description"])
        empty = voronoi.build_service_zones(stops[1:2])
        self.assertEqual(empty["cells"], [])
        self.assertIsNone(empty["bounds"])
        json.dumps(result, allow_nan=False)

    def test_invalid_bounds_are_rejected_and_point_extent_is_nonzero(self):
        for bounds in ((0, 0, 0, 1), (0, 0, 1, float("inf")), (0, 1)):
            with self.assertRaises(ValueError):
                voronoi.build_service_zones(centers([(0, 0)]), bounds)
        self.assertGreater(area(voronoi.build_service_zones(centers([(0, 0)]))["cells"][0]["polygon"]), 0)

    def test_serialized_cache_reuses_geometry_and_invalidates_changed_centers(self):
        cache = voronoi.ServiceZoneCache()
        roads = [{"shape": [[0, 0], [10, 10]]}]
        stops = centers([(2, 5), (8, 5)])
        with patch.object(voronoi, "_build", wraps=voronoi._build) as build:
            original = cache.response(stops, roads)
            self.assertIs(cache.response([dict(stop, waiting=20) for stop in stops], roads), original)
            self.assertEqual(build.call_count, 1)
            stops[0]["x"] = 1
            changed = cache.response(stops, roads)
            self.assertNotEqual(changed, original)
            self.assertEqual(build.call_count, 2)
        self.assertEqual(json.loads(changed)["bounds_basis"], "network_extent")

    def test_endpoint_reads_current_centers_without_native_calls(self):
        service = SimpleNamespace(stops=centers([(2, 5), (8, 5)]), roads=[{"shape": [[0, 0], [10, 10]]}])
        server = make_server(service, port=0)
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            endpoint = f"http://127.0.0.1:{server.server_port}/api/service_zones"
            with urlopen(endpoint, timeout=5) as response:
                first = json.load(response)
            service.stops = centers([(5, 5)])
            with urlopen(endpoint, timeout=5) as response:
                second = json.load(response)
            self.assertEqual(first["unique_center_count"], 2)
            self.assertEqual(second["unique_center_count"], 1)
            self.assertNotEqual(first["geometry_sha256"], second["geometry_sha256"])
        finally:
            server.shutdown()
            server.server_close()
            worker.join(timeout=5)
