"""Native-distance optimality, actual endpoints and cache lifetime safeguards."""
import copy
import unittest

from demo.transit_dashboard.helpers.transit_reactive_fleet import NativeFeederRouteQueryError, ReactiveFeederStopSelector


def topology():
    return [{"segmentId": road, "length": length, "downstreamIds": links}
            for road, length, links in (("A", 10., ["D"]), ("B", 20., ["D"]),
                                       ("C", 1000., ["D"]), ("D", 30., ["A", "B", "C"]))]


def stop(identifier, zone, kind="fixed_transit"):
    # Deliberately wrong Python road IDs prove that native metadata controls.
    return {"id": identifier, "zone_id": zone, "kind": kind, "road_id": "python-snap-is-not-used"}


class NativeClient:
    def __init__(self):
        self.tick, self.route_calls, self.zone_calls, self.topology_calls = 0, [], [], []
        self.zone_roads = {1: "A", 2: "B", 3: "C", 4: "D", 5: "B"}
        self.distances = {("A", "D"): 100., ("B", "D"): 70., ("C", "D"): 1100.,
                          ("A", "A"): 10., ("B", "B"): 20., ("C", "C"): 1000.,
                          ("A", "B"): 100., ("B", "A"): 90., ("C", "B"): 1200.}
        self.errors, self.advance, self.bad, self.deterministic = set(), False, None, True
        self.response_status, self.response_rows = None, None
        self.error_codes, self.spawn_eligible, self.endpoint_bad = {}, {}, {}

    def query_tick(self):
        return self.tick

    def query_zone(self, zones, *, field_mask):
        self.zone_calls.append((list(zones), field_mask))
        return {"data": [{"zoneId": zone, "departureRoadId": "closest-road-is-not-authoritative",
                          "arrivalRoadId": self.zone_roads[zone], "taxiSpawnRoadId": self.zone_roads[zone],
                          "taxiPickupRoadId": self.zone_roads[zone], "taxiDropoffRoadId": self.zone_roads[zone],
                          "taxiEndpointDeterministic": self.deterministic,
                          "taxiSpawnEligible": self.spawn_eligible.get(zone, True),
                          "taxiSpawnIneligibleReason": None if self.spawn_eligible.get(zone, True) else "NO_DEPARTURE_LANE",
                          "taxiSpawnVehicleLengthMeters": 5.5, **self.endpoint_bad}
                         for zone in zones]}

    def query_route_between_roads(self, origins, destinations, **kwargs):
        self.route_calls.append((list(origins), list(destinations), kwargs))
        rows = []
        for source, target in zip(origins, destinations):
            if source in self.errors:
                rows.append({"status": "error", "originRoadId": source})
                continue
            if source in self.error_codes:
                rows.append({"status": "error", "originRoadId": source, "destinationRoadId": target,
                             "accessCategory": 4, "errorCode": self.error_codes[source]})
                continue
            distance = self.distances[(source, target)]
            path = [source] if source == target else [source, "native-connector", target]
            rows.append({"segmentIds": path, "roadDistance": distance, "connectorDistance": 0.,
                         "distance": distance, "travelTime": distance / 10})
        if self.bad:
            rows[0].update(self.bad)
        if self.advance:
            self.tick += 1
        response = {"data": rows if self.response_rows is None else self.response_rows}
        if self.response_status is not None:
            response["status"] = self.response_status
        return response

    def query_routing_topology(self, **kwargs):
        self.topology_calls.append(kwargs)
        if kwargs["compact"] is not False or kwargs["include_center"] is not False:
            raise AssertionError("Pinned native topology requires noncompact ordinary records")
        rows = [{"roadId": row["segmentId"], "length": row["length"], "downstreamRoadId": row["downstreamIds"]}
                for row in topology()]
        return {"offset": 0, "total": len(rows), "count": len(rows), "topologyVersion": "v1", "data": rows}


