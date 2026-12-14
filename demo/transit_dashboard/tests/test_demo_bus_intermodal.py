"""Explicit bus-line request selection is optional and never silently dropped."""
import unittest
from unittest.mock import Mock
from demo.transit_dashboard.helpers.client import TransitDemoAPIsMixin


class Client(TransitDemoAPIsMixin):
    def __init__(self):
        self.send_receive_msg = Mock(return_value={"messageType": "addBusRequests", "status": "ok", "data": []})


class BusIntermodalTests(unittest.TestCase):
    def test_observed_blocks_preserve_source_identity_sparse_stops_and_evidence(self):
        client = Client()
        client.send_receive_msg.return_value = {"messageType": "addObservedBusRuns", "status": "ok", "data": [{"busId": 7}]}
        block = {"sourceVehicleId": "gps-2025-123", "passengerCapacity": 40,
                 "transformCoordinates": True, "maxInterpolationGapTicks": 450,
                 "runs": [{"sourceRunId": "2025-02-03:456", "routeName": "line-a", "sourceKind": "gps",
                           "stopZoneIds": [10, 30], "arrivalTicks": [100, 300], "departureTicks": [120, 300],
                           "trajectory": [[100, 4.0, 5.0], [300, 6.0, 8.0]]}]}
        result = client.add_observed_bus_runs(block)
        self.assertEqual(result["data"][0]["busId"], 7)
        payload = client.send_receive_msg.call_args.args[0]
        self.assertEqual(payload, {"messageType": "addObservedBusRuns", "data": [block]})
        block["runs"][0]["arrivalTicks"][0] = 999
        self.assertEqual(payload["data"][0]["runs"][0]["arrivalTicks"][0], 100)

    def test_observed_upload_rejects_invalid_envelopes_and_nonfinite_points_before_transport(self):
        for value in ([], None, "vehicle", [{}], {"sourceVehicleId": ""},
                      {"sourceVehicleId": "bus", "runs": [{"trajectory": [[1, float("nan"), 0]]}]}):
            client = Client()
            with self.assertRaises(ValueError):
                client.add_observed_bus_runs(value)
            client.send_receive_msg.assert_not_called()

    def test_legacy_request_keeps_payload_unchanged(self):
        client = Client()
        client.add_bus_requests(1, 2, 3, max_waiting_time=100)
        self.assertEqual(client.send_receive_msg.call_args.args[0]["data"], [
            {"originZoneId": 1, "destinationZoneId": 2, "passengerCount": 3, "maxWaitTicks": 100}])

    def test_explicit_line_is_broadcast_or_preserved_per_request(self):
        client = Client()
        client.add_bus_requests([1, 2], [3, 4], [2, 3], route_name="line-a")
        rows = client.send_receive_msg.call_args.args[0]["data"]
        self.assertEqual([row["routeName"] for row in rows], ["line-a", "line-a"])
        client.add_bus_requests([1, 2], 3, 1, route_name=["line-a", "line-b"])
        self.assertEqual([row["routeName"] for row in client.send_receive_msg.call_args.args[0]["data"]], ["line-a", "line-b"])

    def test_invalid_routes_fail_before_transport(self):
        for names in ("", "  ", 5, True, ["line-a"], ["line-a", ""]):
            client = Client()
            with self.assertRaises(ValueError):
                client.add_bus_requests([1, 2], 3, 1, route_name=names)
            client.send_receive_msg.assert_not_called()

    def test_exact_observed_run_binding_is_preserved_and_validated(self):
        client = Client()
        client.add_bus_requests([1, 2], [3, 4], 1, route_name="line-a", observed_run_id=["2025-02-18:run1", None])
        rows = client.send_receive_msg.call_args.args[0]["data"]
        self.assertEqual(rows[0]["observedRunId"], "2025-02-18:run1")
        self.assertNotIn("observedRunId", rows[1])
        for invalid in ("", 7, ["one"], ["one", ""]):
            client = Client()
            with self.assertRaises(ValueError):
                client.add_bus_requests([1, 2], 3, 1, observed_run_id=invalid)
            client.send_receive_msg.assert_not_called()


if __name__ == "__main__":
    unittest.main()
