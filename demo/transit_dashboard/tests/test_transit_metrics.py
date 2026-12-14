import unittest
from copy import deepcopy

from demo.transit_dashboard.helpers.transit_metrics import MicrotransitMetricsCollector


def row(taxi_id=1, *, distance=0, empty=0, vacant=0, energy=0, samples=(),
        created=None, tick=None, retired_tick=None):
    samples = list(samples)
    completed = [sample for sample in samples if sample["completionTick"] is not None]
    record = {"taxiId": taxi_id, "energyConsumed": energy,
            "pickupRequests": len(samples), "pickupPassengers": sum(s["passengers"] for s in samples),
            "dropoffRequests": len(completed), "dropoffPassengers": sum(s["passengers"] for s in completed),
            "transitMetrics": {"version": 1, "distanceMeters": distance, "emptyDistanceMeters": empty,
                               "emptySeconds": vacant, "pickupSamples": samples}}
    if created is not None:
        record["transitMetrics"]["createdTick"] = created
    if tick is not None:
        record["transitMetrics"]["snapshotTick"] = tick
    if retired_tick is not None:
        record.update(retired=True, retirementTick=retired_tick, retireAfterService=True,
                      passengerCount=0, onBoard=[], toBoard=[])
    return record


def sample(request_id, passengers, wait, completed=None):
    return {"requestId": request_id, "passengers": passengers, "waitingSeconds": wait,
            "generationTick": 0, "pickupTick": wait, "completionTick": completed}


