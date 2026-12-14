import json
from pathlib import Path
import unittest

from demo.transit_dashboard.native_microtransit.parking_patch import (
    patch_idle_parking, extend_parking_probe, PROBE_MARKER,
)


class ParkingPatchContracts(unittest.TestCase):
    def test_dashboard_explicitly_holds_idle_taxis_and_keeps_native_charging(self):
        config = json.loads((Path(__file__).parents[1] / "config.json").read_text())
        self.assertIs(config["dispatching_controlled_by_control_apis"], True)
        self.assertIs(config["repositioning_controlled_by_control_apis"], True)
        self.assertIs(config["charging_controlled_by_control_apis"], False)

    def test_source_transform_rejects_unknown_or_double_patched_native_layout(self):
        with self.assertRaisesRegex(RuntimeError, "unverified parking patch"):
            patch_idle_parking({"taxi": "unknown native source", "query": ""})

    def test_probe_extension_requires_known_anchors_and_tests_real_road_phases(self):
        probe = ('    static void verifyIdleLane(Unsafe unsafe) throws Exception {\n}\n'
                 '        verifyIdleLane(unsafe);\n'
                 'check(Integer.valueOf(1).equals(capabilities.get("taxiExternalIdleLaneVersion")), "idle lane capability");')
        result = extend_parking_probe(probe)
        self.assertIn(PROBE_MARKER, result)
        self.assertIn("road.stepPart1(); road.stepPart2();", result)
        self.assertIn("idle.getTotalConsume() == 0", result)
        self.assertIn("unfinished relocation/charging return preserved", result)
        with self.assertRaisesRegex(RuntimeError, "unverified parking patch"):
            extend_parking_probe(result)


if __name__ == "__main__":
    unittest.main()
