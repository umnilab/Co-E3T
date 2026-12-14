"""Reject altered raw/canonical evidence and incorrect independently chosen minima."""
import copy
import unittest

from demo.transit_dashboard.verify_matching_evidence import (
    _digest, _independent_matching, _pair, _verify_batch, _verify_topology,
)


def native_batch():
    parameters = {"originRoadId": "o", "destinationRoadId": "d", "accessCategory": "taxi"}
    raw = {"segmentIds": ["o", ":c", "d"], "distance": 1000, "roadDistance": 950, "connectorDistance": 50}
    key = _digest({"method": "routesBwRoads", "parameters": parameters})
    row = {"cache_key": key, "query_method": "routesBwRoads", "query_parameters": parameters,
           "native_tick": 0, "raw_batch_file": "batch-000000.json.gz", "raw_response_index": 0,
           "status": "ok", "native_origin_road_id": "o", "native_destination_road_id": "d", **raw}
    return {"identity_sha256": "identity", "native_tick": 0,
            "query": {"messageType": "routesBwRoads", "data": [parameters]},
            "raw_response": {"messageType": "routesBwRoads", "data": [raw]}, "records": [row]}


def matching_fixture():
    pairs = [{"line_id": "L", "board_index": i, "alight_index": i + 1,
              "board_road_id": f"b{i}", "alight_road_id": f"a{i}", "bus_distance_m": 400}
             for i in (0, 1)]
    trip = {"id": "request1", "source_row": 17, "trip_date": "2022-07-11", "passengers": 3,
            "origin_id": "origin", "destination_id": "destination", "origin_road_id": "o", "destination_road_id": "d"}
    inputs = {"bus_pairs": pairs, "trips": [trip]}
    records = {_pair("o", "d"): {"distance": 1000}, _pair("o", "b0"): {"distance": 100},
               _pair("a0", "d"): {"distance": 100}, _pair("o", "b1"): {"distance": 150},
               _pair("a1", "d"): {"distance": 100}}
    table = {"alpha_max": .75, "detour_max": 1.5, "records": records}
    lower = {"access": {"o": {"b0": 50, "b1": 50}}, "egress": {"d": {"a0": 50, "a1": 50}}}
    chosen = {**pairs[0], "access_m": 100, "egress_m": 100, "feeder_m": 200, "total_path_m": 600}
    row = {**trip, "direct_m": 1000, "selected_microtransit_m": 200, "mode": "connecting", "saved_m": 800, "selected": chosen}
    summary = {"requests": 1, "passengers": 3, "connecting_requests": 1, "connecting_passengers": 3,
               "direct_vehicle_miles": 1000 / 1609.344, "connecting_policy_vehicle_miles": 200 / 1609.344,
               "saved_vehicle_miles": 800 / 1609.344, "saved_fraction": .8}
    result = {"alpha": .75, "detour": 1.5, "matches": [row], "excluded_native_routes": [], "summary": summary}
    return inputs, table, lower, result


class RawEvidenceTests(unittest.TestCase):
    def verify(self, batch):
        return _verify_batch(batch, "batch-000000.json.gz", "identity", 0)

    def test_valid_native_record_matches_raw_response(self):
        self.assertEqual(len(self.verify(native_batch())), 1)

    def test_canonical_distance_tamper_is_rejected_even_if_decomposition_reconciles(self):
        batch = native_batch()
        batch["records"][0] = {**batch["records"][0], "distance": 900, "roadDistance": 850}
        with self.assertRaisesRegex(ValueError, "differs from raw response"):
            self.verify(batch)

    def test_native_request_pointer_and_identity_tamper_are_rejected(self):
        for field, value in (("raw_response_index", 1), ("cache_key", "different"), ("native_tick", 1)):
            batch = native_batch()
            batch["records"][0][field] = value
            with self.subTest(field=field), self.assertRaises(ValueError):
                self.verify(batch)

    def test_normalized_topology_cannot_change_native_length(self):
        identity = {"source_hashes": {"network": "network"}}
        snapshot = {"identity_sha256": _digest(identity),
                    "metadata": {"tick": 0, "network_sha256": "network", "topologyVersion": "v1", "count": 1},
                    "records": [{"segmentId": "road", "length": 10, "downstreamIds": []}],
                    "raw_pages": [{"status": "ok", "offset": 0, "tick": 0, "topologyVersion": "v1", "count": 1, "total": 1,
                                   "data": [{"roadId": "road", "length": 10, "downstreamRoadId": []}]}]}
        self.assertEqual(len(_verify_topology(snapshot, identity, 0)), 1)
        snapshot["records"][0]["length"] = 100
        with self.assertRaisesRegex(ValueError, "differs from its raw native pages"):
            _verify_topology(snapshot, identity, 0)


class IndependentMinimumTests(unittest.TestCase):
    def test_native_minimum_and_request_weighted_aggregate(self):
        summary, rows = _independent_matching(*matching_fixture())
        self.assertEqual(summary["passengers"], 3)
        self.assertEqual(summary["requests"], 1)
        self.assertEqual(rows[0]["selected_occurrence"], ["L", 0, 1])

    def test_wrong_minimum_and_passenger_weighted_vehicle_miles_fail(self):
        fixture = matching_fixture()
        fixture[-1]["matches"][0]["selected"]["board_index"] = 1
        with self.assertRaisesRegex(ValueError, "independent minimum"):
            _independent_matching(*fixture)
        fixture = matching_fixture()
        fixture[-1]["summary"]["direct_vehicle_miles"] *= 3
        with self.assertRaisesRegex(ValueError, "Aggregate differs"):
            _independent_matching(*fixture)

    def test_missing_required_native_query_cannot_be_called_unreachable(self):
        fixture = matching_fixture()
        del fixture[1]["records"][_pair("o", "b1")]
        with self.assertRaises(KeyError):
            _independent_matching(*fixture)


if __name__ == "__main__":
    unittest.main()
