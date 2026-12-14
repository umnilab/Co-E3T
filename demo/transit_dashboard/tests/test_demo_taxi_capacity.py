import unittest
from unittest.mock import Mock

from demo.transit_dashboard.helpers.client import TransitDemoAPIsMixin


class TaxiCapacityTests(unittest.TestCase):
    def setUp(self):
        self.client = TransitDemoAPIsMixin()
        self.client.send_receive_msg = Mock(side_effect=lambda message, **kwargs: {
            "messageType": message["messageType"], "status": "ok", "data": []})

    def test_capacity_is_optional_or_batched(self):
        self.client.add_taxi(1, 2)
        self.assertNotIn("passengerCapacity", self.client.send_receive_msg.call_args.args[0]["data"][0])
        self.client.add_taxi([1, 2], 1, passenger_capacity=[4, 6])
        self.assertEqual([r["passengerCapacity"] for r in self.client.send_receive_msg.call_args.args[0]["data"]], [4, 6])

    def test_invalid_capacity_never_sends_creation(self):
        for value in (0, 101, True, 6.5, "6", [6]):
            with self.subTest(value=value), self.assertRaises(ValueError):
                self.client.add_taxi([1, 2], 1, passenger_capacity=value)
        self.client.send_receive_msg.assert_not_called()

    def test_reactive_retirement_is_creation_only_opt_in(self):
        self.client.add_taxi(1, 1)
        self.assertNotIn("retireAfterService", self.client.send_receive_msg.call_args.args[0]["data"][0])
        self.client.add_taxi([1, 2], 1, passenger_capacity=6, retire_after_service=[True, False])
        rows = self.client.send_receive_msg.call_args.args[0]["data"]
        self.assertIs(rows[0]["retireAfterService"], True)
        self.assertNotIn("retireAfterService", rows[1])
        self.client.send_receive_msg.reset_mock()
        for value in (1, "true", None, [True]):
            with self.subTest(value=value), self.assertRaises(ValueError):
                self.client.add_taxi([1, 2], 1, retire_after_service=value)
        self.client.send_receive_msg.assert_not_called()

    def test_explicit_retirement_requests_only_native_idle_transition(self):
        self.client.retire_taxi([3, 7])
        self.assertEqual(self.client.send_receive_msg.call_args.args[0],
                         {"messageType": "retireTaxi", "data": [3, 7]})
        for value in (True, "7", 7.5):
            with self.assertRaises(ValueError):
                self.client.retire_taxi(value)


if __name__ == "__main__":
    unittest.main()
