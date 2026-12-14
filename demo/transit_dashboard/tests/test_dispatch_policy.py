"""Current-position nearest dispatch, FIFO priorities and fleet isolation."""
import unittest
from unittest.mock import Mock

from demo.transit_dashboard.tests.test_annual_service import annual_service
from demo.transit_dashboard.tests.test_transit import FakeClient


class NearestOwnedTaxiDispatchTests(unittest.TestCase):
    def service(self, count=2):
        service = annual_service()
        service.client, service.mode = FakeClient(), "live"
        service.deploy(count)
        ids = service.microtransit_metrics.taxi_ids
        service.client.query_available_taxis = Mock(return_value={"data": [
            {"taxiId": identifier, "zoneId": 2} for identifier in ids]})
        return service, ids

    def requests(self, service, requests):
        service.client.pending = [dict(request) for request in requests]
        service._request_modes = {request["requestId"]: request.get("mode", "taxi") for request in requests}

    def positions(self, service, distances):
        origin = service.stops[0]
        return [{"vehicleId": identifier, "x": origin["x"] + distance, "y": origin["y"]}
                for identifier, distance in distances]

    def test_nearest_taxi_beats_first_and_same_zone_available_taxi(self):
        service, ids = self.service()
        self.requests(service, [{"requestId": 8, "originZoneId": 1, "currentWaitingTime": 10, "passengerCount": 6}])
        service.client.query_available_taxis.return_value = {"data": [
            {"taxiId": ids[0], "zoneId": 1}, {"taxiId": ids[1], "zoneId": 2}]}
        service.client.query_vehicle = Mock(return_value={"data": self.positions(service, [(ids[0], 10000), (ids[1], 50)])})
        service.dispatch(return_state=False)
        self.assertEqual(service.client.dispatches, [(ids[1], 8, {"origin_zone_id": 1})])
        service.client.query_vehicle.assert_called_once_with(ids, transform_coords=True)
        self.assertEqual(service.dispatch_policy, "oldest_request_nearest_available")

    def test_oldest_wait_first_then_request_id_and_capacity_filter(self):
        service, ids = self.service(3)
        self.requests(service, [
            {"requestId": 3, "originZoneId": 1, "currentWaitingTime": 10},
            {"requestId": 9, "originZoneId": 1, "currentWaitingTime": 100},
            {"requestId": 7, "originZoneId": 1, "currentWaitingTime": 100},
            {"requestId": 1, "originZoneId": 1, "currentWaitingTime": 200, "mode": "bus"},
            {"requestId": 20, "originZoneId": 1, "currentWaitingTime": 500, "passengerCount": 7},
        ])
        service.client.query_vehicle = Mock(return_value={"data": self.positions(service, list(zip(ids, [1, 2, 3])))})
        service.dispatch(return_state=False)
        self.assertEqual([(taxi, request) for taxi, request, _ in service.client.dispatches], list(zip(ids, [7, 9, 3])))
        self.assertEqual({request["requestId"] for request in service.client.pending}, {1, 20})

    def test_distance_tie_uses_taxi_id_not_available_list_order(self):
        service, ids = self.service()
        self.requests(service, [{"requestId": 1, "originZoneId": 1, "currentWaitingTime": 10}])
        service.client.query_available_taxis.return_value["data"].reverse()
        service.client.query_vehicle = Mock(return_value={"data": self.positions(service, [(ids[0], -20), (ids[1], 20)])})
        service.dispatch(return_state=False)
        self.assertEqual(service.client.dispatches[0][0], ids[0])

    def test_same_tick_transformed_snapshot_is_reused(self):
        service, ids = self.service()
        self.requests(service, [{"requestId": 1, "originZoneId": 1, "currentWaitingTime": 10}])
        cached = self.positions(service, [(ids[0], 100), (ids[1], 10)])
        service._latest["taxis"] = {"taxis": [{**row, "taxiId": row["vehicleId"]} for row in cached]}
        service.client.query_vehicle = Mock(side_effect=AssertionError("same-tick cache should be used"))
        service.dispatch(return_state=False)
        service.client.query_vehicle.assert_not_called()
        self.assertEqual(service.client.dispatches[0][0], ids[1])

    def test_stale_snapshot_forces_fresh_positions_at_native_tick(self):
        service, ids = self.service()
        self.requests(service, [{"requestId": 1, "originZoneId": 1, "currentWaitingTime": 10}])
        cached = self.positions(service, [(ids[0], 1), (ids[1], 1000)])
        service._latest["taxis"] = {"taxis": [{**row, "taxiId": row["vehicleId"]} for row in cached]}
        service.client.current_tick = 5
        service.client.query_vehicle = Mock(return_value={"data": self.positions(service, [(ids[0], 1000), (ids[1], 1)])})
        service.dispatch(return_state=False)
        service.client.query_vehicle.assert_called_once_with(ids, transform_coords=True)
        self.assertEqual(service.client.dispatches[0][0], ids[1])

    def test_raw_snapshot_coordinates_are_not_assumed_projected(self):
        service, ids = self.service()
        self.requests(service, [{"requestId": 1, "originZoneId": 1, "currentWaitingTime": 10}])
        service._latest["taxis"] = {"taxis": [{"taxiId": identifier, "x": -86.8, "y": 33.5} for identifier in ids]}
        service.client.query_vehicle = Mock(return_value={"data": self.positions(service, [(ids[0], 100), (ids[1], 1)])})
        service.dispatch(return_state=False)
        service.client.query_vehicle.assert_called_once_with(ids, transform_coords=True)
        self.assertEqual(service.client.dispatches[0][0], ids[1])

    def test_missing_position_falls_back_with_explicit_warning(self):
        service, ids = self.service()
        self.requests(service, [{"requestId": 1, "originZoneId": 1, "currentWaitingTime": 10}])
        service.client.query_available_taxis.return_value = {"data": [
            {"taxiId": ids[0], "zoneId": 2}, {"taxiId": ids[1], "zoneId": 1}]}
        service.client.query_vehicle = Mock(return_value={"data": self.positions(service, [(ids[0], 1), (ids[1], float("nan"))])})
        service.dispatch(return_state=False)
        self.assertEqual(service.client.dispatches[0][0], ids[1])
        self.assertTrue(any("fell back to same-zone then taxi-ID" in message for message in service._warnings))

    def test_foreign_nearby_taxi_is_neither_queried_nor_dispatched(self):
        service, ids = self.service()
        self.requests(service, [{"requestId": 1, "originZoneId": 1, "currentWaitingTime": 10}])
        service.client.query_available_taxis.return_value["data"].insert(0, {"taxiId": 99, "zoneId": 1})
        service.client.query_vehicle = Mock(return_value={"data": self.positions(service, [(99, 0), (ids[0], 100), (ids[1], 10)])})
        service.dispatch(return_state=False)
        service.client.query_vehicle.assert_called_once_with(ids, transform_coords=True)
        self.assertEqual(service.client.dispatches[0][0], ids[1])

    def test_unknown_wait_is_last_and_query_failure_does_not_dispatch(self):
        service, ids = self.service()
        self.requests(service, [{"requestId": 1, "originZoneId": 1},
                                {"requestId": 2, "originZoneId": 1, "currentWaitingTime": 0}])
        service.client.query_vehicle = Mock(return_value={"data": self.positions(service, list(zip(ids, [1, 2])))})
        service.dispatch(return_state=False)
        self.assertEqual([request for _, request, _ in service.client.dispatches], [2, 1])
        self.assertTrue(any("waiting times were unavailable" in message for message in service._warnings))
        service, _ = self.service()
        self.requests(service, [{"requestId": 1, "originZoneId": 1, "currentWaitingTime": 10}])
        service.client.query_vehicle = Mock(return_value={"status": "error", "message": "native position query failed"})
        with self.assertRaises(RuntimeError):
            service.dispatch(return_state=False)
        self.assertEqual(service.client.dispatches, [])


if __name__ == "__main__":
    unittest.main()
