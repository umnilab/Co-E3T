"""An access dropoff is not another passenger reaching the final destination."""
from types import SimpleNamespace
import unittest

from demo.transit_dashboard.experiment import passenger_progress


class PassengerProgressTests(unittest.TestCase):
    def test_transfer_legs_do_not_inflate_progress(self):
        service = SimpleNamespace(
            _microtransit_report={"available": True, "served_passengers": 6},
            _journey_report={"available": True, "served_passengers": 2})
        self.assertEqual(passenger_progress(service),
                         {"served_passengers": 2, "taxi_leg_passengers": 6})

    def test_preview_does_not_substitute_leg_outcomes(self):
        service = SimpleNamespace(
            _microtransit_report={"served_passengers": 6},
            _journey_report={"available": False, "served_passengers": None})
        self.assertIsNone(passenger_progress(service)["served_passengers"])

    def test_legacy_single_leg_and_startup(self):
        service = SimpleNamespace(
            _microtransit_report={"served_passengers": 3}, _journey_report=None)
        self.assertEqual(passenger_progress(service)["served_passengers"], 3)
        service._microtransit_report = None
        self.assertEqual(passenger_progress(service),
                         {"served_passengers": None, "taxi_leg_passengers": None})


if __name__ == "__main__":
    unittest.main()
