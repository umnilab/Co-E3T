"""Independent statistical and run-eligibility regressions; no native execution."""
from __future__ import annotations

import copy
import hashlib
import json
import math
from pathlib import Path
import tempfile
import unittest

from demo.transit_dashboard.compare import build_comparison
from demo.transit_dashboard.tests.test_compare import native_result
from demo.transit_dashboard.weekday_replicates import (
    expected_configuration, summarize_comparisons, validate_completed_trial,
    audit_native_seed, validate_native_only_invariants,
)


SEEDS = (40, 41, 42, 43, 44)


def trial(seed=42, mode="door_to_door", *, passengers=10, mileage=30):
    """Two original parties, one completed and one abandoned, at a full horizon."""
    result = native_result(mode)
    settings = result["configuration"]
    settings.update(taxi_count=18, max_wait_seconds=86400, simulation_seed=seed,
                    demand_seed=seed, dispatch_interval_seconds=60, duration_seconds=432000,
                    service_date="2025-02-17", start_time="00:00:00", replay_interval_seconds=60,
                    patience_policy={"family": "lognormal", "seed": seed,
                                     "median_seconds": 1200., "sigma": 3.})
    result.update(simulation_seed=seed, elapsed_seconds=432000)
    report = result["journeys"]
    report["journeys"][0].update(passengers=1)
    report["journeys"][1].update(passengers=passengers-1, stage="abandoned")
    report.update(generated_passengers=passengers, served_passengers=1,
                  service_rate_percent=100/passengers, abandoned_requests=1,
                  stage_counts={"completed": 1, "abandoned": 1})
    result["microtransit"].update(total_vehicle_mileage_miles=mileage,
                                  total_deadhead_mileage_miles=0, total_energy_kwh=0)
    return result


def comparisons():
    counts = (2, 4, 10, 100, 1000)
    return {seed: build_comparison(trial(seed, passengers=counts[i], mileage=(i+1)*10),
                                  trial(seed, "intermodal", passengers=counts[i], mileage=(5-i)*10))
            for i, seed in enumerate(SEEDS)}


class ConfigurationAndEligibilityTests(unittest.TestCase):
    def test_joint_seed_variation_changes_only_three_seeds_and_never_mutates_reference(self):
        original = trial()["configuration"]
        before = copy.deepcopy(original)
        actual = expected_configuration(original, 40, "joint")
        wanted = copy.deepcopy(before)
        wanted.update(simulation_seed=40, demand_seed=40)
        wanted["patience_policy"]["seed"] = 40
        self.assertEqual(actual, wanted)
        self.assertEqual(original, before)
        actual["service_strategy"]["detour_ratio_limit"] = 9
        self.assertEqual(original, before)

    def test_native_only_preserves_demand_and_patience_seed(self):
        original = trial()["configuration"]
        actual = expected_configuration(original, 44, "native-only")
        wanted = copy.deepcopy(original)
        wanted["simulation_seed"] = 44
        self.assertEqual(actual, wanted)

    def test_seed42_reuse_is_exact_for_either_seed_plan(self):
        original = trial()["configuration"]
        for seed_mode in ("joint", "native-only"):
            with self.subTest(seed_mode=seed_mode):
                self.assertEqual(expected_configuration(original, 42, seed_mode), original)

    def test_invalid_seed_plan_and_non_integer_seed_are_rejected(self):
        original = trial()["configuration"]
        for seed, mode in ((42, "unknown"), (True, "joint"), (40.5, "joint"), ("40", "joint")):
            with self.subTest(seed=seed, mode=mode), self.assertRaises(ValueError):
                expected_configuration(original, seed, mode)

    def test_completed_native_result_accepts_legitimate_unserved_parties(self):
        result = trial()
        before = copy.deepcopy(result)
        validate_completed_trial(result, result["configuration"], result["source_hashes"], "door_to_door")
        self.assertEqual(result, before)
        self.assertEqual(result["journeys"]["incomplete_requests"], 1)

    def test_full_horizon_with_unfinished_passenger_is_retained_without_clearance(self):
        result = trial()
        result["journeys"]["journeys"][1]["stage"] = "direct"
        result["journeys"].update(abandoned_requests=0, stage_counts={"completed": 1, "direct": 1})
        before = copy.deepcopy(result)
        validate_completed_trial(result, result["configuration"], result["source_hashes"], "door_to_door")
        self.assertEqual(result, before)
        self.assertEqual(result["journeys"]["generated_passengers"], 10)
        self.assertEqual(result["journeys"]["served_passengers"], 1)
        self.assertEqual(result["journeys"]["service_rate_percent"], 10)

    def test_partial_preview_and_wrong_horizon_results_cannot_be_aggregated(self):
        original = trial()
        for fields in ({"at_horizon": False}, {"elapsed_seconds": 431999}, {"mode": "preview"},
                       {"native_version": 0}, {"elapsed_seconds": math.nan}):
            changed = copy.deepcopy(original)
            changed.update(fields)
            with self.subTest(fields=fields), self.assertRaises(ValueError):
                validate_completed_trial(changed, original["configuration"], original["source_hashes"], "door_to_door")

    def test_config_and_source_drift_prevents_old_seed42_reuse(self):
        original = trial()
        mutations = (
            lambda r: r["configuration"].update(taxi_count=19),
            lambda r: r["configuration"].update(demand_seed=41),
            lambda r: r["configuration"].update(replay_interval_seconds=None),
            lambda r: r["configuration"]["patience_policy"].update(sigma=2.9),
            lambda r: r["configuration"]["service_strategy"].update(detour_ratio_limit=1.6),
            lambda r: r["source_hashes"].update(orchestration="changed"),
            lambda r: r["source_hashes"].pop("native_patch"),
        )
        for mutation in mutations:
            changed = copy.deepcopy(original)
            mutation(changed)
            with self.subTest(changed=changed["configuration"]), self.assertRaises(ValueError):
                validate_completed_trial(changed, original["configuration"], original["source_hashes"], "door_to_door")


