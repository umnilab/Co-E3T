"""Zone creation must not retry a possibly applied native mutation."""

import unittest
from unittest.mock import Mock

from demo.transit_dashboard.helpers.client import TransitDemoAPIsMixin


class Client(TransitDemoAPIsMixin):
    def __init__(self):
        self.timeout = 30
        self.send_receive_msg = Mock(return_value={
            "messageType": "addZone", "status": "ok",
            "data": [{"zoneId": 1, "status": "ok"}],
        })


class ZoneCreationTests(unittest.TestCase):
    def setUp(self):
        self.client = Client()

    def test_default_sends_once_with_long_timeout_and_returns_original_response(self):
        response = self.client.add_zone(1, 2, 100, 0, transform_coord=True)
        self.assertIs(response, self.client.send_receive_msg.return_value)
        self.client.send_receive_msg.assert_called_once_with({
            "messageType": "addZone", "data": [{
                "x": 1, "y": 2, "z": 0.0, "capacity": 100,
                "zoneType": 0, "transformCoordinates": True,
            }],
        }, ignore_heartbeats=True, max_attempts=1, timeout=300.0, return_errors=True)
        self.assertEqual(self.client.timeout, 30)

    def test_timeout_override_is_per_operation_and_partial_batch_is_preserved(self):
        response = {"messageType": "addZone", "status": "partial", "data": [
            {"zoneId": 1, "status": "ok"}, {"status": "error"},
        ]}
        self.client.send_receive_msg.return_value = response
        self.assertIs(self.client.add_zone(
            [1, 3], [2, 4], [100, 100], [0, 0], timeout=450,
        ), response)
        self.assertEqual(self.client.send_receive_msg.call_args.kwargs["timeout"], 450.0)
        self.assertEqual(self.client.send_receive_msg.call_args.kwargs["max_attempts"], 1)
        self.assertEqual(self.client.timeout, 30)

    def test_invalid_timeout_does_not_send(self):
        for timeout in (0, -1, float("nan"), float("inf"), -float("inf"),
                        True, False, None, "invalid", object()):
            with self.subTest(timeout=timeout):
                with self.assertRaisesRegex(ValueError, "addZone timeout.*finite and positive"):
                    self.client.add_zone(1, 2, 100, 0, timeout=timeout)
        self.client.send_receive_msg.assert_not_called()

    def test_timeout_reports_uncertain_mutation_without_resending(self):
        original = TimeoutError("no native reply")
        self.client.send_receive_msg.side_effect = original
        with self.assertRaises(TimeoutError) as raised:
            self.client.add_zone(1, 2, 100, 0)
        text = str(raised.exception)
        for phrase in ("addZone", "300 seconds", "outcome is unknown", "may already have applied",
                       "not retried", "fresh simulator"):
            self.assertIn(phrase, text)
        self.assertIs(raised.exception.__cause__, original)
        self.client.send_receive_msg.assert_called_once()
        self.assertEqual(self.client.send_receive_msg.call_args.kwargs["max_attempts"], 1)
        self.assertEqual(self.client.timeout, 30)

    def test_native_rejection_reports_operation_and_reason_without_retry(self):
        for message_type in ("addZone", "error"):
            with self.subTest(message_type=message_type):
                self.client.send_receive_msg.reset_mock()
                self.client.send_receive_msg.return_value = {
                    "messageType": message_type, "status": "error",
                    "message": "projection unavailable",
                }
                with self.assertRaisesRegex(RuntimeError, "rejected addZone.*projection unavailable"):
                    self.client.add_zone(1, 2, 100, 0)
                self.client.send_receive_msg.assert_called_once()

    def test_stale_response_reports_expected_and_received_operations(self):
        self.client.send_receive_msg.return_value = {"messageType": "addTaxi", "status": "ok"}
        with self.assertRaisesRegex(RuntimeError, "expected addZone response, received 'addTaxi'.*fresh simulator"):
            self.client.add_zone(1, 2, 100, 0)
        self.client.send_receive_msg.assert_called_once()

    def test_malformed_response_is_operation_specific(self):
        for response in (None, [], {}, {"messageType": "addZone"}):
            with self.subTest(response=response):
                self.client.send_receive_msg.return_value = response
                with self.assertRaisesRegex(RuntimeError, "addZone"):
                    self.client.add_zone(1, 2, 100, 0)

    def test_transport_failure_preserves_cause_and_reports_uncertain_mutation(self):
        original = RuntimeError("connection closed")
        self.client.send_receive_msg.side_effect = original
        with self.assertRaises(RuntimeError) as raised:
            self.client.add_zone(1, 2, 100, 0)
        self.assertIs(raised.exception.__cause__, original)
        for phrase in ("addZone", "connection closed", "outcome is unknown",
                       "may already have applied", "not retried", "fresh simulator"):
            self.assertIn(phrase, str(raised.exception))
        self.client.send_receive_msg.assert_called_once()


if __name__ == "__main__":
    unittest.main()
