"""Independent paired evidence rejects mismatches and infeasible connections."""
import copy
import json
from pathlib import Path
import tempfile
import unittest

from demo.transit_dashboard.audit_paired_experiment import (
    audit_pair, digest, recorded_connection_selection, recorded_feeder_policy,
)
from demo.transit_dashboard.compare import build_comparison, SOURCE_FIELDS
from demo.transit_dashboard.helpers.transit_patience import sample_patience


def fixture(mode, alpha=1.0):
    intermodal = mode == "intermodal"
    # Saved historical evidence must not silently adopt current planner defaults.
    strategy = {"mode": mode, "feeder_distance_ratio_limit": alpha, "detour_ratio_limit": 1.5,
                "transfer_buffer_seconds": 60., "max_bus_wait_seconds": 1800., "access_speed_mps": 8.33}
    settings = {"taxi_count": 1, "max_wait_seconds": 1800, "simulation_seed": 42,
        "demand_seed": 42, "dispatch_interval_seconds": 30, "demand_multiplier": 1,
        "duration_seconds": 604800, "service_date": "2025-02-18", "start_time": "00:00:00",
        "step_size": .2, "microtransit_capacity": 6, "fleet_placement_policy": "annual_origin_weighted",
        "dispatch_policy": "oldest_request_nearest_available", "reservation_lookahead_seconds": 0,
        "bus_supply_mode": "observed_replay", "gps_gap_policy": "timetable",
        "service_timezone": "America/Chicago", "service_strategy": strategy}
    def leg(kind, identifier, origin, destination, ready, generation, pickup, completion):
        return {"kind": kind, "mode": "bus" if kind == "bus" else "taxi", "request_id": identifier,
            "origin": origin, "destination": destination, "ready_tick": ready, "generation_tick": generation,
            "pickup_tick": pickup, "completion_tick": completion,
            "line_id": "L" if kind == "bus" else None,
            "observed_run_id": "R1" if kind == "bus" else None,
            **({"bus_id": 0} if kind == "bus" else {})}
    legs = ([leg("access", 101, "A", "B", 0, 0, 10, 100),
             leg("bus", 102, "B", "C", 100, 400, 600, 800),
             leg("egress", 103, "C", "D", 800, 1100, 1150, 1300)] if intermodal else
            [leg("direct", 101, "A", "D", 0, 0, 10, 1300)])
    plan = ({"mode": "intermodal", "direct_distance_m": 1000, "access_distance_m": 200,
             "bus_distance_m": 800, "egress_distance_m": 300, "total_distance_m": 1300,
             "detour_ratio": 1.3, "detour_ratio_limit": 1.5, "line_id": "L", "observed_run_id": "R1",
             "board_stop_id": "B", "alight_stop_id": "C", "microtransit_mileage_reduction_required": True,
             "planned_microtransit_distance_m": 500, "planned_microtransit_saved_m": 500,
             "planned_microtransit_saved_fraction": .5, "microtransit_savings_tolerance_m": 1e-6,
             "feeder_distance_ratio_limit": alpha, "max_feeder_distance_m": alpha * 1000,
             "planned_feeder_distance_ratio": .5}
            if intermodal else {"mode": "direct"})
    journey = {"journey_id": 1, "origin": "A", "destination": "D", "requested_seconds": 0,
               "generation_tick": 0, "completion_tick": 1300, "passengers": 2, "stage": "completed",
               "fallback_after_access": False, "legs": legs, "plan": plan,
               "boarding_connection": {"observed_run_id": "R1"} if intermodal else None}
    def sample(leg):
        return {"requestId": leg["request_id"], "passengers": 2, "generationTick": leg["generation_tick"],
                "pickupTick": leg["pickup_tick"], "completionTick": leg["completion_tick"],
                "waitingSeconds": (leg["pickup_tick"] - leg["generation_tick"]) * .2}
    taxi_samples = [sample(row) for row in legs if row["mode"] == "taxi"]
    bus_samples = [{**sample(row), "observedRunId": "R1", "routeName": "L",
                    "originZoneId": 2, "destinationZoneId": 3} for row in legs if row["mode"] == "bus"]
    count = len(taxi_samples)
    taxi = {"taxiId": 1, "idlePolicy": "park_when_unassigned", "energyConsumed": 1.5,
        "pickupRequests": count, "dropoffRequests": count, "pickupPassengers": count * 2,
        "dropoffPassengers": count * 2, "transitMetrics": {"createdTick": 0, "snapshotTick": 3024000,
            "distanceMeters": 1000, "emptyDistanceMeters": 300, "emptySeconds": 1000,
            "pickupSamples": taxi_samples}}
    micro = {"available": True, "total_vehicle_mileage_miles": 1000 / 1609.344,
        "total_deadhead_mileage_miles": 300 / 1609.344, "total_vacant_time_seconds": 1000,
        "total_energy_kwh": 1.5, "generated_requests": count, "generated_passengers": count * 2,
        "completed_requests": count, "served_passengers": count * 2, "picked_up_requests": count,
        "picked_up_passengers": count * 2,
        "average_waiting_time_seconds": sum(s["waitingSeconds"] for s in taxi_samples) / count}
    report = {"available": True, "strategy": mode, "microtransit_mileage_reduction_required": intermodal,
        "feeder_distance_ratio_limit": alpha,
        "generated_requests": 1, "generated_passengers": 2, "completed_requests": 1, "served_passengers": 2,
        "service_rate_percent": 100, "incomplete_requests": 0, "planned_intermodal_requests": int(intermodal),
        "completed_intermodal_requests": int(intermodal), "direct_fallback_requests": 0, "recovery_requests": 0,
        "abandoned_requests": 0, "stage_counts": {"completed": 1}, "journeys": [journey],
        "average_journey_time_seconds": 260,
        "average_waiting_time_seconds": sum(row["pickup_tick"] - row["ready_tick"] for row in legs) * .2}
    hashes = {key: "identical-" + key for key in (*SOURCE_FIELDS, "observed_bus", "observed_bus_analysis")}
    result = {"configuration": settings, "mode": "live", "native_version": 1, "at_horizon": True,
        "elapsed_seconds": 604800, "source_hashes": hashes, "service_strategy": strategy,
        "journeys": report, "microtransit": micro, "wall_seconds": 10}
    schedule = {"trip_id": "R1", "source_kind": "gps", "stop_ids": ["B", "C"],
        "arrival_seconds": [120, 160], "departure_seconds": [120, 160],
        "arrival_distance_m": [0, 800], "departure_distance_m": [0, 800]}
    contract = {"sourceRunId": "R1", "sourceVehicleId": "S1", "routeName": "L", "sourceKind": "gps",
        "stopZoneIds": [2, 3], "arrivalTicks": [600, 800], "departureTicks": [600, 800],
        "trajectory_sha256": digest([[600, 0, 0], [800, 800, 0]])}
    bus = {"busId": 0, "onRoad": False, "battery": None, "energyConsumed": None,
        "observedService": {"sourceVehicleId": "S1", "energyMode": "not_modeled", "completedRuns": 1, "runCount": 1},
        "transitMetrics": {"pickupSamples": bus_samples}}
    return {"metrics.json": result, "configuration.json": {**settings, "source_hashes": hashes,
            "native_runtime": {"patch_sha256": hashes["native_patch"], "image": "fixed-image", "verified": True}},
        "native_run.json": {"image": "fixed-image", "start_tick": 0},
        "experiment.json": {"state": {"tick": 3024000, "stops": [{"id": key, "zone_id": i + 1} for i, key in enumerate("ABCD")],
            "lines": [{"id": "L", "stops": ["B", "C"], "schedule": [schedule]}]}},
        "native_run_contract.json": [contract], "native_bus_journals.json": [bus], "native_taxi_metrics.json": [taxi]}


