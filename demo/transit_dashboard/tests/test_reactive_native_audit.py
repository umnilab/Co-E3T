"""Saved native feeder evidence must reconcile births, policy and real service."""
import copy
import json
from pathlib import Path
import tempfile
import unittest

from demo.transit_dashboard.audit_reactive_fleet import lifecycle, assignments
from demo.transit_dashboard.tests.test_paired_native_audit import fixture


def reactive_fixture():
    files = fixture("intermodal", .75)
    result = files["metrics.json"]
    result["service_strategy"].update(feeder_fleet_policy="reactive_bus_stop", feeder_reuse_radius_miles=5.)
    state = files["experiment.json"]["state"]
    for i, stop in enumerate(state["stops"]):
        stop.update(x=i * 10., y=0., road_id=stop["id"].lower())
    taxi = files["native_taxi_metrics.json"][0]
    taxi.update(taxiId=2, retired=False, retirementTick=None, retireAfterService=False)
    initial = copy.deepcopy(taxi)
    initial.update(taxiId=1, pickupRequests=0, pickupPassengers=0, dropoffRequests=0,
                   dropoffPassengers=0, energyConsumed=0)
    initial["transitMetrics"].update(distanceMeters=0, emptyDistanceMeters=0, emptySeconds=0, pickupSamples=[])
    files["native_taxi_metrics.json"] = [initial, taxi]
    counts = dict(fleet_size=2, initial_pool_size=1, created_vehicle_count=1,
                  total_registered_vehicle_count=2, active_vehicle_count=2, retired_vehicle_count=0,
                  peak_active_vehicle_count=2)
    result["microtransit"].update(counts)
    files["vehicle_lifecycle.json"] = {**counts, "feeder_fleet_policy": "reactive_bus_stop",
        "feeder_reuse_radius_miles": 5., "vehicles": [
            {"taxi_id": 1, "cohort": "initial_pool", "created_tick": 0, "retired_tick": None},
            {"taxi_id": 2, "cohort": "reactive", "created_tick": 0, "retired_tick": None}]}
    search = {"radius_miles": 5., "radius_meters": 8046.72, "inclusive_boundary_tolerance_m": 1e-6,
              "available_feeder_count": 0, "within_radius_feeder_count": 0,
              "nearest_available_distance_m": None, "candidates": []}
    selected = {"selection_certified": True, "minimum_certified": True, "status": "ok", "unavailable_roads": [],
        "stop_id": "B", "zone_id": 2, "stop_road_id": "b", "pickup_id": "A", "pickup_zone_id": 1,
        "pickup_road_id": "a", "native_tick": 0, "candidate_stops": 2, "unique_candidate_roads": 2,
        "eligible_candidate_roads": 2, "native_queries": 2, "cached_queries": 0, "lower_bound_pruned_roads": 0,
        "selection_reason": "minimum_native_approach_distance", "distance_m": 10,
        "route": {"distance": 10, "roadDistance": 8, "connectorDistance": 2, "segmentIds": ["b", "cont/b/a", "a"]},
        "candidate_audit": [{"road_id": "b", "stop_id": "B", "lower_bound_m": 8, "distance_m": 10, "status": "ok"},
                            {"road_id": "c", "stop_id": "C", "lower_bound_m": 18, "distance_m": 20, "status": "ok"}]}
    first = {"request_id": 101, "kind": "access", "created_tick": 0, "assigned_tick": 0,
             "created_new": True, "taxi_id": 2, "status": "dispatched", "reuse_search": search,
             "creation_reason": "no_available_feeder", "selection": selected,
             "native_creation_reply": [{"vehicleIds": [2], "passengerCapacity": 6, "retireAfterService": False,
                                        "departureRoadId": "b", "createdTick": 0}],
             "spawn_position": {"vehicleId": 2, "x": 10., "y": 0.}}
    second = {"request_id": 103, "kind": "egress", "assigned_tick": 1100, "created_new": False,
              "taxi_id": 2, "status": "dispatched", "assignment_position": {"vehicleId": 2, "x": 120., "y": 0.},
              "reuse_search": {**copy.deepcopy(search), "available_feeder_count": 1, "within_radius_feeder_count": 1,
                  "nearest_available_distance_m": 100., "candidates": [{"taxi_id": 2, "distance_m": 100., "within_radius": True}]}}
    result["reactive_fleet_audit"] = [first, second]
    legs = result["journeys"]["journeys"][0]["legs"]
    legs[0]["reactive_vehicle"], legs[2]["reactive_vehicle"] = first, second
    return files


