import csv
import copy
import json
from pathlib import Path
import tempfile
import unittest

from demo.transit_dashboard.analyze_vehicle_mileage import analyze_trial, analyze_comparison, METERS_PER_MILE


class MileageAuditTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.trial = self.root / "trial"
        self.run = self.root / "native"
        self.trial.mkdir()
        (self.run / "agg_output/0_0").mkdir(parents=True)
        (self.run / "data").mkdir()
        self.logs = self.run / "agg_output/0_0"
        (self.run / "data/Data.properties").write_text(
            "DISPATCHING_CONTROLLED_BY_CONTROL_APIS = true\n"
            "REPOSITIONING_CONTROLLED_BY_CONTROL_APIS = true\n"
            "CHARGING_CONTROLLED_BY_CONTROL_APIS = false\n")
        self.write_json("configuration.json", {"taxi_count": 1, "service_strategy": {"mode": "door_to_door"}})
        self.write_json("native_run.json", {"simulation_directory": str(self.run)})
        self.write_json("experiment.json", {"state": {"taxis": {"taxis": [{"taxiId": 11}]}}})
        self.metrics = {"mode": "live", "at_horizon": True, "elapsed_seconds": 604800,
                        "journeys": {"generated_requests": 1},
                        "microtransit": {"fleet_size": 1, "waiting_time_samples": [{"taxi_id": 11}],
                                          "total_vehicle_mileage_miles": 370 / METERS_PER_MILE,
                                          "total_deadhead_mileage_miles": 170 / METERS_PER_MILE}}
        self.write_json("metrics.json", self.metrics)
        self.rows = [self.row(6, 1, 100), self.row(1, 1, 200), self.row(4, 1, 30), self.row(2, -3, 40)]
        self.write_csv("EVLog-fixture.csv", self.rows,
                       ["vehicleID", "tripType", "originID", "distance", "tripEnergy"])
        self.write_csv("UnfinishedTripLog-fixture.csv", [],
                       ["vehicleID", "vehicleClass", "tripType", "originID", "accumulatedDistance", "tripEnergy"])

    def row(self, state, origin, distance):
        return {"vehicleID": 11, "tripType": state, "originID": origin, "distance": distance, "tripEnergy": 1}

    def write_json(self, name, value):
        (self.trial / name).write_text(json.dumps(value))

    def write_csv(self, name, rows, fields):
        with (self.logs / name).open("w", newline="") as stream:
            writer = csv.DictWriter(stream, fieldnames=fields)
            writer.writeheader()
            writer.writerows(rows)

    def test_native_mileage_reconciles_and_zero_cruising_is_explicit(self):
        before = (self.logs / "EVLog-fixture.csv").read_bytes()
        report = analyze_trial(self.trial)
        groups = {row["key"]: row for row in report["categories"]}
        self.assertTrue(report["reconciliation"]["verified"])
        self.assertTrue(report["no_cruising_observed"])
        self.assertEqual(groups["cruising"]["distance_miles"], 0)
        self.assertEqual(groups["charging_return"]["distance_meters"], 40)
        self.assertEqual(groups["pickup"]["distance_meters"], 100)
        self.assertEqual(groups["occupied"]["distance_meters"], 200)
        self.assertTrue(report["idle_policy"]["curbside_hold_enabled"])
        self.assertTrue(report["idle_policy"]["automatic_charging_enabled"])
        self.assertEqual((self.logs / "EVLog-fixture.csv").read_bytes(), before)

    def dynamic_fixture(self):
        counts = {"initial_pool_size": 1, "created_vehicle_count": 1,
                  "total_registered_vehicle_count": 2, "active_vehicle_count": 2,
                  "retired_vehicle_count": 0, "peak_active_vehicle_count": 2}
        self.write_json("configuration.json", {"taxi_count": 1,
            "service_strategy": {"mode": "intermodal", "feeder_fleet_policy": "reactive_bus_stop"}})
        self.write_json("experiment.json", {"state": {"tick": 100, "taxis": {"taxis": [{"taxiId": 11}, {"taxiId": 0}]}}})
        self.metrics["microtransit"].update(**counts, fleet_size=2,
            waiting_time_samples=[{"taxi_id": 11}, {"taxi_id": 0}], total_vehicle_mileage_miles=470 / METERS_PER_MILE,
            total_deadhead_mileage_miles=210 / METERS_PER_MILE, total_energy_kwh=4.5, total_vacant_time_seconds=120)
        self.write_json("metrics.json", self.metrics)
        self.rows += [{"vehicleID": 0, "tripType": 6, "originID": 1, "distance": 40, "tripEnergy": .2},
                      {"vehicleID": 0, "tripType": 1, "originID": 1, "distance": 60, "tripEnergy": .3}]
        self.write_csv("EVLog-fixture.csv", self.rows, list(self.rows[0]))
        lifecycle = {**counts, "fleet_size": 2, "feeder_fleet_policy": "reactive_bus_stop", "vehicles": [
            {"taxi_id": 11, "cohort": "initial_pool", "created_tick": 0, "retired_tick": None},
            {"taxi_id": 0, "cohort": "reactive", "created_tick": 80, "retired_tick": None}]}
        self.write_json("vehicle_lifecycle.json", lifecycle)
        snapshots = [{"taxiId": 11, "energyConsumed": 4, "transitMetrics": {"version": 1,
                      "snapshotTick": 100, "createdTick": 0, "distanceMeters": 370,
                      "emptyDistanceMeters": 170, "emptySeconds": 100}},
                     {"taxiId": 0, "energyConsumed": .5, "transitMetrics": {"version": 1,
                      "snapshotTick": 100, "createdTick": 80, "distanceMeters": 100,
                      "emptyDistanceMeters": 40, "emptySeconds": 20}}]
        self.write_json("native_taxi_metrics.json", snapshots)
        return lifecycle, snapshots

    def test_midrun_birth_fleet_reconciles_without_confusing_initial_pool_with_total(self):
        self.dynamic_fixture()
        before = {path: path.read_bytes() for path in self.root.rglob("*") if path.is_file()}
        result = analyze_trial(self.trial)
        self.assertEqual(result["fleet_size"], 2)
        self.assertEqual(result["fleet_lifecycle"]["initial_pool_size"], 1)
        self.assertEqual(result["fleet_lifecycle"]["created_vehicle_count"], 1)
        self.assertEqual(result["fleet_lifecycle"]["peak_active_vehicle_count"], 2)
        self.assertEqual(result["native_counter_provenance"]["total_vacant_time_seconds"], 120)
        self.assertTrue(result["energy_reconciliation"]["verified"])
        self.assertEqual(result["energy_reconciliation"]["logged_energy_kwh"], 4.5)
        groups = {row["key"]: row for row in result["categories"]}
        self.assertEqual(groups["pickup"]["completed_legs"], 2)
        self.assertEqual(groups["pickup"]["distance_meters"], 140)
        self.assertEqual(groups["occupied"]["distance_meters"], 260)
        self.assertEqual(before, {path: path.read_bytes() for path in before})

    def test_dynamic_fleet_requires_complete_birth_and_counter_evidence(self):
        lifecycle, snapshots = self.dynamic_fixture()
        for mutate in (lambda value: value.update(created_vehicle_count=2),
                       lambda value: value["vehicles"][1].update(taxi_id=11),
                       lambda value: value["vehicles"][1].update(created_tick=101),
                       lambda value: value.update(feeder_fleet_policy="shared")):
            wrong = copy.deepcopy(lifecycle)
            mutate(wrong)
            self.write_json("vehicle_lifecycle.json", wrong)
            with self.assertRaises(ValueError):
                analyze_trial(self.trial)
        self.write_json("vehicle_lifecycle.json", lifecycle)
        wrong = copy.deepcopy(snapshots)
        wrong[1]["transitMetrics"]["createdTick"] = 0
        self.write_json("native_taxi_metrics.json", wrong)
        with self.assertRaisesRegex(ValueError, "creation tick"):
            analyze_trial(self.trial)
        self.write_json("native_taxi_metrics.json", snapshots[:1])
        with self.assertRaisesRegex(ValueError, "complete isolated fleet"):
            analyze_trial(self.trial)
        (self.trial / "vehicle_lifecycle.json").unlink()
        with self.assertRaisesRegex(ValueError, "requires saved vehicle_lifecycle"):
            analyze_trial(self.trial)

    def test_retired_final_counters_are_preserved_outside_active_map_snapshot(self):
        lifecycle, snapshots = self.dynamic_fixture()
        lifecycle.update(active_vehicle_count=1, retired_vehicle_count=1)
        lifecycle["vehicles"][1]["retired_tick"] = 90
        self.metrics["microtransit"].update(active_vehicle_count=1, retired_vehicle_count=1)
        self.write_json("metrics.json", self.metrics)
        self.write_json("vehicle_lifecycle.json", lifecycle)
        self.write_json("experiment.json", {"state": {"tick": 100, "taxis": {"taxis": [{"taxiId": 11}]}}})
        snapshots[1].update(retired=True, retirementTick=90)
        snapshots[1]["transitMetrics"]["snapshotTick"] = 90
        self.write_json("native_taxi_metrics.json", snapshots)
        result = analyze_trial(self.trial)
        self.assertEqual(result["fleet_size"], 2)
        self.assertEqual(result["fleet_lifecycle"]["active_vehicle_count"], 1)
        self.assertEqual(result["native_counter_provenance"]["native_snapshot_ticks"], [90, 100])
        snapshots[1]["transitMetrics"]["snapshotTick"] = 100
        self.write_json("native_taxi_metrics.json", snapshots)
        with self.assertRaisesRegex(ValueError, "frozen"):
            analyze_trial(self.trial)

    def test_energy_and_vacant_counters_cannot_disagree_with_dynamic_fleet_metrics(self):
        _, snapshots = self.dynamic_fixture()
        for mutate, message in ((lambda rows: rows[1].update(energyConsumed=1), "energy counters"),
                                (lambda rows: rows[1]["transitMetrics"].update(emptySeconds=120), "vacant-time")):
            wrong = copy.deepcopy(snapshots)
            mutate(wrong)
            self.write_json("native_taxi_metrics.json", wrong)
            with self.assertRaisesRegex(ValueError, message):
                analyze_trial(self.trial)
        snapshots[1]["energyConsumed"] = 1
        self.write_json("native_taxi_metrics.json", snapshots)
        self.metrics["microtransit"]["total_energy_kwh"] = 5
        self.write_json("metrics.json", self.metrics)
        with self.assertRaisesRegex(ValueError, "Classified trip-log energy"):
            analyze_trial(self.trial)

    def test_unfinished_taxi_distance_included_buses_excluded(self):
        partial = {"vehicleID": 11, "vehicleClass": 1, "tripType": 1, "originID": 1,
                   "accumulatedDistance": 50, "tripEnergy": -0.01}
        bus = {**partial, "vehicleID": 90, "vehicleClass": 2, "accumulatedDistance": 900}
        self.write_csv("UnfinishedTripLog-fixture.csv", [partial, bus], list(partial))
        self.metrics["microtransit"]["total_vehicle_mileage_miles"] = 420 / METERS_PER_MILE
        self.write_json("metrics.json", self.metrics)
        report = analyze_trial(self.trial)
        self.assertEqual(report["reconciliation"]["unfinished_log_rows"], 1)
        self.assertEqual(report["categories"][0]["unfinished_legs"], 1)

    def test_rejects_missing_log_or_unreconciled_mileage(self):
        self.metrics["microtransit"]["total_deadhead_mileage_miles"] = 10
        self.write_json("metrics.json", self.metrics)
        with self.assertRaisesRegex(ValueError, "reconcile"):
            analyze_trial(self.trial)
        (self.logs / "UnfinishedTripLog-fixture.csv").unlink()
        with self.assertRaisesRegex(ValueError, "Both EVLog"):
            analyze_trial(self.trial)

    def test_rejects_foreign_vehicles_and_nonfinite_distances(self):
        self.rows[0]["vehicleID"] = 99
        self.write_csv("EVLog-fixture.csv", self.rows, list(self.rows[0]))
        with self.assertRaisesRegex(ValueError, "outside"):
            analyze_trial(self.trial)
        self.rows[0]["vehicleID"] = 11
        self.rows[0]["distance"] = "nan"
        self.write_csv("EVLog-fixture.csv", self.rows, list(self.rows[0]))
        with self.assertRaisesRegex(ValueError, "trip distance"):
            analyze_trial(self.trial)

    def test_cruising_and_relocation_are_not_silently_called_pickup(self):
        self.rows += [self.row(5, 1, 20), self.row(2, 3, 10)]
        self.write_csv("EVLog-fixture.csv", self.rows, list(self.rows[0]))
        self.metrics["microtransit"].update(total_vehicle_mileage_miles=400 / METERS_PER_MILE,
                                           total_deadhead_mileage_miles=200 / METERS_PER_MILE)
        self.write_json("metrics.json", self.metrics)
        report = analyze_trial(self.trial)
        groups = {row["key"]: row for row in report["categories"]}
        self.assertFalse(report["no_cruising_observed"])
        self.assertEqual(groups["cruising"]["distance_meters"], 20)
        self.assertEqual(groups["relocation"]["distance_meters"], 10)

    def test_stationary_label_rejects_driven_distance_and_preview(self):
        self.rows[0]["tripType"] = 0
        self.write_csv("EVLog-fixture.csv", self.rows, list(self.rows[0]))
        with self.assertRaisesRegex(ValueError, "parked/idle trip reports motion"):
            analyze_trial(self.trial)
        self.metrics["mode"] = "preview"
        self.write_json("metrics.json", self.metrics)
        with self.assertRaisesRegex(ValueError, "native trial"):
            analyze_trial(self.trial)

    def snapshot(self, distance=470, empty=190):
        self.metrics["microtransit"].update(total_vehicle_mileage_miles=distance / METERS_PER_MILE,
                                           total_deadhead_mileage_miles=empty / METERS_PER_MILE)
        self.write_json("metrics.json", self.metrics)
        # Deliberately use a cruising endpoint state. It cannot label residual
        # distance that occurred before this single saved instant.
        self.write_json("native_taxi_metrics.json", [{"taxiId": 11, "state": 5,
            "transitMetrics": {"version": 1, "snapshotTick": 100,
                               "distanceMeters": distance, "emptyDistanceMeters": empty}}])

    def test_opt_in_keeps_counter_verified_residual_unclassified(self):
        self.snapshot()
        with self.assertRaisesRegex(ValueError, "reconcile"):
            analyze_trial(self.trial)
        before = {path: path.read_bytes() for path in self.root.rglob("*") if path.is_file()}
        report = analyze_trial(self.trial, allow_unclassified=True)
        groups = {row["key"]: row for row in report["categories"]}
        self.assertEqual(report["status"], "verified_with_unclassified")
        self.assertTrue(report["reconciliation"]["verified"])
        self.assertFalse(report["reconciliation"]["complete"])
        self.assertAlmostEqual(groups["unclassified"]["distance_meters"], 100)
        self.assertIsNone(groups["unclassified"]["energy_kwh"])
        self.assertIsNone(groups["unclassified"]["unfinished_legs"])
        self.assertEqual(groups["cruising"]["distance_meters"], 0)
        self.assertIsNone(report["no_cruising_observed"])
        self.assertTrue(report["no_cruising_logged"])
        self.assertTrue(report["native_counter_provenance"]["verified"])
        self.assertAlmostEqual(sum(row["share_percent"] for row in groups.values()), 100)
        self.assertAlmostEqual(sum(row["distance_miles"] for row in groups.values()), 470 / METERS_PER_MILE)
        self.assertEqual(before, {path: path.read_bytes() for path in before})

    def test_missing_unfinished_log_allowed_only_with_opt_in_and_native_counters(self):
        self.snapshot()
        (self.logs / "UnfinishedTripLog-fixture.csv").unlink()
        with self.assertRaisesRegex(ValueError, "Both EVLog"):
            analyze_trial(self.trial)
        report = analyze_trial(self.trial, allow_unclassified=True)
        self.assertFalse(report["reconciliation"]["unfinished_log_present"])
        (self.trial / "native_taxi_metrics.json").unlink()
        with self.assertRaisesRegex(ValueError, "requires saved"):
            analyze_trial(self.trial, allow_unclassified=True)

    def test_opt_in_cannot_mask_invalid_counter_or_occupancy_evidence(self):
        self.snapshot(distance=350, empty=170)
        with self.assertRaisesRegex(ValueError, "exceed native"):
            analyze_trial(self.trial, allow_unclassified=True)
        self.snapshot(distance=420, empty=270)
        with self.assertRaisesRegex(ValueError, "exceed native"):
            analyze_trial(self.trial, allow_unclassified=True)
        self.snapshot()
        path = self.trial / "native_taxi_metrics.json"
        records = json.loads(path.read_text())
        records[0]["transitMetrics"]["distanceMeters"] += 10
        path.write_text(json.dumps(records))
        with self.assertRaisesRegex(ValueError, "do not reconcile"):
            analyze_trial(self.trial, allow_unclassified=True)

    def test_snapshot_fleet_and_clock_must_match_trial(self):
        self.snapshot()
        self.write_json("experiment.json", {"state": {"tick": 101, "taxis": {"taxis": [{"taxiId": 11}]}}})
        with self.assertRaisesRegex(ValueError, "final trial tick"):
            analyze_trial(self.trial, allow_unclassified=True)
        self.write_json("experiment.json", {"state": {"taxis": {"taxis": [{"taxiId": 11}]}}})
        path = self.trial / "native_taxi_metrics.json"
        records = json.loads(path.read_text())
        records[0]["taxiId"] = 99
        path.write_text(json.dumps(records))
        with self.assertRaisesRegex(ValueError, "complete isolated fleet"):
            analyze_trial(self.trial, allow_unclassified=True)

    def test_complete_opt_in_report_has_no_unclassified_category(self):
        self.snapshot(distance=370, empty=170)
        report = analyze_trial(self.trial, allow_unclassified=True)
        self.assertEqual(report["status"], "verified")
        self.assertTrue(report["reconciliation"]["complete"])
        self.assertTrue(report["no_cruising_observed"])
        self.assertNotIn("unclassified", {row["key"] for row in report["categories"]})

    def test_comparison_identity_is_checked_and_propagated(self):
        import shutil
        from demo.transit_dashboard.compare import _demand_identity
        self.snapshot()
        original = [{"requested_seconds": 1, "origin": "a", "destination": "b", "passengers": 1}]
        self.metrics.update(source_hashes={"source": "abc"})
        self.metrics["journeys"]["journeys"] = original
        self.write_json("metrics.json", self.metrics)
        paired = {"kind": "transit_paired_comparison", "status": "completed_native_comparison",
            "created_at_utc": "2026-12-05T00:00:00+00:00", "common_settings": {"taxi_count": 1},
            "strategies": {}, "source_hashes": {"source": "abc"},
            "original_demand_sha256": _demand_identity(original), "metrics": []}
        for name, mode in (("baseline", "door_to_door"), ("intermodal", "intermodal")):
            shutil.copytree(self.trial, self.root / name)
            configuration = {"taxi_count": 1, "service_strategy": {"mode": mode}}
            (self.root / name / "configuration.json").write_text(json.dumps(configuration))
            paired["strategies"][name] = configuration["service_strategy"]
        for field in ("total_vehicle_mileage_miles", "total_deadhead_mileage_miles"):
            paired["metrics"].append({"metric": field, **{name: self.metrics["microtransit"][field]
                                                        for name in ("baseline", "intermodal")}})
        path = self.root / "comparison.json"
        path.write_text(json.dumps(paired))
        report = analyze_comparison(self.root, allow_unclassified=True)
        self.assertEqual(report["status"], "verified_with_unclassified")
        self.assertEqual(report["comparison_identity"]["original_demand_sha256"], paired["original_demand_sha256"])
        self.assertEqual(len(report["comparison_sha256"]), 64)
        paired["source_hashes"]["source"] = "wrong"
        path.write_text(json.dumps(paired))
        with self.assertRaisesRegex(ValueError, "identity does not match"):
            analyze_comparison(self.root, allow_unclassified=True)


if __name__ == "__main__":
    unittest.main()