class PairedNativeAuditTests(unittest.TestCase):
    def test_legacy_initial_positions_remain_explicitly_unverified(self):
        report = self.run_fixture()
        self.assertEqual(report["initial_positions"]["status"], "unavailable_legacy")
        self.assertFalse(report["initial_positions"]["measured_equality_verified"])
        self.assertIn("do not verify measured equality", report["limits"][1])

    def test_paired_audit_rejects_declared_missing_position_recording(self):
        def mutate(before, after):
            for files in (before, after):
                files["configuration.json"]["replay_interval_seconds"] = 60
        with self.assertRaisesRegex(ValueError, "recording is incomplete"):
            self.run_fixture(mutate)

    @staticmethod
    def enable_patience(before, after):
        policy = {"family": "fixed", "seconds": 1000., "seed": 42}
        for files in (before, after):
            result = files["metrics.json"]
            result["configuration"]["patience_policy"] = policy
            files["configuration.json"]["patience_policy"] = policy
            result["journeys"].update(patience_model=policy, patience_abandoned_requests=0,
                                        patience_abandoned_passengers=0)
            journey = result["journeys"]["journeys"][0]
            journey["patience"] = sample_patience(policy, 1)
            files["experiment.json"]["state"].update(mode="live", seconds=604800,
                demand={"events": [{"origin": "A", "destination": "D", "passengers": 2, "time_seconds": 0}]})
            for name in ("native_taxi_metrics.json", "native_bus_journals.json"):
                for vehicle in files[name]:
                    vehicle["transitMetrics"]["version"] = 1

    def test_active_patience_checks_exact_original_draw_and_all_native_legs(self):
        report = self.run_fixture(self.enable_patience)
        before = report["trials"]["baseline"]["patience_audit"]
        after = report["trials"]["intermodal"]["patience_audit"]
        self.assertEqual(before["status"], "passed")
        self.assertEqual(after["native_pickup_records_checked"], 3)
        self.assertEqual(before["original_party_draws_sha256"], after["original_party_draws_sha256"])

    def test_active_patience_rejects_forged_draw_in_paired_audit(self):
        def mutate(before, after):
            self.enable_patience(before, after)
            after["metrics.json"]["journeys"]["journeys"][0]["patience"]["uniform_draw"] = .99
        with self.assertRaisesRegex(ValueError, "original-party draw"):
            self.run_fixture(mutate)

    def test_original_comparison_without_patience_setting_stays_verifiable(self):
        report = self.run_fixture(comparison_mutate=lambda report: report["common_settings"].pop("patience_policy"))
        self.assertTrue(report["legacy_disabled_patience_inferred"])

    def test_explicit_disabled_policy_cannot_be_omitted_from_comparison(self):
        def mutate(before, after):
            for files in (before, after):
                files["metrics.json"]["configuration"]["patience_policy"] = {"family": "disabled", "seed": 42}
                files["configuration.json"]["patience_policy"] = {"family": "disabled", "seed": 42}
        with self.assertRaisesRegex(ValueError, "common_settings"):
            self.run_fixture(mutate, comparison_mutate=lambda report: report["common_settings"].pop("patience_policy"))

    def run_fixture(self, mutate=None, *, alpha=1.0, comparison_mutate=None):
        before, after = fixture("door_to_door", alpha), fixture("intermodal", alpha)
        if mutate:
            mutate(before, after)
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary)
            for name, files in (("baseline", before), ("intermodal", after)):
                (path / name).mkdir()
                for filename, value in files.items():
                    (path / name / filename).write_text(json.dumps(value), encoding="utf-8")
            comparison = build_comparison(before["metrics.json"], after["metrics.json"])
            if comparison_mutate:
                comparison_mutate(comparison)
            (path / "comparison.json").write_text(json.dumps(comparison), encoding="utf-8")
            saved = {file: file.read_bytes() for file in path.rglob("*.json")}
            result = audit_pair(path)
            self.assertTrue(all(file.read_bytes() == contents for file, contents in saved.items()))
            return result

    @staticmethod
    def set_feeders(after, access, egress):
        plan = after["metrics.json"]["journeys"]["journeys"][0]["plan"]
        feeders = access + egress
        plan.update(access_distance_m=access, egress_distance_m=egress,
                    total_distance_m=feeders + plan["bus_distance_m"],
                    detour_ratio=(feeders + plan["bus_distance_m"]) / plan["direct_distance_m"],
                    planned_microtransit_distance_m=feeders,
                    planned_microtransit_saved_m=plan["direct_distance_m"] - feeders,
                    planned_microtransit_saved_fraction=1 - feeders / plan["direct_distance_m"],
                    planned_feeder_distance_ratio=feeders / plan["direct_distance_m"])

    @staticmethod
    def make_legacy(before, after):
        for files in (before, after):
            result = files["metrics.json"]
            for record in (result["configuration"]["service_strategy"], result["service_strategy"], result["journeys"]):
                record.pop("feeder_distance_ratio_limit", None)
            for journey in result["journeys"]["journeys"]:
                for key in ("feeder_distance_ratio_limit", "max_feeder_distance_m", "planned_feeder_distance_ratio"):
                    journey["plan"].pop(key, None)

    @staticmethod
    def distance_only(before, after):
        for files in (before, after):
            result = files["metrics.json"]
            result["service_strategy"].update(connection_selection="distance_only", max_bus_wait_seconds=None)
            result["journeys"]["connection_selection"] = "distance_only"
            for journey in result["journeys"]["journeys"]:
                if journey["plan"]["mode"] == "intermodal":
                    journey["plan"]["planning_bus_distance_m"] = journey["plan"]["bus_distance_m"]
                    journey["plan"]["planning_bus_distance_basis"] = "minimum_supported_run_distance_for_stop_pair"

    @classmethod
    def unbound_geographic_plan(cls, before, after):
        cls.distance_only(before, after)
        result = after["metrics.json"]
        report = result["journeys"]
        journey = report["journeys"][0]
        journey["plan"].pop("observed_run_id")
        journey.update(completion_tick=None, stage="abandoned", boarding_connection=None,
                       abandoned_tick=9000)
        journey["legs"] = journey["legs"][:1]
        journey["legs"][0].update(pickup_tick=None, completion_tick=None)
        report.update(completed_requests=0, served_passengers=0, service_rate_percent=0,
                      incomplete_requests=1, completed_intermodal_requests=0, abandoned_requests=1,
                      stage_counts={"abandoned": 1}, average_waiting_time_seconds=None,
                      average_journey_time_seconds=None)
        result["microtransit"].update(generated_requests=1, generated_passengers=2, completed_requests=0,
            served_passengers=0, picked_up_requests=0, picked_up_passengers=0, average_waiting_time_seconds=None)
        taxi = after["native_taxi_metrics.json"][0]
        taxi.update(pickupRequests=0, dropoffRequests=0, pickupPassengers=0, dropoffPassengers=0)
        taxi["transitMetrics"]["pickupSamples"] = []
        after["native_bus_journals.json"][0]["transitMetrics"]["pickupSamples"] = []

    @staticmethod
    def add_shorter_run(before, after):
        for files in (before, after):
            line = files["experiment.json"]["state"]["lines"][0]
            line["schedule"].append({"trip_id": "R2", "source_kind": "gps", "stop_ids": ["B", "C"],
                "arrival_seconds": [200, 240], "departure_seconds": [200, 240],
                "arrival_distance_m": [0, 600], "departure_distance_m": [0, 600]})
            files["native_run_contract.json"].append({"sourceRunId": "R2", "sourceVehicleId": "S1",
                "routeName": "L", "sourceKind": "gps", "stopZoneIds": [2, 3],
                "arrivalTicks": [1000, 1200], "departureTicks": [1000, 1200],
                "trajectory_sha256": digest([[1000, 0, 0], [1200, 600, 0]])})
            files["native_bus_journals.json"][0]["observedService"].update(completedRuns=2, runCount=2)

    def test_complete_native_pair_reconciles_original_passengers_and_each_leg(self):
        result = self.run_fixture()
        after = result["trials"]["intermodal"]
        self.assertEqual(result["status"], "passed")
        self.assertEqual(after["served_original_passengers"], 2)
        self.assertEqual(after["native_taxi_pickups"], 2)
        self.assertEqual(after["native_completed_bus_legs"], 1)
        self.assertEqual(after["minimum_planned_feeder_saving_m"], 500)

    def test_rejects_no_saving_even_when_total_detour_is_valid(self):
        def mutate(_, after):
            plan = after["metrics.json"]["journeys"]["journeys"][0]["plan"]
            plan.update(access_distance_m=700, egress_distance_m=300, bus_distance_m=100,
                        total_distance_m=1100, detour_ratio=1.1)
        with self.assertRaisesRegex(ValueError, "strict feeder distance ratio"):
            self.run_fixture(mutate)

    def test_rejects_wrong_native_bus_source_run(self):
        def mutate(_, after):
            after["native_bus_journals.json"][0]["transitMetrics"]["pickupSamples"][0]["observedRunId"] = "missing"
        with self.assertRaises((ValueError, KeyError)):
            self.run_fixture(mutate)

    def test_rejects_alighting_time_different_from_source_stop(self):
        def mutate(_, after):
            after["native_bus_journals.json"][0]["transitMetrics"]["pickupSamples"][0]["completionTick"] += 1
        with self.assertRaisesRegex(ValueError, "alighting"):
            self.run_fixture(mutate)

    def test_rejects_unequal_native_trajectories_despite_matching_summary_hashes(self):
        def mutate(_, after):
            after["native_run_contract.json"][0]["trajectory_sha256"] = "f" * 64
        with self.assertRaisesRegex(ValueError, "identical native bus service"):
            self.run_fixture(mutate)

    def test_rejects_inflated_vehicle_mileage(self):
        def mutate(_, after):
            after["metrics.json"]["microtransit"]["total_vehicle_mileage_miles"] += 1
        with self.assertRaisesRegex(ValueError, "total_vehicle_mileage_miles"):
            self.run_fixture(mutate)

    def test_rejects_transfer_before_actual_arrival_and_buffer(self):
        def mutate(_, after):
            after["metrics.json"]["journeys"]["journeys"][0]["legs"][1]["generation_tick"] = 399
        with self.assertRaisesRegex(ValueError, "Transfer buffer"):
            self.run_fixture(mutate)

    def test_same_requested_demand_must_also_be_injected_at_the_same_native_tick(self):
        def mutate(_, after):
            report = after["metrics.json"]["journeys"]
            journey = report["journeys"][0]
            journey["generation_tick"] = 1
            journey["legs"][0].update(ready_tick=1, generation_tick=1, pickup_tick=11)
            after["native_taxi_metrics.json"][0]["transitMetrics"]["pickupSamples"][0].update(generationTick=1, pickupTick=11)
            report["average_journey_time_seconds"] = 1299 * .2
        with self.assertRaisesRegex(ValueError, "different native times"):
            self.run_fixture(mutate)

    def test_recorded_half_distance_rule_accepts_only_strictly_below_its_budget(self):
        for feeders in (500, 500 - .5e-6):
            with self.subTest(feeders=feeders), self.assertRaisesRegex(ValueError, "strict feeder distance ratio"):
                self.run_fixture(lambda _, after: self.set_feeders(after, 200, feeders - 200), alpha=.5)
        result = self.run_fixture(lambda _, after: self.set_feeders(after, 200, 300 - 2e-6), alpha=.5)
        self.assertEqual(result["connection_policy"]["feeder_distance_ratio_limit"], .5)
        self.assertFalse(result["connection_policy"]["feeder_distance_ratio_inferred"])
        self.assertGreater(result["trials"]["intermodal"]["minimum_feeder_budget_margin_m"], 1e-6)

    def test_zero_alpha_rejects_connections_and_accepts_direct_fallback_only(self):
        with self.assertRaisesRegex(ValueError, "strict feeder distance ratio"):
            self.run_fixture(alpha=0)
        def direct_only(_, after):
            after.clear()
            after.update(fixture("door_to_door", 0))
            result = after["metrics.json"]
            result["service_strategy"]["mode"] = "intermodal"
            result["journeys"].update(strategy="intermodal", microtransit_mileage_reduction_required=True, direct_fallback_requests=1)
            result["journeys"]["journeys"][0]["plan"]["feeder_distance_ratio_limit"] = 0
        result = self.run_fixture(direct_only, alpha=0)
        self.assertEqual(result["trials"]["intermodal"]["planned_connections_checked"], 0)
        self.assertEqual(result["connection_policy"]["feeder_distance_ratio_limit"], 0)

    def test_old_explicit_saving_report_infers_one_without_changing_old_artifacts(self):
        def old_comparison(value):
            value["connection_policy"].pop("feeder_distance_ratio_limit")
            value["connection_policy"].pop("feeder_distance_ratio_inferred")
            value["connection_policy"].pop("connection_selection")
            value["connection_policy"].pop("max_bus_wait_seconds")
        result = self.run_fixture(self.make_legacy, comparison_mutate=old_comparison)
        self.assertEqual(result["connection_policy"]["feeder_distance_ratio_limit"], 1)
        self.assertTrue(result["connection_policy"]["feeder_distance_ratio_inferred"])

    def test_pre_rule_reports_cannot_be_relabelled_with_an_inferred_alpha(self):
        def pre_rule(before, after):
            self.make_legacy(before, after)
            after["metrics.json"]["journeys"].pop("microtransit_mileage_reduction_required")
        with self.assertRaisesRegex(ValueError, "pre-rule results cannot be relabeled"):
            self.run_fixture(pre_rule)

    def test_plan_ratio_and_recorded_ratio_must_agree(self):
        def mutate(_, after):
            after["metrics.json"]["journeys"]["journeys"][0]["plan"]["feeder_distance_ratio_limit"] = .8
        with self.assertRaisesRegex(ValueError, "Plan feeder distance ratio"):
            self.run_fixture(mutate)

    def test_current_plans_cannot_omit_their_recorded_ratio(self):
        def mutate(_, after):
            after["metrics.json"]["journeys"]["journeys"][0]["plan"].pop("feeder_distance_ratio_limit")
        with self.assertRaisesRegex(ValueError, "New plan omits"):
            self.run_fixture(mutate)

    def test_report_configuration_conflicts_and_invalid_alpha_are_rejected(self):
        for alpha in (-.01, 1.01, True, None, "0.5", float("nan"), .5):
            with self.subTest(alpha=alpha), self.assertRaises(ValueError):
                result = fixture("intermodal")["metrics.json"]
                result["journeys"]["feeder_distance_ratio_limit"] = alpha
                recorded_feeder_policy(result)

    def test_published_alpha_cannot_disagree_with_the_native_trial(self):
        def mutate(comparison):
            comparison["connection_policy"]["feeder_distance_ratio_limit"] = .5
        with self.assertRaisesRegex(ValueError, "Published connection policy differs"):
            self.run_fixture(comparison_mutate=mutate)

    def test_new_explicit_policy_cannot_use_the_legacy_missing_alpha_exception(self):
        def mutate(comparison):
            comparison["connection_policy"].pop("feeder_distance_ratio_limit")
            comparison["connection_policy"].pop("feeder_distance_ratio_inferred")
        with self.assertRaisesRegex(ValueError, "Published connection policy differs"):
            self.run_fixture(comparison_mutate=mutate)

    def test_plan_budget_must_match_alpha_times_direct_distance(self):
        def mutate(_, after):
            after["metrics.json"]["journeys"]["journeys"][0]["plan"]["max_feeder_distance_m"] = 500
        with self.assertRaisesRegex(ValueError, "Plan feeder distance budget"):
            self.run_fixture(mutate)

    def test_missing_connection_selection_preserves_historical_timetable_policy(self):
        result = self.run_fixture()
        self.assertEqual(result["trials"]["intermodal"]["connection_selection"], "timetable_feasible")
        self.assertEqual(recorded_connection_selection({}), "timetable_feasible")

    def test_historical_comparison_without_new_selection_summary_stays_unchanged(self):
        def old_summary(comparison):
            comparison["connection_policy"].pop("connection_selection")
            comparison["connection_policy"].pop("max_bus_wait_seconds")
        result = self.run_fixture(comparison_mutate=old_summary)
        self.assertTrue(result["connection_policy"]["connection_selection_inferred"])
        self.assertEqual(result["connection_policy"]["connection_selection"], "timetable_feasible")
        self.assertEqual(result["connection_policy"]["max_bus_wait_seconds"], 1800)

    def test_explicit_new_selection_cannot_use_historical_missing_summary_exception(self):
        def omit_policy(comparison):
            comparison["connection_policy"].pop("connection_selection")
            comparison["connection_policy"].pop("max_bus_wait_seconds")
        with self.assertRaisesRegex(ValueError, "Published connection policy differs"):
            self.run_fixture(self.distance_only, comparison_mutate=omit_policy)

    def test_distance_only_plan_can_remain_unbound_after_access_abandonment(self):
        result = self.run_fixture(self.unbound_geographic_plan)
        audit = result["trials"]["intermodal"]
        self.assertEqual(audit["connection_selection"], "distance_only")
        self.assertEqual(audit["planned_connections_checked"], 1)
        self.assertEqual(audit["native_bus_pickups"], 0)
        self.assertEqual(audit["served_original_passengers"], 0)
        self.assertEqual(audit["planned_connection_rows"][0]["bus_distance_basis_checked"], "minimum_supported_source_trace")

    def test_distance_only_plan_validates_actual_native_bus_after_recheck(self):
        result = self.run_fixture(self.distance_only)
        self.assertEqual(result["trials"]["intermodal"]["native_completed_bus_legs"], 1)
        self.assertEqual(result["trials"]["intermodal"]["planned_connection_rows"][0]["bus_distance_basis_checked"], "selected_source_run")

    def test_geographic_distance_must_equal_minimum_supported_trace(self):
        def mutate(before, after):
            self.unbound_geographic_plan(before, after)
            plan = after["metrics.json"]["journeys"]["journeys"][0]["plan"]
            plan.update(bus_distance_m=700, total_distance_m=1200, detour_ratio=1.2)
        with self.assertRaisesRegex(ValueError, "Minimum supported geographic bus trace distance"):
            self.run_fixture(mutate)

    def test_geographic_plan_rejects_departure_metadata_before_binding(self):
        def mutate(before, after):
            self.unbound_geographic_plan(before, after)
            after["metrics.json"]["journeys"]["journeys"][0]["plan"]["board_departure_seconds"] = 120
        with self.assertRaisesRegex(ValueError, "contains a departure selection"):
            self.run_fixture(mutate)

    def test_legacy_plan_cannot_use_new_unbound_exception(self):
        def mutate(before, after):
            self.unbound_geographic_plan(before, after)
            for files in (before, after):
                result = files["metrics.json"]
                result["service_strategy"].pop("connection_selection")
                result["service_strategy"]["max_bus_wait_seconds"] = 1800
                result["journeys"].pop("connection_selection")
        with self.assertRaisesRegex(ValueError, "Timetable-feasible plan lacks"):
            self.run_fixture(mutate)

    def test_actual_bus_leg_cannot_use_unbound_geographic_exception(self):
        def mutate(before, after):
            self.distance_only(before, after)
            after["metrics.json"]["journeys"]["journeys"][0]["plan"].pop("observed_run_id")
        with self.assertRaisesRegex(ValueError, "released bus leg lacks"):
            self.run_fixture(mutate)

    def test_distance_only_cannot_bind_a_bus_without_actual_release(self):
        def mutate(before, after):
            self.unbound_geographic_plan(before, after)
            after["metrics.json"]["journeys"]["journeys"][0]["plan"]["observed_run_id"] = "R1"
        with self.assertRaisesRegex(ValueError, "before actual transfer release"):
            self.run_fixture(mutate)

    def test_conflicting_and_unknown_connection_policy_are_rejected(self):
        result = fixture("intermodal")["metrics.json"]
        result["journeys"]["connection_selection"] = "distance_only"
        with self.assertRaisesRegex(ValueError, "selections disagree"):
            recorded_connection_selection(result)
        result["configuration"]["service_strategy"]["connection_selection"] = "unrecorded_guess"
        with self.assertRaisesRegex(ValueError, "Unknown recorded connection"):
            recorded_connection_selection(result)

    def test_initial_minimum_distance_and_actual_selected_run_are_audited_separately(self):
        def mutate(before, after):
            self.distance_only(before, after)
            self.add_shorter_run(before, after)
            plan = after["metrics.json"]["journeys"]["journeys"][0]["plan"]
            plan["planning_bus_distance_m"] = 600
            # The actual bound earlier bus remains 800 m, within the detour budget.
        result = self.run_fixture(mutate)
        self.assertEqual(result["trials"]["intermodal"]["native_completed_bus_legs"], 1)
        self.assertEqual(result["trials"]["intermodal"]["source_runs"], 2)

    def test_minimum_distance_uses_all_supported_runs_without_departure_ranking(self):
        def mutate(before, after):
            self.unbound_geographic_plan(before, after)
            self.add_shorter_run(before, after)
            plan = after["metrics.json"]["journeys"]["journeys"][0]["plan"]
            plan.update(planning_bus_distance_m=600, bus_distance_m=600, total_distance_m=1100, detour_ratio=1.1)
        result = self.run_fixture(mutate)
        self.assertEqual(result["trials"]["intermodal"]["maximum_planned_detour_ratio"], 1.1)

    def test_initial_distance_witness_cannot_be_replaced_by_actual_selected_run_distance(self):
        def mutate(before, after):
            self.distance_only(before, after)
            self.add_shorter_run(before, after)
        with self.assertRaisesRegex(ValueError, "Initial geographic planning bus trace distance"):
            self.run_fixture(mutate)

    def test_explicit_distance_only_policy_requires_retained_initial_distance(self):
        def mutate(before, after):
            self.distance_only(before, after)
            after["metrics.json"]["journeys"]["journeys"][0]["plan"].pop("planning_bus_distance_m")
        with self.assertRaisesRegex(ValueError, "omits its retained initial bus distance"):
            self.run_fixture(mutate)

    def test_explicit_distance_only_policy_requires_recorded_distance_basis(self):
        def mutate(before, after):
            self.distance_only(before, after)
            after["metrics.json"]["journeys"]["journeys"][0]["plan"]["planning_bus_distance_basis"] = "earliest_departure"
        with self.assertRaisesRegex(ValueError, "invalid initial bus distance basis"):
            self.run_fixture(mutate)


if __name__ == "__main__":
    unittest.main()