def unreachable_spawn_fixture():
    files = reactive_fixture()
    selected = files["metrics.json"]["reactive_fleet_audit"][0]["selection"]
    raw = {"status": "error", "errorCode": "NO_ACCESSIBLE_ROUTE", "originRoadId": "c",
           "destinationRoadId": "a", "accessCategory": 4}
    selected.update(ineligible_stops=[], spawn_eligible_stops=2, unique_all_fixed_stop_roads=2,
                    unreachable_roads=[{"road_id": "c", "native_result": copy.deepcopy(raw)}])
    selected["candidate_audit"][1].update(status="no_accessible_route", distance_m=None, native_result=raw)
    selected["query_diagnostics"] = [{"native_tick": 0,
        "query": {"messageType": "routesBwRoads", "data": [
            {"originRoadId": "b", "destinationRoadId": "a", "accessCategory": "taxi"},
            {"originRoadId": "c", "destinationRoadId": "a", "accessCategory": "taxi"}]},
        "raw_response": {"status": "partial", "data": [copy.deepcopy(selected["route"]), copy.deepcopy(raw)]}}]
    return files


def cancelled_reuse_fixture():
    files = reactive_fixture()
    journeys = files["metrics.json"]["journeys"]["journeys"]
    first = journeys[0]
    second = copy.deepcopy(first)
    second.update(journey_id=2, legs=[first["legs"][2]])
    first.update(legs=first["legs"][:1], stage="abandoned", completion_tick=None,
                 abandoned_tick=90, abandonment_reason="passenger_patience_exhausted")
    first["legs"][0].update(pickup_tick=None, completion_tick=None)
    first["patience"] = {"expired_tick": 90, "observed_tick": 90,
        "native_cancellation": {"confirmed": True, "native_response": {
            "messageType": "cancelRequests", "status": "ok", "data": [{
                "requestId": 101, "vehicleId": 2, "mode": "taxi", "requestState": "matched",
                "status": "ok", "removedPickupTrip": True, "availableAfterCancellation": True}]}}}
    journeys.append(second)
    taxi = files["native_taxi_metrics.json"][1]
    taxi["transitMetrics"]["pickupSamples"] = taxi["transitMetrics"]["pickupSamples"][1:]
    taxi.update(pickupRequests=1, pickupPassengers=2, dropoffRequests=1, dropoffPassengers=2)
    return files


def retain_native_candidates(files):
    result, state = files["metrics.json"], files["experiment.json"]["state"]
    stops = {stop["id"]: stop for stop in state["stops"]}
    legs = {leg["request_id"]: leg for journey in result["journeys"]["journeys"] for leg in journey["legs"]}
    for audit in result["reactive_fleet_audit"]:
        pickup = stops[legs[audit["request_id"]]["origin"]]
        if not audit["created_new"]:
            audit["assignment_position"]["state"] = -1
        for candidate in audit["reuse_search"]["candidates"]:
            identifier = candidate["taxi_id"]
            pose = audit["assignment_position"] if identifier == audit["taxi_id"] else {
                "vehicleId": identifier, "x": pickup["x"] + candidate["distance_m"], "y": pickup["y"], "state": -1}
            candidate["native_position"] = copy.deepcopy(pose)
            candidate["native_availability"] = {"taxiId": identifier, "passengerCount": 0,
                                                  "hasEnoughBattery": True, "state": -1}
    return files