class IndependentSeedStatisticsTests(unittest.TestCase):
    def metric(self, result, name):
        return next(row for row in result["metrics"] if row["metric"] == name)

    def test_sample_sd_and_paired_difference_sd_use_seed_as_unit(self):
        source = comparisons()
        before = copy.deepcopy(source)
        report = summarize_comparisons(source)
        self.assertEqual(report["rounds"], 5)
        self.assertEqual(report["ddof"], 1)
        self.assertEqual(len(report["metrics"]), 14)
        row = self.metric(report, "total_vehicle_mileage_miles")
        self.assertEqual(row["unit"], "miles")
        for arm in ("baseline", "intermodal"):
            self.assertEqual(row[arm]["mean"], 30)
            self.assertAlmostEqual(row[arm]["sample_sd"], math.sqrt(250))
        self.assertEqual(row["paired_difference"]["mean"], 0)
        self.assertAlmostEqual(row["paired_difference"]["sample_sd"], math.sqrt(1000))
        self.assertEqual(len(row["per_seed"]), 5)
        self.assertEqual(source, before)

    def test_service_rates_are_equal_weight_seed_means_not_pooled_passengers(self):
        report = summarize_comparisons(comparisons())
        row = self.metric(report, "service_rate_percent")
        rates = (50, 25, 10, 1, .1)
        mean = sum(rates)/5
        sd = math.sqrt(sum((value-mean)**2 for value in rates)/4)
        self.assertAlmostEqual(row["baseline"]["mean"], mean)
        self.assertAlmostEqual(row["baseline"]["sample_sd"], sd)
        self.assertNotAlmostEqual(mean, 100*5/(2+4+10+100+1000))
        self.assertEqual(row["paired_difference"]["sample_sd"], 0)
        self.assertEqual(row["unit"], "%")
        self.assertEqual(row["difference_unit"], "percentage points")

    def test_net_energy_can_be_negative_without_clipping_or_discarding_seeds(self):
        source = comparisons()
        for i, seed in enumerate(SEEDS):
            row = next(row for row in source[seed]["metrics"] if row["metric"] == "total_energy_kwh")
            row.update(baseline=i-2, intermodal=i-3, difference=-1)
        report = summarize_comparisons(source)
        row = self.metric(report, "total_energy_kwh")
        self.assertEqual(row["baseline"]["mean"], 0)
        self.assertEqual(row["intermodal"]["mean"], -1)
        self.assertEqual(row["paired_difference"]["mean"], -1)
        self.assertEqual(row["paired_difference"]["sample_sd"], 0)
        self.assertAlmostEqual(row["baseline"]["sample_sd"], math.sqrt(2.5))

    def test_zero_measurements_are_real_values_with_zero_sd(self):
        source = comparisons()
        self.assertTrue(all(next(row for row in value["metrics"] if row["metric"] == "total_energy_kwh")["percent_change"] is None
                            for value in source.values()))
        report = summarize_comparisons(source)
        for metric in ("total_energy_kwh", "total_deadhead_mileage_miles", "created_vehicle_count", "retired_vehicle_count"):
            row = self.metric(report, metric)
            for arm in ("baseline", "intermodal", "paired_difference"):
                self.assertEqual(row[arm]["mean"], 0)
                self.assertEqual(row[arm]["sample_sd"], 0)

    def test_seed_order_does_not_change_results(self):
        source = comparisons()
        self.assertEqual(summarize_comparisons(source), summarize_comparisons(dict(reversed(list(source.items())))))

    def test_missing_extra_or_duplicate_expected_seeds_are_rejected(self):
        source = comparisons()
        missing = copy.deepcopy(source)
        missing.pop(44)
        extra = copy.deepcopy(source)
        extra[45] = copy.deepcopy(source[44])
        for candidate, seeds in ((missing, SEEDS), (extra, SEEDS), (source, (40,41,42,43,43))):
            with self.subTest(keys=list(candidate), seeds=seeds), self.assertRaises(ValueError):
                summarize_comparisons(candidate, expected_seeds=seeds)

    def test_missing_duplicate_and_extra_metric_ids_are_rejected(self):
        for mutation in (lambda rows: rows.pop(),
                         lambda rows: rows.append(copy.deepcopy(rows[0])),
                         lambda rows: rows.append({**rows[0], "metric": "unexpected_metric"})):
            source = comparisons()
            mutation(source[41]["metrics"])
            with self.assertRaises(ValueError):
                summarize_comparisons(source)


