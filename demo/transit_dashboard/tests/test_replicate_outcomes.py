"""Independent path/denominator tests for the read-only outcomes postprocessor."""
import copy
import math
import unittest
from unittest.mock import patch
from pathlib import Path
from demo.transit_dashboard import replicate_outcomes as analysis
from demo.transit_dashboard.replicate_outcomes import classify_scenario, aggregate_rows, CDF_MINUTES


def fixture():
    originals, taxi_samples, bus_samples = [], [], []
    request = 1
    for journey_id, kinds, passengers in ((1, ("direct",), 1), (2, ("access", "bus", "egress"), 4),
                                          (3, ("access", "recovery"), 2)):
        legs, previous_completion = [], 0
        for i, kind in enumerate(kinds):
            ready = previous_completion
            pickup, completion = ready+100, ready+200
            mode = "bus" if kind == "bus" else "taxi"
            leg = {"kind": kind, "mode": mode, "request_id": request, "ready_tick": ready,
                   "generation_tick": ready, "pickup_tick": pickup, "completion_tick": completion,
                   "origin": "O" if i == 0 else f"S{i}",
                   "destination": "D" if i == len(kinds)-1 else f"S{i+1}"}
            sample = {"requestId": request, "passengers": passengers, "generationTick": ready,
                      "pickupTick": pickup, "completionTick": completion}
            if mode == "bus":
                leg.update(bus_id=9, observed_run_id="observed", line_id="line")
                sample.update(observedRunId="observed", routeName="line")
                bus_samples.append(sample)
            else:
                taxi_samples.append(sample)
            legs.append(leg)
            request += 1
            previous_completion = completion
        originals.append({"journey_id": journey_id, "origin": "O", "destination": "D", "passengers": passengers,
            "stage": "completed", "completion_tick": previous_completion, "fallback_after_access": "recovery" in kinds,
            "legs": legs, "plan": {"mode": "intermodal"}})
    originals += [{"journey_id": 4, "passengers": 5, "stage": "abandoned", "completion_tick": None,
                   "legs": [{"kind": "bus", "completion_tick": None}]},
                  {"journey_id": 5, "passengers": 6, "stage": "egress", "completion_tick": None,
                   "legs": [{"kind": "access", "completion_tick": 200}, {"kind": "bus", "completion_tick": 400},
                            {"kind": "egress", "completion_tick": None}]}]
    result = {"configuration": {"step_size": 1}, "journeys": {
        "journeys": originals, "generated_passengers": 18, "generated_requests": 5,
        "served_passengers": 7, "completed_requests": 3, "abandoned_passengers": 5, "abandoned_requests": 1,
        "incomplete_requests": 2, "completed_intermodal_requests": 1, "service_rate_percent": 700/18,
        "average_waiting_time_seconds": (100*1 + 300*4 + 200*2)/7}}
    return result, [{"taxiId": 8, "transitMetrics": {"pickupSamples": taxi_samples}}], [
        {"busId": 9, "transitMetrics": {"pickupSamples": bus_samples}}]