def unchosen_delayed_release_fixture():
    files = cancelled_reuse_fixture()
    result = files["metrics.json"]
    first, last = result["reactive_fleet_audit"]
    birth = copy.deepcopy(first)
    birth.update(request_id=104, taxi_id=3, created_tick=100, assigned_tick=100)
    birth["selection"]["native_tick"] = 100
    birth["native_creation_reply"][0].update(vehicleIds=[3], createdTick=100)
    birth["spawn_position"]["vehicleId"] = 3
    journey = copy.deepcopy(result["journeys"]["journeys"][0])
    journey.update(journey_id=3, stage="completed", generation_tick=100, completion_tick=150)
    journey.pop("patience")
    journey.pop("abandonment_reason")
    journey.pop("abandoned_tick")
    journey["legs"][0].update(request_id=104, ready_tick=100, generation_tick=100, pickup_tick=110,
                              completion_tick=150, reactive_vehicle=birth)
    result["journeys"]["journeys"].append(journey)
    result["reactive_fleet_audit"].insert(1, birth)
    last["taxi_id"] = 3
    last["assignment_position"].update(vehicleId=3, x=70.)
    last["reuse_search"].update(available_feeder_count=2, within_radius_feeder_count=2,
        nearest_available_distance_m=50., candidates=[
            {"taxi_id": 3, "distance_m": 50., "within_radius": True},
            {"taxi_id": 2, "distance_m": 100., "within_radius": True}])
    taxi2 = files["native_taxi_metrics.json"][1]
    taxi3 = copy.deepcopy(taxi2)
    taxi3.update(taxiId=3, pickupRequests=2, pickupPassengers=4, dropoffRequests=2, dropoffPassengers=4)
    taxi3["transitMetrics"]["createdTick"] = 100
    taxi3["transitMetrics"]["pickupSamples"].insert(0, {
        "requestId": 104, "passengers": 2, "generationTick": 100, "pickupTick": 110,
        "completionTick": 150, "waitingSeconds": 2.})
    taxi2["transitMetrics"]["pickupSamples"] = []
    taxi2.update(pickupRequests=0, pickupPassengers=0, dropoffRequests=0, dropoffPassengers=0)
    files["native_taxi_metrics.json"].append(taxi3)
    files["vehicle_lifecycle.json"]["vehicles"].append({"taxi_id": 3, "cohort": "reactive",
                                                       "created_tick": 100, "retired_tick": None})
    for mapping in (files["vehicle_lifecycle.json"], result["microtransit"]):
        mapping.update(fleet_size=3, created_vehicle_count=2, total_registered_vehicle_count=3,
                       active_vehicle_count=3, peak_active_vehicle_count=3)
    receipt = result["journeys"]["journeys"][0]["patience"]["native_cancellation"]
    receipt["native_response"]["data"][0]["availableAfterCancellation"] = False
    return retain_native_candidates(files)


