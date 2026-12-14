"""Stop selection checks preserve geometry, route direction and native time."""
import math
import types
import unittest

from demo.transit_dashboard.helpers.transit_sites import assess_stop_site
from demo.transit_dashboard.helpers.transit_cosim import TransitMirror, ScenicTransitDriver
from demo.transit_cosim.tests.test_transit_cosim import Client, World, Helpers, CARLA, Vector, Transform


class StopSiteTests(unittest.TestCase):
    def setUp(self):
        self.roads = [
            {"id": "a", "shape": [[0, 0], [100, 0]], "next": ["b"], "stop_eligible": True},
            {"id": "b", "shape": [[100, 0], [100, 100]], "next": ["c"], "stop_eligible": True},
            {"id": "c", "shape": [[100, 100], [0, 0]], "next": ["a"], "stop_eligible": True},
            {"id": "island", "shape": [[200, 0], [200, 100]], "next": ["island"], "stop_eligible": False}]
        self.stops = [{"id": "s1", "name": "Current", "x": 10, "y": 0, "road_id": "a"},
                      {"id": "s2", "x": 100, "y": 50, "road_id": "b"}]
        self.lines = [{"id": "line", "stops": ["s1", "s2"]}]

    def assess(self, **kwargs):
        return assess_stop_site(self.roads, self.stops, self.lines, stop_id="s1", closed_routes=True, **kwargs)

    def test_snaps_to_segment_and_preserves_baseline(self):
        site = self.assess(x=40, y=5)
        self.assertEqual(site["candidate"], {"x": 40, "y": 0, "road_id": "a"})
        self.assertEqual(site["baseline"], {"x": 10, "y": 0, "road_id": "a"})
        self.assertEqual(site["metrics"]["road_snap_m"], 5)
        self.assertEqual(site["metrics"]["road_end_distance_m"], 40)
        self.assertEqual(site["metrics"]["relocation_m"], 30)
        self.assertEqual(site["baseline_metrics"]["road_end_distance_m"], 10)
        self.assertAlmostEqual(site["baseline_metrics"]["nearest_stop_m"], math.hypot(90, 50))
        self.assertTrue(site["eligible"])
        self.assertEqual(len(site["route_connections"]), 2)
        self.assertEqual(self.stops[0]["x"], 10)

    def test_explicit_disconnected_road_cannot_be_used(self):
        site = self.assess(x=200, y=50, road_id="island")
        self.assertFalse(site["eligible"])
        self.assertEqual([check["status"] for check in site["checks"]], ["fail", "fail"])
        self.assertFalse(any(item["reachable"] for item in site["route_connections"]))

    def test_return_leg_checked_and_direction_matters(self):
        self.roads[1]["next"] = []
        site = self.assess(x=40, y=0)
        self.assertEqual([item["reachable"] for item in site["route_connections"]], [False, True])
        self.assertFalse(site["eligible"])

    def test_directional_line_does_not_require_a_return_leg(self):
        self.roads[1]["next"] = []
        site = assess_stop_site(self.roads, self.stops, self.lines, stop_id="s1", x=40, y=0)
        self.assertEqual(len(site["route_connections"]), 1)
        self.assertEqual(site["route_connections"][0]["direction"], "departure")
        self.assertTrue(site["eligible"])

    def test_schematic_leaves_connectivity_unknown(self):
        for road in self.roads:
            road.pop("next")
        site = self.assess(x=40, y=0)
        self.assertEqual(site["checks"][1]["status"], "unknown")
        self.assertTrue(all(item["reachable"] is None for item in site["route_connections"]))

    def test_bad_input_is_rejected(self):
        for x in (True, "bad", math.nan, math.inf):
            with self.subTest(x=x), self.assertRaisesRegex(ValueError, "finite coordinate"):
                self.assess(x=x, y=0)
        with self.assertRaisesRegex(ValueError, "Unknown candidate road"):
            self.assess(x=0, y=0, road_id="missing")


class StopSiteRenderingTests(unittest.TestCase):
    def setUp(self):
        self.client, self.world = Client(), World()
        self.carla = types.SimpleNamespace(**vars(CARLA))
        self.carla.LaneType = types.SimpleNamespace(Driving=0, Sidewalk=1)
        self.carla.Color = lambda *args: args
        self.draws = []
        self.world.debug = types.SimpleNamespace(
            draw_point=lambda *args, **kwargs: self.draws.append(("point", args, kwargs)),
            draw_line=lambda *args, **kwargs: self.draws.append(("line", args, kwargs)))
        def waypoint(location, **kwargs):
            if kwargs["lane_type"] == 1:
                return types.SimpleNamespace(transform=Transform(Vector(location.x, location.y + 4, 0)))
            return types.SimpleNamespace(transform=Transform(Vector(location.x, location.y, 0)),
                                         lane_width=3.5, is_junction=False)
        self.world.get_waypoint = waypoint
        self.mirror = TransitMirror(self.client, self.world, carla_module=self.carla, helpers=Helpers)
        self.addCleanup(self.mirror.close)
        self.mirror.enable_camera()
        self.site = {"stop_id": "s1", "candidate": {"x": 40, "y": -10, "road_id": "a"},
                     "baseline": {"x": 10, "y": -10, "road_id": "a"}}

    def test_inspection_renders_geometry_without_advancing_native_clock(self):
        evidence = self.mirror.inspect_stop_site(self.site)
        self.assertEqual(evidence["sidewalk_distance_m"], 4)
        self.assertEqual(evidence["lane_width_m"], 3.5)
        self.assertFalse(evidence["is_junction"])
        self.assertEqual((self.client.current_tick, self.world.ticks), (0, 1))
        self.assertEqual(len(self.draws), 5)
        self.assertTrue(all(draw[2]["life_time"] == -1 for draw in self.draws))
        camera = self.mirror.sensor_panel.camera_actor
        self.assertEqual((camera.get_transform().location.x, camera.get_transform().location.y), (25, 10))
        self.assertEqual(self.mirror.state()["stop_site"]["candidate"], self.site["candidate"])
        self.assertEqual(self.mirror.state()["inspection_render_frames"], 1)
        self.assertFalse(self.client.queries)

    def test_selecting_overview_exits_inspection_and_restores_route_camera(self):
        self.mirror.on_snapshot({"stops": [{"x": 100, "y": -100}, {"x": 200, "y": -100}]})
        self.mirror.inspect_stop_site(self.site)
        self.mirror.select_vehicle(None)
        self.assertIsNone(self.mirror.state()["stop_site"])
        camera = self.mirror.sensor_panel.camera_actor
        self.assertEqual(camera.get_transform().location.x, 150)
        self.assertEqual(self.world.get_spectator().get_transform().location.x, 150)
        self.assertEqual((self.client.current_tick, self.world.ticks), (0, 1))

    def test_missing_sidewalk_is_unknown_and_old_frames_are_not_relabelled(self):
        self.world.get_waypoint = lambda *args, **kwargs: None
        self.mirror.sensor_panel.latest_camera_snapshot = types.SimpleNamespace(frame=0)
        evidence = self.mirror.inspect_stop_site(self.site)
        self.assertIsNone(evidence["sidewalk_distance_m"])
        self.assertIsNone(evidence["lane_width_m"])
        self.assertIsNone(evidence["is_junction"])
        preview = self.mirror.camera_preview()
        self.assertIsNone(preview["frame"])
        self.assertNotIn("image", preview)


if __name__ == "__main__":
    unittest.main()