class NativeTaxiMetricTests(unittest.TestCase):
    def setUp(self):
        self.collector = MicrotransitMetricsCollector()
        self.collector.register_taxis([1])

    def test_actual_passenger_weighted_wait_completed_denominators_and_fleet_scope(self):
        self.collector.observe([row()], baseline=True)
        current = row(distance=1609.344, empty=804.672, vacant=120, energy=0.4,
                      samples=[sample(10, 2, 20, 50), sample(11, 1, 80)])
        result = self.collector.observe([current, row(999, distance=1e9)], generated_requests=4, generated_passengers=5)
        self.assertTrue(result["available"])
        self.assertEqual(result["total_vehicle_mileage_miles"], 1)
        self.assertEqual(result["total_deadhead_mileage_miles"], 0.5)
        self.assertEqual(result["total_vacant_time_seconds"], 120)
        self.assertEqual(result["served_passengers"], 2)
        self.assertEqual(result["service_rate_percent"], 40)
        self.assertEqual(result["request_service_rate_percent"], 25)
        self.assertEqual(result["average_waiting_time_seconds"], 40)
        self.assertEqual([s["status"] for s in result["waiting_time_samples"]], ["completed", "on_board"])
        self.assertEqual(self.collector.observe([current], generated_requests=4, generated_passengers=5), result)

    def test_baseline_and_regeneration_do_not_use_battery_difference(self):
        old = sample(10, 1, 5, 10)
        self.collector.observe([row(distance=10, empty=10, vacant=20, energy=1, samples=[old])], baseline=True)
        current = row(distance=30, empty=20, vacant=40, energy=0.9, samples=[old, sample(11, 1, 30, 60)])
        result = self.collector.observe([current], generated_requests=1, generated_passengers=1)
        self.assertTrue(result["available"])
        self.assertAlmostEqual(result["total_energy_kwh"], -0.1)
        self.assertEqual(result["served_passengers"], 1)
        self.assertEqual(result["average_waiting_time_seconds"], 30)
        self.assertEqual(len(result["waiting_time_samples"]), 1)

    def test_unavailable_old_native_missing_record_and_reset_are_not_zero_success(self):
        self.assertFalse(self.collector.observe([row()])["available"])
        self.collector.observe([row()], baseline=True)
        self.collector.observe([row(distance=100)])
        for records in ([], [{"taxiId": 1}], [row(distance=20)]):
            result = self.collector.observe(records)
            self.assertFalse(result["available"])
            self.assertIsNone(result["total_vehicle_mileage_miles"])
            self.assertTrue(result["reason"])
        self.assertTrue(self.collector.observe([row(distance=110)])["available"])

    def test_added_taxi_baseline_does_not_reset_existing_fleet(self):
        self.collector.observe([row()], baseline=True)
        self.collector.observe([row(distance=100, vacant=100)])
        self.collector.register_taxis([1, 2])
        result = self.collector.observe([row(distance=100, vacant=100), row(2, vacant=5)], baseline=True)
        self.assertTrue(result["available"])
        self.assertEqual(result["total_vacant_time_seconds"], 100)
        self.assertEqual(result["total_vehicle_mileage_miles"], 100 / 1609.344)

    def test_no_completed_or_picked_up_requests_keep_undefined_rates_and_wait_null(self):
        result = self.collector.observe([row()], baseline=True)
        self.assertIsNone(result["service_rate_percent"])
        self.assertIsNone(result["average_waiting_time_seconds"])
        result = self.collector.observe([row()], generated_requests=2, generated_passengers=3)
        self.assertEqual(result["service_rate_percent"], 0)
        self.assertIsNone(result["average_waiting_time_seconds"])

    def test_invalid_empty_distance_is_rejected_atomically(self):
        self.collector.observe([row()], baseline=True)
        self.assertFalse(self.collector.observe([row(empty=1)])["available"])
        self.assertTrue(self.collector.observe([row(distance=10, empty=10)])["available"])

    def test_incomplete_journal_is_not_substituted_by_pending_or_counter_wait(self):
        self.collector.observe([row()], baseline=True)
        current = row(samples=[sample(1, 1, 20, 30)])
        current["transitMetrics"]["pickupSamples"] = []
        result = self.collector.observe([current], generated_requests=1, generated_passengers=1)
        self.assertFalse(result["available"])
        self.assertIn("reconcile", result["reason"])

    def test_parked_empty_time_sums_vehicle_seconds_without_mileage_or_pickups(self):
        self.collector.register_taxis([2])
        self.collector.observe([row(1), row(2)], baseline=True)
        result = self.collector.observe([row(1, vacant=60), row(2, vacant=120)])
        self.assertTrue(result["available"])
        self.assertEqual(result["total_vacant_time_seconds"], 180)
        self.assertEqual(result["total_vehicle_mileage_miles"], 0)
        self.assertEqual(result["total_deadhead_mileage_miles"], 0)
        self.assertIsNone(result["average_waiting_time_seconds"])

    def test_midrun_zero_id_birth_preserves_existing_counters_and_pickup_history(self):
        self.collector.observe([row(created=0, tick=0)], baseline=True)
        existing = row(distance=100, vacant=80, energy=0.25, created=0, tick=100,
                       samples=[sample(10, 2, 20, 50)])
        before = self.collector.observe([existing], generated_requests=2, generated_passengers=3)
        self.assertEqual(self.collector.capture_births([row(0, created=100, tick=100)]), [0])
        result = self.collector.observe([existing, row(0, created=100, tick=100)],
                                        generated_requests=2, generated_passengers=3)
        for key in ("total_vehicle_mileage_miles", "total_vacant_time_seconds", "total_energy_kwh",
                    "served_passengers", "waiting_time_samples"):
            self.assertEqual(result[key], before[key])
        self.assertEqual(self.collector.taxi_ids, [0, 1])
        self.assertEqual(self.collector.active_taxi_ids, [0, 1])
        self.assertEqual(result["initial_pool_size"], 1)
        self.assertEqual(result["created_vehicle_count"], 1)
        self.assertEqual(result["total_registered_vehicle_count"], 2)
        self.assertEqual(result["active_vehicle_count"], 2)
        self.assertEqual(result["peak_active_vehicle_count"], 2)
        self.assertEqual(result["retired_vehicle_count"], 0)

    def test_birth_batch_validation_is_atomic_and_rejects_missing_first_step(self):
        self.collector.observe([row()], baseline=True)
        before = deepcopy(self.collector.fleet_summary)
        with self.assertRaisesRegex(ValueError, "birth counters must be zero"):
            self.collector.capture_births([row(0, created=10, tick=10),
                                          row(2, distance=10, created=10, tick=11)])
        self.assertEqual(self.collector.fleet_summary, before)
        self.assertEqual(self.collector.taxi_ids, [1])
        with self.assertRaisesRegex(ValueError, "creation tick"):
            self.collector.capture_births([row(0, created=10, tick=11)])
        with self.assertRaisesRegex(ValueError, "already registered"):
            self.collector.capture_births([row(0), row(1)])
        self.assertEqual(self.collector.taxi_ids, [1])
        self.assertTrue(self.collector.observe([row(distance=12)])["available"])

    def test_retirement_keeps_final_mileage_energy_waits_and_service_after_native_removal(self):
        self.collector.observe([row(created=0, tick=0)], baseline=True)
        self.collector.capture_births([row(0, created=20, tick=20)])
        onboard = row(0, distance=50, empty=10, vacant=12, energy=0.1, created=20, tick=60,
                      samples=[sample(10, 3, 30)])
        self.collector.observe([row(created=0, tick=60), onboard])
        terminal = row(0, distance=1609.344, empty=100, vacant=12, energy=0.4, created=20, tick=100,
                       retired_tick=100, samples=[sample(10, 3, 30, 90)])
        self.assertEqual(self.collector.retire_taxis([terminal]), [0])
        terminal["transitMetrics"]["distanceMeters"] = 1e6
        self.assertEqual(self.collector.active_taxi_ids, [1])
        self.assertEqual(self.collector.taxi_ids, [0, 1])
        result = self.collector.observe([row(distance=100, empty=100, vacant=600, energy=0.2,
                                            created=0, tick=1000)],
                                        generated_requests=2, generated_passengers=4)
        self.assertTrue(result["available"])
        self.assertAlmostEqual(result["total_vehicle_mileage_miles"], 1 + 100 / 1609.344)
        self.assertAlmostEqual(result["total_deadhead_mileage_miles"], 200 / 1609.344)
        self.assertEqual(result["total_vacant_time_seconds"], 612)
        self.assertAlmostEqual(result["total_energy_kwh"], 0.6)
        self.assertEqual(result["served_passengers"], 3)
        self.assertEqual(result["completed_requests"], 1)
        self.assertEqual(result["service_rate_percent"], 75)
        self.assertEqual(result["average_waiting_time_seconds"], 30)
        self.assertEqual(result["waiting_time_samples"][0]["status"], "completed")
        self.assertEqual(result["active_vehicle_count"], 1)
        self.assertEqual(result["retired_vehicle_count"], 1)
        frozen = self.collector.final_fleet_records[0]
        self.assertEqual(frozen["transitMetrics"]["snapshotTick"], 100)
        self.assertEqual(frozen["transitMetrics"]["distanceMeters"], 1609.344)
        frozen["transitMetrics"]["distanceMeters"] = 0
        self.assertEqual(self.collector.final_fleet_records[0]["transitMetrics"]["distanceMeters"], 1609.344)

    def test_all_retired_fleet_remains_available_and_peak_uses_native_lifetimes(self):
        collector = MicrotransitMetricsCollector()
        collector.capture_births([row(0, created=0, tick=0)])
        # Discovery order differs from native lifetime order: the first taxi
        # already retired when the second was born, but its row arrives later.
        collector.capture_births([row(2, created=20, tick=20)])
        collector.retire_taxis([row(0, distance=50, vacant=5, created=0, tick=10, retired_tick=10)])
        collector.retire_taxis([row(2, distance=70, vacant=7, created=20, tick=30, retired_tick=30)])
        result = collector.observe([])
        self.assertTrue(result["available"])
        self.assertEqual(result["fleet_size"], 2)
        self.assertEqual(result["initial_pool_size"], 0)
        self.assertEqual(result["created_vehicle_count"], 2)
        self.assertEqual(result["active_vehicle_count"], 0)
        self.assertEqual(result["peak_active_vehicle_count"], 1)
        self.assertEqual(result["retired_vehicle_count"], 2)
        self.assertAlmostEqual(result["total_vehicle_mileage_miles"], 120 / 1609.344)
        self.assertEqual(result["total_vacant_time_seconds"], 12)
        self.assertEqual(collector.observe([]), result)
        self.assertEqual(len(collector.final_fleet_records), 2)

    def test_retirement_requires_terminal_native_evidence_and_is_atomic(self):
        collector = MicrotransitMetricsCollector()
        collector.capture_births([row(0, created=5, tick=5), row(2, created=5, tick=5)])
        good = row(0, created=5, tick=20, retired_tick=20)
        for bad in (row(2, created=5, tick=20),
                    row(2, created=5, tick=30, retired_tick=20),
                    row(2, created=5, tick=20, retired_tick=20, samples=[sample(10, 1, 10)]),
                    row(2, created=5, tick=20, retired_tick=20, samples=[sample(10, 1, 10, 25)])):
            with self.assertRaises(ValueError):
                collector.retire_taxis([good, bad])
            self.assertEqual(collector.active_taxi_ids, [0, 2])
            self.assertEqual(collector.fleet_summary["retired_vehicle_count"], 0)
        reserved = row(2, created=5, tick=20, retired_tick=20)
        reserved["toBoard"] = [10]
        with self.assertRaisesRegex(ValueError, "reservations"):
            collector.retire_taxis([reserved])
        collector.retire_taxis([good])
        self.assertEqual(collector.retire_taxis([good]), [0])
        changed = row(0, created=5, tick=20, retired_tick=20, distance=1)
        with self.assertRaisesRegex(ValueError, "changed after retirement"):
            collector.retire_taxis([changed])
        self.assertFalse(collector.observe([changed, row(2)])["available"])
        self.assertTrue(collector.observe([row(2, created=5, tick=30)])["available"])
        self.assertFalse(collector.observe([])["available"])

    def test_native_pickup_journal_cannot_replace_completed_history(self):
        self.collector.observe([row()], baseline=True)
        self.collector.observe([row(samples=[sample(10, 1, 20, 50)])])
        replaced = self.collector.observe([row(samples=[sample(11, 1, 20, 50)])])
        self.assertFalse(replaced["available"])
        self.assertIn("journal changed", replaced["reason"])
        valid = self.collector.observe([row(samples=[sample(10, 1, 20, 50), sample(11, 1, 30, 60)])])
        self.assertTrue(valid["available"])
        self.assertEqual(valid["served_passengers"], 2)

    def test_registration_metadata_cannot_reclassify_existing_fleet(self):
        self.collector.register_taxis([1])
        with self.assertRaisesRegex(ValueError, "different birth metadata"):
            self.collector.register_taxis([1, 2], cohort="reactive", created_tick=100)
        self.assertEqual(self.collector.taxi_ids, [1])
        with self.assertRaisesRegex(ValueError, "cohort"):
            self.collector.register_taxis([2], cohort="unknown")
        with self.assertRaisesRegex(ValueError, "not been captured"):
            _ = self.collector.final_fleet_records


if __name__ == "__main__":
    unittest.main()