class ReactiveNativeAuditTests(unittest.TestCase):
    def audit(self, files):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            if "vehicle_lifecycle.json" in files:
                (path / "vehicle_lifecycle.json").write_text(json.dumps(files["vehicle_lifecycle.json"]))
            result = files["metrics.json"]
            fleet = lifecycle(path, result, files["native_taxi_metrics.json"], 0, 3024000)
            decision = assignments(result, files["experiment.json"]["state"],
                                   files["native_taxi_metrics.json"], fleet, 0, 3024000)
            return fleet, decision

    def test_dynamic_fleet_birth_and_reuse_reconcile(self):
        fleet, decision = self.audit(reactive_fixture())
        self.assertEqual(fleet["counts"]["total_registered_vehicle_count"], 2)
        self.assertEqual((decision["birth_count"], decision["reuse_count"], decision["native_completed_assignments"]), (1, 1, 2))

    def test_birth_may_follow_request_generation_but_not_pickup(self):
        files = reactive_fixture()
        files["native_taxi_metrics.json"][1]["transitMetrics"]["createdTick"] = 5
        files["vehicle_lifecycle.json"]["vehicles"][1]["created_tick"] = 5
        audit = files["metrics.json"]["reactive_fleet_audit"][0]
        audit.update(created_tick=5, assigned_tick=5)
        audit["native_creation_reply"][0]["createdTick"] = 5
        audit["selection"]["native_tick"] = 5
        self.assertEqual(self.audit(files)[1]["status"], "passed")
        files["native_taxi_metrics.json"][1]["transitMetrics"]["createdTick"] = 11
        files["vehicle_lifecycle.json"]["vehicles"][1]["created_tick"] = 11
        with self.assertRaisesRegex(ValueError, "pickup predates"):
            self.audit(files)

    def test_legacy_shared_initial_fleet_still_verifies_without_lifecycle_file(self):
        fleet, decision = self.audit(fixture("door_to_door"))
        self.assertTrue(fleet["lifecycle_evidence_inferred"])
        self.assertEqual(decision["status"], "not_applicable")

    def test_reactive_fleet_cannot_infer_missing_birth_records(self):
        files = reactive_fixture()
        del files["vehicle_lifecycle.json"]
        with self.assertRaisesRegex(ValueError, "requires saved"):
            self.audit(files)

    def test_radius_is_inclusive_and_recomputed_from_selected_position(self):
        for distance, eligible in ((8046.72, True), (8046.721, False)):
            files = reactive_fixture()
            audit = files["metrics.json"]["reactive_fleet_audit"][1]
            audit["assignment_position"]["x"] = 20 + distance
            audit["reuse_search"]["nearest_available_distance_m"] = distance
            audit["reuse_search"]["candidates"][0]["distance_m"] = distance
            if eligible:
                self.assertEqual(self.audit(files)[1]["status"], "passed")
            else:
                with self.assertRaisesRegex(ValueError, "radius eligibility"):
                    self.audit(files)
        files = reactive_fixture()
        files["metrics.json"]["reactive_fleet_audit"][1]["assignment_position"]["x"] += 1
        with self.assertRaisesRegex(ValueError, "chosen-position"):
            self.audit(files)

    def test_native_spawn_road_mismatch_rejected(self):
        files = reactive_fixture()
        files["metrics.json"]["reactive_fleet_audit"][0]["native_creation_reply"][0]["departureRoadId"] = "c"
        with self.assertRaisesRegex(ValueError, "creation differs"):
            self.audit(files)

    def test_busy_feeder_reuse_rejected(self):
        files = reactive_fixture()
        files["metrics.json"]["journeys"]["journeys"][0]["legs"][0]["completion_tick"] = 1200
        files["native_taxi_metrics.json"][1]["transitMetrics"]["pickupSamples"][0]["completionTick"] = 1200
        with self.assertRaisesRegex(ValueError, "still serving"):
            self.audit(files)

    def test_confirmed_native_cancellation_releases_feeder_before_reuse(self):
        decision = self.audit(cancelled_reuse_fixture())[1]
        self.assertEqual(decision["native_confirmed_cancelled_assignments"], 1)
        self.assertEqual(decision["reuse_after_confirmed_cancellation_count"], 1)
        self.assertEqual(decision["native_completed_assignments"], 1)
        self.assertEqual(decision["unpicked_uncancelled_assignments"], 0)
        self.assertEqual(decision["rows"][0]["native_cancellation_tick"], 90)

    def test_abandoned_label_alone_does_not_release_a_feeder(self):
        files = cancelled_reuse_fixture()
        files["metrics.json"]["journeys"]["journeys"][0]["patience"].pop("native_cancellation")
        with self.assertRaisesRegex(ValueError, "still serving"):
            self.audit(files)

    def test_cancelled_reuse_requires_same_native_request_taxi_and_release(self):
        for key, value in (("requestId", 999), ("vehicleId", 1), ("mode", "bus"),
                           ("requestState", "pending"), ("status", "error"),
                           ("removedPickupTrip", False), ("availableAfterCancellation", None)):
            with self.subTest(key=key):
                files = cancelled_reuse_fixture()
                receipt = files["metrics.json"]["journeys"]["journeys"][0]["patience"]["native_cancellation"]
                receipt["native_response"]["data"][0][key] = value
                with self.assertRaisesRegex(ValueError, "Assigned cancellation"):
                    self.audit(files)
        files = cancelled_reuse_fixture()
        files["metrics.json"]["journeys"]["journeys"][0]["patience"]["native_cancellation"]["confirmed"] = False
        with self.assertRaisesRegex(ValueError, "confirmed successful"):
            self.audit(files)

    def test_queued_pickup_cancellation_allows_later_native_idle_reuse(self):
        files = cancelled_reuse_fixture()
        receipt = files["metrics.json"]["journeys"]["journeys"][0]["patience"]["native_cancellation"]
        receipt["native_response"]["data"][0]["availableAfterCancellation"] = False
        files["metrics.json"]["reactive_fleet_audit"][1]["assignment_position"]["state"] = -1
        decision = self.audit(files)[1]
        self.assertEqual(decision["rows"][1]["reuse_after_cancellation_evidence"],
                         "later_native_assignment_position_idle_state")
        for state in (None, False, -1.0, 1, 2, 4, 6):
            files["metrics.json"]["reactive_fleet_audit"][1]["assignment_position"]["state"] = state
            with self.subTest(state=state), self.assertRaisesRegex(ValueError, "lacks native idle-state evidence"):
                self.audit(files)

    def test_all_candidate_raw_native_rows_are_checked(self):
        decision = self.audit(retain_native_candidates(reactive_fixture()))[1]
        self.assertEqual(decision["native_candidate_records_checked"], 1)
        self.assertEqual(decision["legacy_candidates_without_native_rows"], 0)
        for section, key, value in (("native_position", "vehicleId", 99), ("native_position", "x", 121.),
                                    ("native_position", "state", 6), ("native_availability", "taxiId", 99),
                                    ("native_availability", "passengerCount", 1),
                                    ("native_availability", "hasEnoughBattery", False),
                                    ("native_availability", "state", False)):
            files = retain_native_candidates(reactive_fixture())
            files["metrics.json"]["reactive_fleet_audit"][1]["reuse_search"]["candidates"][0][section][key] = value
            with self.subTest(section=section, key=key), self.assertRaises(ValueError):
                self.audit(files)

    def test_unchosen_delayed_release_candidate_requires_native_pool_and_position_rows(self):
        files = unchosen_delayed_release_fixture()
        decision = self.audit(files)[1]
        self.assertEqual(decision["native_candidate_records_checked"], 2)
        self.assertEqual(decision["native_confirmed_cancelled_assignments"], 1)
        candidate = files["metrics.json"]["reactive_fleet_audit"][-1]["reuse_search"]["candidates"][1]
        del candidate["native_availability"]
        with self.assertRaisesRegex(ValueError, "evidence is incomplete"):
            self.audit(files)
        del candidate["native_position"]
        with self.assertRaisesRegex(ValueError, "lacks native idle-state evidence"):
            self.audit(files)

    def test_cancellation_after_reuse_or_backdated_receipt_is_rejected(self):
        for cancelled, observed in ((1101, 1101), (90, 1101)):
            files = cancelled_reuse_fixture()
            first = files["metrics.json"]["journeys"]["journeys"][0]
            first["abandoned_tick"] = cancelled
            first["patience"].update(expired_tick=cancelled, observed_tick=observed)
            with self.assertRaisesRegex(ValueError, "still serving|backdated"):
                self.audit(files)

    def test_cancelled_feeder_cannot_have_any_native_pickup(self):
        files = cancelled_reuse_fixture()
        original = reactive_fixture()["native_taxi_metrics.json"][1]["transitMetrics"]["pickupSamples"][0]
        files["native_taxi_metrics.json"][1]["transitMetrics"]["pickupSamples"].insert(0, original)
        with self.assertRaisesRegex(ValueError, "Canceled assignment has native pickup"):
            self.audit(files)

    def test_native_vehicle_assignment_mismatch_rejected(self):
        files = reactive_fixture()
        files["native_taxi_metrics.json"][0]["transitMetrics"]["pickupSamples"] = [files["native_taxi_metrics.json"][1]["transitMetrics"]["pickupSamples"].pop()]
        with self.assertRaisesRegex(ValueError, "Assigned taxi/native"):
            self.audit(files)

    def test_spawn_minimum_and_pruning_certificate_consistent(self):
        files = reactive_fixture()
        selected = files["metrics.json"]["reactive_fleet_audit"][0]["selection"]
        selected["candidate_audit"][1].update(lower_bound_m=8, distance_m=9)
        with self.assertRaisesRegex(ValueError, "minimum examined"):
            self.audit(files)
        files = reactive_fixture()
        files["metrics.json"]["reactive_fleet_audit"][0]["selection"]["lower_bound_pruned_roads"] = 1
        with self.assertRaisesRegex(ValueError, "pruning counts"):
            self.audit(files)

    def test_typed_inaccessible_route_with_raw_batch_can_be_excluded(self):
        self.assertEqual(self.audit(unreachable_spawn_fixture())[1]["status"], "passed")

    def test_inaccessible_route_requires_typed_correlated_native_evidence(self):
        for field, value in (("errorCode", "ENDPOINT_NOT_ROUTABLE"), ("originRoadId", "b"),
                             ("destinationRoadId", "c"), ("accessCategory", "taxi")):
            with self.subTest(field=field):
                files = unreachable_spawn_fixture()
                selected = files["metrics.json"]["reactive_fleet_audit"][0]["selection"]
                selected["candidate_audit"][1]["native_result"][field] = value
                with self.assertRaisesRegex(ValueError, "failed/native-unknown"):
                    self.audit(files)
        files = unreachable_spawn_fixture()
        files["metrics.json"]["reactive_fleet_audit"][0]["selection"]["unreachable_roads"] = []
        with self.assertRaisesRegex(ValueError, "exclusions differ"):
            self.audit(files)

    def test_inaccessible_route_requires_full_raw_batch_at_the_assignment_tick(self):
        for field in ("missing", "different_raw", "wrong_tick", "wrong_access"):
            with self.subTest(field=field):
                files = unreachable_spawn_fixture()
                selected = files["metrics.json"]["reactive_fleet_audit"][0]["selection"]
                evidence = selected["query_diagnostics"][0]
                if field == "missing":
                    selected["query_diagnostics"] = []
                elif field == "different_raw":
                    evidence["raw_response"]["data"][1]["errorCode"] = "UNKNOWN"
                elif field == "wrong_tick":
                    evidence["native_tick"] += 1
                else:
                    evidence["query"]["data"][1]["accessCategory"] = "bus"
                with self.assertRaisesRegex(ValueError, "raw native batch|raw query|raw query/response"):
                    self.audit(files)

    def test_spawn_ineligible_stop_can_be_excluded_with_native_reason_and_length(self):
        files = reactive_fixture()
        selected = files["metrics.json"]["reactive_fleet_audit"][0]["selection"]
        excluded = {"stop_id": "C", "zone_id": 3, "road_id": "c", "reason": "NO_DEPARTURE_LANE",
                    "vehicle_length_m": 5.5}
        selected.update(ineligible_stops=[excluded], spawn_eligible_stops=1, unique_all_fixed_stop_roads=2,
                        unique_candidate_roads=1, eligible_candidate_roads=1, native_queries=1,
                        unreachable_roads=[], query_diagnostics=[])
        selected["candidate_audit"].pop()
        self.assertEqual(self.audit(files)[1]["status"], "passed")
        for field, value in (("reason", ""), ("vehicle_length_m", 0), ("vehicle_length_m", float("nan")),
                             ("zone_id", 2), ("stop_id", "A")):
            with self.subTest(field=field, value=value):
                changed = copy.deepcopy(files)
                changed["metrics.json"]["reactive_fleet_audit"][0]["selection"]["ineligible_stops"][0][field] = value
                with self.assertRaisesRegex(ValueError, "exclusion|eligibility vehicle length"):
                    self.audit(changed)

    def test_fixed_pickup_ineligible_spawn_requires_documented_nearest_eligible_fallback(self):
        files = reactive_fixture()
        files["experiment.json"]["state"]["stops"][0]["kind"] = "fixed_transit"
        selected = files["metrics.json"]["reactive_fleet_audit"][0]["selection"]
        selected.update(candidate_stops=3, spawn_eligible_stops=2, unique_all_fixed_stop_roads=3,
            ineligible_stops=[{"stop_id": "A", "zone_id": 1, "road_id": "a", "reason": "NO_DEPARTURE_LANE",
                               "vehicle_length_m": 5.5}], unreachable_roads=[], query_diagnostics=[],
            selection_reason="fixed_pickup_spawn_ineligible_minimum_native_approach_distance")
        self.assertEqual(self.audit(files)[1]["status"], "passed")
        selected["selection_reason"] = "minimum_native_approach_distance"
        with self.assertRaisesRegex(ValueError, "all-eligible-stop"):
            self.audit(files)
        selected["selection_reason"] = "fixed_pickup_spawn_ineligible_minimum_native_approach_distance"
        selected["ineligible_stops"] = []
        selected.update(spawn_eligible_stops=3, unique_candidate_roads=3)
        with self.assertRaisesRegex(ValueError, "same stop"):
            self.audit(files)

    def test_complete_paired_audit_accepts_initial_plus_reactive_fleet(self):
        from demo.transit_dashboard.tests.test_paired_native_audit import PairedNativeAuditTests
        def substitute(before, after):
            after.clear()
            after.update(reactive_fixture())
        result = PairedNativeAuditTests().run_fixture(substitute)
        self.assertEqual(result["trials"]["intermodal"]["native_taxi_count"], 2)
        self.assertEqual(result["trials"]["intermodal"]["reactive_assignments"]["reuse_count"], 1)

    def test_original_pre_fleet_comparison_bytes_remain_verifiable(self):
        from demo.transit_dashboard.tests.test_paired_native_audit import PairedNativeAuditTests
        from demo.transit_dashboard.compare import FLEET_METRICS
        def legacy(comparison):
            fleet_keys = set(comparison["fleet_supply"]["intermodal"])
            comparison.pop("fleet_supply")
            comparison["metrics"] = [row for row in comparison["metrics"] if row["metric"] not in {key for key, _ in FLEET_METRICS}]
            for outcome in comparison["outcomes"].values():
                for key in (*fleet_keys, "abandoned_requests_by_leg"):
                    outcome.pop(key, None)
            for key in ("feeder_fleet_policy", "feeder_lifecycle", "unlimited_additional_feeders", "feeder_fleet_policy_inferred",
                        "feeder_reuse_radius_miles", "feeder_reuse_radius_inferred", "feeder_reuse_distance_definition"):
                comparison["connection_policy"].pop(key, None)
        result = PairedNativeAuditTests().run_fixture(comparison_mutate=legacy)
        self.assertEqual(result["status"], "passed")


if __name__ == "__main__":
    unittest.main()