class OriginalPassengerOutcomeTests(unittest.TestCase):
    def test_actual_completed_paths_count_original_passengers_once(self):
        args = fixture()
        before = copy.deepcopy(args)
        row = classify_scenario(*args)
        self.assertEqual(row["counts"], {"Direct": 1, "Connected": 4, "Recovery": 2, "Abandoned": 5, "Unfinished": 6})
        self.assertAlmostEqual(row["actual_bus_share_of_served_percent"], 400/7)
        self.assertAlmostEqual(row["percent_of_generated"]["Connected"], 400/18)
        self.assertEqual(row["requests"]["Connected"], 1)
        self.assertEqual(len(row["completed_native_leg_evidence"]), 3)
        self.assertEqual(args, before)

    def test_completed_cdf_uses_original_party_weights_and_all_actual_leg_waits(self):
        row = classify_scenario(*fixture())
        self.assertEqual(len(row["completed_wait_cdf_percent"]), 121)
        self.assertEqual(row["completed_wait_cdf_percent"][0], 0)
        self.assertAlmostEqual(row["completed_wait_cdf_percent"][2], 100/7)
        self.assertAlmostEqual(row["completed_wait_cdf_percent"][4], 300/7)
        self.assertEqual(row["completed_wait_cdf_percent"][5], 100)
        self.assertEqual(row["completed_wait_over_120_minutes_percent"], 0)

    def test_planned_connection_or_partial_bus_ride_is_not_a_completed_bus_chain(self):
        row = classify_scenario(*fixture())
        # The completed direct party was labeled intermodal in its plan, while
        # the unfinished party already completed its bus ride. Neither joins4.
        self.assertEqual(row["counts"]["Connected"], 4)
        self.assertEqual(row["counts"]["Direct"], 1)
        self.assertEqual(row["counts"]["Unfinished"], 6)

    def test_missing_or_noncompleted_native_bus_sample_is_rejected(self):
        for mutate in (lambda sample: sample.update(completionTick=None),
                       lambda sample: sample.update(pickupTick=999),
                       lambda sample: sample.update(passengers=1),
                       lambda sample: sample.update(observedRunId="wrong")):
            args = fixture()
            mutate(args[2][0]["transitMetrics"]["pickupSamples"][0])
            with self.assertRaises(ValueError):
                classify_scenario(*args)
        args = fixture()
        args[2][0]["transitMetrics"]["pickupSamples"].clear()
        with self.assertRaises(ValueError):
            classify_scenario(*args)

    def test_completed_original_missing_last_leg_completion_is_rejected(self):
        args = fixture()
        args[0]["journeys"]["journeys"][1]["legs"][-1]["completion_tick"] = None
        with self.assertRaises(ValueError):
            classify_scenario(*args)

    def test_duplicate_original_and_duplicate_native_request_are_rejected(self):
        args = fixture()
        args[0]["journeys"]["journeys"].append(copy.deepcopy(args[0]["journeys"]["journeys"][0]))
        with self.assertRaises(ValueError):
            classify_scenario(*args)
        args = fixture()
        samples = args[1][0]["transitMetrics"]["pickupSamples"]
        samples.append(copy.deepcopy(samples[0]))
        with self.assertRaises(ValueError):
            classify_scenario(*args)

    def test_equal_seed_share_and_cdf_means_are_not_pooled(self):
        rows = []
        shares = (0, 25, 50, 75, 100)
        for seed, share in zip(range(40,45), shares):
            result = classify_scenario(*fixture())
            result["actual_bus_share_of_served_percent"] = share
            result["served_passengers"] = (seed-39)**3
            result["completed_wait_cdf_percent"] = [share]*len(CDF_MINUTES)
            rows.append({"seed": seed, "baseline": result, "intermodal": copy.deepcopy(result)})
        report = aggregate_rows(rows)
        for arm in ("baseline", "intermodal"):
            item = report[arm]["actual_bus_share_of_served_percent"]
            self.assertEqual(item["mean"], 50)
            self.assertAlmostEqual(item["sample_sd"], math.sqrt(1562.5))
            self.assertEqual(report[arm]["completed_wait_cdf_percent"][60], item)
            pooled = sum(row[arm]["served_passengers"]*share for row,share in zip(rows,shares))/sum(row[arm]["served_passengers"] for row in rows)
            self.assertNotAlmostEqual(item["mean"], pooled)

    def test_missing_seed_does_not_yield_a_partial_summary(self):
        row = classify_scenario(*fixture())
        with self.assertRaises(ValueError):
            aggregate_rows([{"seed": seed, "baseline": row, "intermodal": row} for seed in range(40,44)])

    def test_failed_calibration_checks_stay_in_five_seed_diagnostic_summary(self):
        package = {"validation": {"status": "passed"}, "inputs": {"all_year": {"sha256": "demand"},
                   "audit": {"path": "audit.json", "sha256": "hash"}}}
        def fake_read(path):
            if Path(path).name == "inputs_manifest.json": return package
            if Path(path).name == "audit.json": return {"scope": "annual"}
            return {"seed": int(Path(path).parents[1].name)}
        def fake_evaluate(result, audit, split):
            rate = .9 if result["seed"] == 40 else .55
            return {"service_rate": rate, "target_service_rate": .55, "service_absolute_gap": abs(rate-.55),
                    "waiting_wasserstein_seconds": 240, "passed": result["seed"] != 40}
        evidence = [{"seed": seed, "source_pair": str(Path(str(seed)))} for seed in range(40,45)]
        plan = {"reference": {"source_hashes": {"demand_model": "demand"}}}
        with patch.object(analysis, "read", side_effect=fake_read), patch.object(analysis, "sha", return_value="hash"), \
             patch("demo.transit_dashboard.weekday_experiment.evaluate", side_effect=fake_evaluate):
            report = analysis.calibration_diagnostics(plan, evidence, complete=True)
        self.assertEqual(len(report["per_seed"]), 5)
        self.assertEqual(report["failed_seed_ids"], [40])
        self.assertEqual(report["passed_seed_count"], 4)
        self.assertAlmostEqual(report["aggregate"]["service_rate_percent"]["mean"], 62)
        self.assertAlmostEqual(report["aggregate"]["absolute_service_gap_percentage_points"]["mean"], 7)


