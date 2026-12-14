import unittest
from unittest.mock import Mock

from demo.transit_dashboard.helpers.client import TransitDemoAPIsMixin
from demo.transit_dashboard.helpers.transit import query_zone_counters


class ZoneFieldMaskTests(unittest.TestCase):
    def client(self):
        client = TransitDemoAPIsMixin()
        client.send_receive_msg = Mock(return_value={"messageType": "zone", "data": []})
        return client

    def test_legacy_payload_remains_unchanged(self):
        client = self.client()
        client.query_zone([1, 2])
        self.assertEqual(client.send_receive_msg.call_args.args[0], {"messageType": "zone", "data": [1, 2]})

    def test_mask_is_keyword_only_and_preserves_zero_fields(self):
        client = self.client()
        client.query_zone(4, field_mask=["dropoffTaxiPassengers", "dropoffTaxiPassengers"])
        self.assertEqual(client.send_receive_msg.call_args.args[0], {
            "messageType": "zone", "data": [4], "fieldMask": ["dropoffTaxiPassengers"]})
        client.query_zone([4], field_mask=[])
        self.assertEqual(client.send_receive_msg.call_args.args[0]["fieldMask"], [])

    def test_malformed_mask_rejected_before_rpc(self):
        for value in ("zoneId", [None], [""], ["  "], {"zoneId"}):
            client = self.client()
            with self.assertRaises(ValueError):
                client.query_zone([1], field_mask=value)
            client.send_receive_msg.assert_not_called()

    def test_service_uses_mask_only_when_capability_is_present(self):
        client = self.client()
        query_zone_counters(client, [1], field_mask_supported=False)
        self.assertNotIn("fieldMask", client.send_receive_msg.call_args.args[0])
        query_zone_counters(client, [1], field_mask_supported=True)
        self.assertEqual(set(client.send_receive_msg.call_args.args[0]["fieldMask"]), {
            "dropoffBusPassengers", "dropoffTaxiPassengers", "leftBusPassengers", "leftTaxiPassengers"})


if __name__ == "__main__":
    unittest.main()