class ActualNativeSeedAuditTests(unittest.TestCase):
    def native_folder(self, text="RANDOM_SEED = 40\nNETWORK_LISTEN_PORT = 61234\n", port=61234):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        folder = Path(temporary.name)
        native = folder / "native"
        (native / "data").mkdir(parents=True)
        (native / "data/Data.properties").write_text(text, encoding="utf-8")
        (folder / "native_run.json").write_text(json.dumps({"simulation_directory": str(native), "port": port,
                                                          "image": "image@sha256:fixed", "start_tick": 0}), encoding="utf-8")
        return folder

    def test_actual_seed_and_port_are_bound_to_properties_bytes(self):
        folder = self.native_folder()
        proof = audit_native_seed(folder, 40)
        self.assertEqual(proof["status"], "passed")
        self.assertEqual(proof["native_seed"], 40)
        self.assertEqual(proof["native_port"], 61234)
        self.assertEqual(proof["properties_sha256"], hashlib.sha256(Path(proof["properties_path"]).read_bytes()).hexdigest())
        self.assertEqual(proof["native_run_sha256"], hashlib.sha256((folder/"native_run.json").read_bytes()).hexdigest())

    def test_wrong_actual_seed_rejected_even_when_metadata_expects_round(self):
        with self.assertRaises(ValueError):
            audit_native_seed(self.native_folder("RANDOM_SEED = 42\nNETWORK_LISTEN_PORT = 61234\n"), 40)

    def test_missing_duplicate_or_noninteger_native_properties_are_rejected(self):
        for text in ("NETWORK_LISTEN_PORT = 61234\n", "RANDOM_SEED=40\n",
                     "RANDOM_SEED=40\nRANDOM_SEED=40\nNETWORK_LISTEN_PORT=61234\n",
                     "RANDOM_SEED=40\nNETWORK_LISTEN_PORT=61234\nNETWORK_LISTEN_PORT=61234\n",
                     "RANDOM_SEED=40.0\nNETWORK_LISTEN_PORT=61234\n",
                     "RANDOM_SEED=forty\nNETWORK_LISTEN_PORT=61234\n"):
            with self.subTest(text=text), self.assertRaises(ValueError):
                audit_native_seed(self.native_folder(text), 40)

    def test_actual_port_must_match_the_recorded_native_instance(self):
        with self.assertRaises(ValueError):
            audit_native_seed(self.native_folder(port=60000), 40)

    def test_exact_cross_round_demand_injection_and_patience_invariants(self):
        pair = {"original_demand_sha256": "original", "trials": {
            "baseline": {"injected_demand_sha256": "injected"}, "intermodal": {"injected_demand_sha256": "injected"}}}
        patience = {"original_party_draws_sha256": "budgets"}
        reference = {"original_demand_sha256": "original", "injected_demand_sha256": "injected",
                     "original_party_draws_sha256": "budgets"}
        self.assertEqual(validate_native_only_invariants(pair, patience, reference), reference)
        for mutate in (lambda p,t: p.update(original_demand_sha256="changed"),
                       lambda p,t: p["trials"]["baseline"].update(injected_demand_sha256="changed"),
                       lambda p,t: p["trials"]["intermodal"].update(injected_demand_sha256="changed"),
                       lambda p,t: t.update(original_party_draws_sha256="changed")):
            p,t = copy.deepcopy(pair), copy.deepcopy(patience)
            mutate(p,t)
            with self.assertRaises(ValueError):
                validate_native_only_invariants(p,t,reference)

    def test_nonfinite_missing_boolean_and_string_values_never_become_zero(self):
        for field in ("baseline", "intermodal", "difference"):
            for value in (None, math.nan, math.inf, -math.inf, True, "1"):
                source = comparisons()
                source[43]["metrics"][0][field] = value
                with self.subTest(field=field, value=value), self.assertRaises(ValueError):
                    summarize_comparisons(source)
            source = comparisons()
            source[43]["metrics"][0].pop(field)
            with self.subTest(field=field, missing=True), self.assertRaises(ValueError):
                summarize_comparisons(source)

    def test_wrong_paired_difference_and_changed_units_are_rejected(self):
        for change in ({"difference": -999}, {"unit": "kilometers"}):
            source = comparisons()
            source[42]["metrics"][0].update(change)
            with self.subTest(change=change), self.assertRaises(ValueError):
                summarize_comparisons(source)


if __name__ == "__main__":
    unittest.main()