class FixedDemandAndPatienceTests(unittest.TestCase):
    def plan(self):
        config = {"simulation_seed": 42, "demand_seed": 42,
                  "patience_policy": {"family": "lognormal", "seed": 42}}
        return {"seeds": [40,41,42,43,44], "seed_mode": "native-only", "no_refit": True,
                "reference": {"configurations": {"baseline": copy.deepcopy(config), "intermodal": copy.deepcopy(config)}}}

    def patient_result(self):
        return {"journeys": {"journeys": [
            {"journey_id": i, "origin": "a", "destination": "b", "requested_seconds": 100*i,
             "passengers": i, "stage": "completed", "patience": {"model_version": "original_journey_cumulative_wait_v1",
             "key": str(i), "uniform_draw": .1*i, "budget_seconds": 1200*i}} for i in (1,2)]}}

    def test_only_native_seed_plan_is_accepted(self):
        analysis.validate_native_seed_plan(self.plan())
        for mutate in (lambda p: p.update(seed_mode="joint"), lambda p: p.update(no_refit=False),
                       lambda p: p["reference"]["configurations"]["baseline"].update(demand_seed=40),
                       lambda p: p["reference"]["configurations"]["intermodal"]["patience_policy"].update(seed=40)):
            plan = self.plan(); mutate(plan)
            with self.assertRaises(ValueError):
                analysis.validate_native_seed_plan(plan)

    def test_budget_identity_is_order_independent_and_excludes_realized_outcome(self):
        first = self.patient_result()
        second = copy.deepcopy(first)
        second["journeys"]["journeys"].reverse()
        second["journeys"]["journeys"][0]["stage"] = "abandoned"
        second["journeys"]["journeys"][0]["patience"]["total_wait_seconds_at_abandonment"] = 600
        self.assertEqual(analysis.original_patience_sha256(first), analysis.original_patience_sha256(second))

    def test_actual_budget_draw_or_original_demand_drift_changes_identity(self):
        source = self.patient_result()
        expected = analysis.original_patience_sha256(source)
        for mutate in (lambda j: j["patience"].update(budget_seconds=1201),
                       lambda j: j["patience"].update(uniform_draw=.10001),
                       lambda j: j.update(requested_seconds=101), lambda j: j.update(passengers=3),
                       lambda j: j.update(destination="c")):
            changed = copy.deepcopy(source); mutate(changed["journeys"]["journeys"][0])
            self.assertNotEqual(expected, analysis.original_patience_sha256(changed))

    def test_cross_round_actual_demand_and_budget_equality_is_mandatory(self):
        rows = [{"seed": seed, "paired_original_demand_sha256": "demand", "original_patience_sha256": "patience",
                 "injected_demand_sha256": "injected", "original_party_draws_sha256": "draws"}
                for seed in range(40,45)]
        proof = analysis.cross_round_identity(rows)
        self.assertEqual(proof["status"], "passed")
        self.assertEqual(proof["demand_seed"], 42)
        self.assertEqual(proof["patience_seed"], 42)
        for field in ("paired_original_demand_sha256", "original_patience_sha256", "injected_demand_sha256", "original_party_draws_sha256"):
            changed = copy.deepcopy(rows); changed[-1][field] = "changed"
            with self.assertRaises(ValueError):
                analysis.cross_round_identity(changed)
        with self.assertRaises(ValueError):
            analysis.cross_round_identity(rows[:4])
        with self.assertRaises(ValueError):
            analysis.cross_round_identity([*rows[:4], copy.deepcopy(rows[0])])


if __name__ == "__main__":
    unittest.main()
