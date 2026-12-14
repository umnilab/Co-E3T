import math
import unittest

from demo.transit_dashboard.patience_analysis import (
    bounded_support_wasserstein_lower_bound, conditional_departure,
    describe_lognormal, hazard_per_second, survival)
from demo.transit_dashboard.helpers.transit_patience import patience_cdf


class PatienceAnalysisTests(unittest.TestCase):
    policy = {"family": "lognormal", "seed": 42, "median_seconds": 900, "sigma": 3}

    def test_analytic_curve_matches_runtime_exhaustion(self):
        for seconds in [0, .1, 60, 900, 3600, 86400, 432000]:
            self.assertAlmostEqual(1-survival(self.policy, seconds), patience_cdf(self.policy, seconds))
        self.assertEqual(survival(self.policy, 900), .5)

    def test_conditional_probability_and_hazard_are_distinct(self):
        self.assertAlmostEqual(conditional_departure(self.policy, 0, 300), patience_cdf(self.policy, 300))
        self.assertEqual(conditional_departure(self.policy, 900, 0), 0)
        short_interval = .01
        conditional = conditional_departure(self.policy, 900, short_interval)
        self.assertAlmostEqual(conditional/short_interval, hazard_per_second(self.policy, 900), places=7)
        self.assertNotAlmostEqual(conditional_departure(self.policy, 900, 300), 300*hazard_per_second(self.policy, 900), places=3)

    def test_heavy_tail_is_disclosed_without_truncation(self):
        report = describe_lognormal(self.policy)
        self.assertAlmostEqual(report["mean_seconds"]/3600, 22.50428282513045)
        self.assertGreater(report["quantiles_seconds"]["0.99"], 5*86400)
        self.assertGreater(report["tail_probabilities"][-1]["probability"], .019)
        self.assertLess(report["tail_probabilities"][-1]["probability"], .021)

    def test_new_median_rescales_all_budget_implications(self):
        alternative = {**self.policy, "median_seconds": 1200}
        original, changed = map(describe_lognormal, [self.policy, alternative])
        self.assertAlmostEqual(changed["mean_seconds"]/original["mean_seconds"], 4/3)
        for key in original["quantiles_seconds"]:
            self.assertAlmostEqual(changed["quantiles_seconds"][key]/original["quantiles_seconds"][key], 4/3)
        self.assertAlmostEqual(survival(alternative, 1200), .5)
        for seconds in [60, 300, 900, 7200, 432000]:
            self.assertAlmostEqual(survival(alternative, seconds*4/3), survival(self.policy, seconds))
        self.assertNotEqual(changed["conditional_examples"][0]["leave_next_five_minutes_probability"],
                            original["conditional_examples"][0]["leave_next_five_minutes_probability"])

    def test_invalid_durations_are_rejected(self):
        for value in [-1, math.inf, True]:
            with self.assertRaises(ValueError):
                survival(self.policy, value)
        with self.assertRaises(ValueError):
            conditional_departure(self.policy, 10, -1)

    def test_weighted_right_tail_bound_and_cap_dependence(self):
        from scipy.stats import wasserstein_distance
        values, weights = [0, 10, 30], [1, 2, 1]
        bound = bounded_support_wasserstein_lower_bound(values, weights, 15)
        self.assertEqual(bound, 3.75)
        self.assertAlmostEqual(bound, wasserstein_distance(values, [0, 10, 15], weights, weights))
        self.assertEqual(bounded_support_wasserstein_lower_bound(values, weights, 30), 0)
        with self.assertRaises(ValueError):
            bounded_support_wasserstein_lower_bound(values, [1], 15)


if __name__ == "__main__":
    unittest.main()
