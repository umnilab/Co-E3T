import unittest

from demo.transit_dashboard.helpers.transit_performance import TransitPerformance


class PerformanceTests(unittest.TestCase):
    def test_nested_phases_do_not_double_count_total(self):
        times = iter([0., 1., 3., 4.])
        timer = TransitPerformance(clock=lambda: next(times))
        with timer.measure("advance"):
            with timer.measure("native_step"):
                pass
        timer.advanced(600)
        report = timer.snapshot()
        self.assertEqual(report["advance_wall_seconds"], 4)
        self.assertEqual(report["simulation_seconds_per_wall_second"], 150)
        self.assertEqual(report["phases"]["native_step"]["wall_seconds"], 2)
        report["phases"]["advance"]["wall_seconds"] = 999
        self.assertEqual(timer.snapshot()["advance_wall_seconds"], 4)

    def test_failures_are_recorded_and_propagated(self):
        times = iter([1., 3.])
        timer = TransitPerformance(clock=lambda: next(times))
        with self.assertRaisesRegex(ValueError, "native error"):
            with timer.measure("advance"):
                raise ValueError("native error")
        report = timer.snapshot()
        self.assertEqual(report["phases"]["advance"]["failures"], 1)
        self.assertEqual(report["simulation_seconds_per_wall_second"], 0)

    def test_no_advance_is_unavailable_not_zero_speed(self):
        self.assertIsNone(TransitPerformance().snapshot()["simulation_seconds_per_wall_second"])


if __name__ == "__main__":
    unittest.main()