class ReactiveSelectorTests(unittest.TestCase):
    def setUp(self):
        self.client = NativeClient()
        self.stops = [stop("stop-a", 1), stop("stop-b", 2), stop("stop-c", 3), stop("demand-d", 4, "paratransit")]

    def selector(self, **kwargs):
        return ReactiveFeederStopSelector(self.client, self.stops, topology_records=topology(), batch_size=1, **kwargs)

    def test_minimum_uses_native_distance_not_first_bound_or_geometry(self):
        selected = self.selector().select("demand-d")
        self.assertEqual(selected["stop_id"], "stop-b")
        self.assertEqual(selected["distance_m"], 70)
        self.assertEqual(selected["stop_road_id"], "B")
        self.assertEqual(selected["pickup_road_id"], "D")
        self.assertEqual(selected["native_queries"], 2)
        self.assertEqual(selected["lower_bound_pruned_roads"], 1)
        self.assertTrue(selected["minimum_certified"])
        self.assertEqual(self.client.route_calls, [(["A"], ["D"], {"access_category": "taxi"}),
                                                  (["B"], ["D"], {"access_category": "taxi"})])

    def test_equal_bound_is_not_pruned_and_alias_ties_are_stable(self):
        self.stops[0]["id"] = "z-stop"
        self.stops.append(stop("a-alias", 5))
        self.client.distances[("A", "D")] = 50
        self.client.distances[("B", "D")] = 50
        selected = self.selector().select("demand-d")
        self.assertEqual(selected["stop_id"], "a-alias")
        self.assertEqual(selected["candidate_stops"], 4)
        self.assertEqual(selected["unique_candidate_roads"], 3)
        self.assertEqual(selected["native_queries"], 2)

    def test_already_fixed_stop_uses_exact_stop_and_nonzero_native_approach(self):
        self.stops.append(stop("a-alias", 5))
        selected = self.selector().select("stop-b")
        self.assertEqual(selected["stop_id"], "stop-b")
        self.assertEqual(selected["selection_reason"], "pickup_is_fixed_stop")
        self.assertEqual(selected["distance_m"], 20)
        self.assertEqual(selected["native_queries"], 1)
        self.assertEqual(self.client.route_calls[0][0:2], (["B"], ["B"]))

    def test_current_tick_cache_is_reused_then_discarded_for_new_native_weights(self):
        selector = self.selector()
        first = selector.select("demand-d")
        second = selector.select("demand-d")
        self.assertEqual(first["native_queries"], 2)
        self.assertEqual(second["native_queries"], 0)
        self.assertEqual(second["cached_queries"], 2)
        self.client.tick = 10
        self.client.distances[("A", "D")] = 45
        next_tick = selector.select("demand-d", tick=10)
        self.assertEqual(next_tick["stop_id"], "stop-a")
        self.assertEqual(next_tick["native_queries"], 1)
        self.assertEqual(next_tick["cached_queries"], 0)
        self.assertEqual(next_tick["native_tick"], 10)

    def test_bounded_cache_does_not_lose_results_inside_a_large_batch(self):
        selector = ReactiveFeederStopSelector(self.client, self.stops, topology_records=topology(), batch_size=3, route_cache_size=1)
        selected = selector.select("demand-d")
        self.assertEqual(selected["stop_id"], "stop-b")
        self.assertEqual(selected["native_queries"], 3)
        self.assertLessEqual(len(selector._routes), 1)

    def test_actual_request_pickup_endpoint_overrides_zone_metadata(self):
        selected = self.selector().select("demand-d", pickup_road_id="B")
        self.assertEqual(selected["stop_id"], "stop-b")
        self.assertEqual(selected["pickup_road_id"], "B")
        self.assertEqual(selected["pickup_road_source"], "native_request")
        with self.assertRaisesRegex(ValueError, "original road string"):
            self.selector().select("demand-d", pickup_road_id=123)

    def test_native_generic_errors_are_reported_not_fabricated_or_called_disconnected(self):
        self.client.errors.add("A")
        selected = self.selector().select("demand-d")
        self.assertEqual(selected["stop_id"], "stop-b")
        self.assertFalse(selected["minimum_certified"])
        self.assertEqual(selected["unavailable_roads"], [{"road_id": "A", "native_result": {"status": "error", "originRoadId": "A"}}])
        self.assertEqual(selected["candidate_audit"][0]["status"], "native_route_error")
        self.assertIsNone(selected["candidate_audit"][0]["distance_m"])
        self.client.errors.update(("B", "C"))
        failed = self.selector().select("demand-d")
        self.assertEqual(failed["status"], "no_native_route_returned")
        self.assertIsNone(failed["stop_id"])
        self.assertIsNone(failed["distance_m"])

    def test_noncompact_live_topology_is_loaded_once(self):
        selector = ReactiveFeederStopSelector(self.client, self.stops, batch_size=1)
        self.assertEqual(selector.select("demand-d")["topology_version"], "v1")
        self.client.tick = 1
        selector.select("demand-d")
        self.assertEqual(len(self.client.topology_calls), 1)

    def test_partial_native_batch_retains_valid_routes_but_generic_error_is_uncertified(self):
        self.client.response_status = "partial"
        self.client.errors.add("A")
        selector = ReactiveFeederStopSelector(self.client, self.stops, topology_records=topology(), batch_size=3)
        selected = selector.select("demand-d")
        self.assertEqual(selected["stop_id"], "stop-b")
        self.assertEqual(selected["distance_m"], 70)
        self.assertFalse(selected["selection_certified"])
        self.assertFalse(selected["minimum_certified"])
        self.assertEqual(selected["candidate_audit"][0]["status"], "native_route_error")
        self.assertEqual(selected["native_queries"], 3)
        evidence = selected["query_diagnostics"]
        self.assertEqual(len(evidence), 1)
        self.assertEqual(evidence[0]["native_tick"], 0)
        self.assertEqual(evidence[0]["query"]["data"][0],
            {"originRoadId": "A", "destinationRoadId": "D", "accessCategory": "taxi"})
        self.assertEqual(evidence[0]["raw_response"]["status"], "partial")
        self.assertEqual(len(evidence[0]["raw_response"]["data"]), 3)
        self.assertEqual(evidence[0]["raw_response"]["data"][1]["distance"], 70)

    def test_malformed_batch_preserves_full_query_response_and_fails_closed(self):
        for status, rows in (("error", []), ("partial", []), ("partial", [{"segmentIds": ["A", "D"]}]),
                             ("unexpected", [])):
            with self.subTest(status=status, rows=rows):
                self.client.response_status, self.client.response_rows = status, rows
                selector = self.selector()
                with self.assertRaises(NativeFeederRouteQueryError) as raised:
                    selector.select("demand-d")
                diagnostic = raised.exception.diagnostic
                self.assertEqual(diagnostic["raw_response"], {"status": status, "data": rows})
                self.assertEqual(diagnostic["query"]["data"][0]["originRoadId"], "A")
                self.assertEqual(diagnostic["query"]["data"][0]["destinationRoadId"], "D")
                self.assertIn("failure_reason", diagnostic)
                self.assertIsNotNone(selector.last_query_diagnostic)
                self.assertEqual(selector.selections, 0)

    def test_partial_failed_row_with_wrong_correlation_cannot_exclude_candidate(self):
        self.client.response_status = "partial"
        for field, value in (("originRoadId", "B"), ("destinationRoadId", "B"), ("accessCategory", "bus")):
            with self.subTest(field=field):
                self.client.response_rows = [{"status": "error", field: value}]
                with self.assertRaisesRegex(NativeFeederRouteQueryError, "endpoints or access category"):
                    self.selector().select("demand-d")

    def test_typed_no_accessible_route_is_certified_exclusion_with_raw_evidence(self):
        self.client.response_status = "partial"
        self.client.error_codes["A"] = "NO_ACCESSIBLE_ROUTE"
        selector = ReactiveFeederStopSelector(self.client, self.stops, topology_records=topology(), batch_size=3)
        selected = selector.select("demand-d")
        self.assertTrue(selected["selection_certified"])
        self.assertTrue(selected["minimum_certified"])
        self.assertEqual(selected["stop_id"], "stop-b")
        self.assertEqual(selected["unavailable_roads"], [])
        self.assertEqual(selected["unreachable_roads"][0]["road_id"], "A")
        self.assertEqual(selected["candidate_audit"][0]["status"], "no_accessible_route")
        self.assertIsNone(selected["candidate_audit"][0]["distance_m"])
        cached = selector.select("demand-d")
        self.assertEqual(cached["native_queries"], 0)
        self.assertEqual(cached["query_diagnostics"], selected["query_diagnostics"])
        self.assertTrue(cached["minimum_certified"])

    def test_other_typed_errors_cannot_be_assumed_unreachable(self):
        self.client.response_status = "partial"
        for code in ("ENDPOINT_NOT_FOUND", "ENDPOINT_NOT_ROUTABLE", "ROUTING_UNAVAILABLE", "VEHICLE_NOT_FOUND", "UNKNOWN"):
            with self.subTest(code=code):
                self.client.error_codes["A"] = code
                selected = ReactiveFeederStopSelector(self.client, self.stops, topology_records=topology(), batch_size=3).select("demand-d")
                self.assertFalse(selected["selection_certified"])
                self.assertEqual(selected["unreachable_roads"], [])
                self.assertEqual(selected["unavailable_roads"][0]["native_result"]["errorCode"], code)

    def test_no_route_code_without_complete_native_correlation_remains_uncertified(self):
        self.client.response_status = "partial"
        for missing in ("originRoadId", "destinationRoadId", "accessCategory"):
            with self.subTest(missing=missing):
                row = {"status": "error", "errorCode": "NO_ACCESSIBLE_ROUTE", "originRoadId": "A",
                       "destinationRoadId": "D", "accessCategory": 4}
                del row[missing]
                self.client.response_rows = [row]
                selected = self.selector().select("stop-a", pickup_road_id="D")
                self.assertFalse(selected["selection_certified"])
                self.assertEqual(selected["unreachable_roads"], [])

    def test_native_spawn_ineligible_stops_are_explicitly_excluded(self):
        self.client.spawn_eligible[2] = False
        selected = self.selector().select("demand-d")
        self.assertEqual(selected["stop_id"], "stop-a")
        self.assertTrue(selected["minimum_certified"])
        self.assertEqual(selected["candidate_stops"], 3)
        self.assertEqual(selected["spawn_eligible_stops"], 2)
        self.assertEqual(selected["unique_all_fixed_stop_roads"], 3)
        self.assertEqual(selected["unique_candidate_roads"], 2)
        self.assertEqual(selected["ineligible_stops"], [{"stop_id": "stop-b", "zone_id": 2,
            "road_id": "B", "reason": "NO_DEPARTURE_LANE", "vehicle_length_m": 5.5}])
        self.assertEqual(self.client.route_calls[0][0], ["A"])

    def test_fixed_stop_without_eligible_departure_uses_nearest_eligible_stop(self):
        self.client.spawn_eligible[2] = False
        selected = self.selector().select("stop-b")
        self.assertEqual(selected["stop_id"], "stop-a")
        self.assertEqual(selected["pickup_id"], "stop-b")
        self.assertEqual(selected["selection_reason"], "fixed_pickup_spawn_ineligible_minimum_native_approach_distance")
        self.assertTrue(selected["minimum_certified"])
        self.assertEqual(selected["distance_m"], 100)
        self.assertFalse(any("B" in query[0] for query in self.client.route_calls))

    def test_unknown_spawn_eligibility_fails_closed_and_all_ineligible_cannot_create(self):
        for invalid in ({"taxiSpawnEligible": None}, {"taxiSpawnEligible": "true"},
                        {"taxiSpawnVehicleLengthMeters": float("nan")}, {"taxiSpawnIneligibleReason": "unexpected"}):
            with self.subTest(invalid=invalid):
                self.client.endpoint_bad = invalid
                with self.assertRaisesRegex(RuntimeError, "spawn eligibility"):
                    self.selector()
        self.client.endpoint_bad = {}
        self.client.spawn_eligible = {1: False, 2: False, 3: False}
        selected = self.selector().select("demand-d")
        self.assertFalse(selected["selection_certified"])
        self.assertIsNone(selected["stop_id"])
        self.assertEqual(selected["native_queries"], 0)

    def test_unknown_or_stochastic_native_endpoints_fail_without_geometry_fallback(self):
        self.client.deterministic = False
        with self.assertRaisesRegex(RuntimeError, "deterministic native"):
            self.selector()
        self.client.deterministic = True
        self.client.zone_roads[1] = "unknown-native-road"
        with self.assertRaisesRegex(RuntimeError, "absent from native topology"):
            self.selector()

    def test_tick_changes_and_stale_requested_tick_are_rejected(self):
        selector = self.selector()
        with self.assertRaisesRegex(ValueError, "differs"):
            selector.select("demand-d", tick=9)
        self.client.advance = True
        with self.assertRaisesRegex(RuntimeError, "time advanced"):
            selector.select("demand-d")

    def test_invalid_native_metrics_or_wrong_route_endpoint_fail(self):
        for malformed in ({"distance": 1}, {"distance": True}, {"segmentIds": ["wrong", "D"]}):
            with self.subTest(malformed=malformed):
                self.client.bad = copy.deepcopy(malformed)
                with self.assertRaises(RuntimeError):
                    self.selector().select("demand-d")

    def test_incomplete_bounds_force_exhaustive_queries_without_nearest_k(self):
        incomplete = topology()
        incomplete[0]["downstreamIds"].append("missing-topology-road")
        selector = ReactiveFeederStopSelector(self.client, self.stops, topology_records=incomplete, batch_size=1)
        selected = selector.select("demand-d")
        self.assertEqual(selected["native_queries"], 3)
        self.assertEqual(selected["lower_bound_pruned_roads"], 0)
        self.assertEqual(selected["stop_id"], "stop-b")
        self.assertTrue(selected["minimum_certified"])


if __name__ == "__main__":
    unittest.main()
