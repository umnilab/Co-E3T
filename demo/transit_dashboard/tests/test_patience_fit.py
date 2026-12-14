"""Frozen-trajectory screening is reproducible and does not fabricate service."""
import unittest

from demo.transit_dashboard.patience_fit import (
    extract_pilot, frozen_outcomes, screen_patience, weighted_cdf,
)


class PatienceFitTests(unittest.TestCase):
    def rows(self):
        return [{"journey_id": i+1, "key": str(i+1), "passengers": 1+(i % 3),
                 "waiting_seconds": (i+1)*30., "completed": True, "stage": "completed"}
                for i in range(20)] + [
                    {"journey_id": 21, "key": "21", "passengers": 4,
                     "waiting_seconds": None, "completed": False, "stage": "direct"}]

    def test_weights_and_discrete_zero_lateness_are_retained(self):
        cdf = weighted_cdf([0, 30, 60], [3, 1, 1], [0, 15, 30, 60])
        self.assertEqual(cdf.tolist(), [.6, .6, .8, 1.])

    def test_frozen_predictions_match_runtime_draws_and_keep_unfinished_denominator(self):
        rows = self.rows()
        screen = screen_patience(rows, .2, {"values_seconds": [0, 60, 120, 300],
            "counts": [4, 1, 3, 2]}, .55, weibull_shapes=[.1, 1, 5], lognormal_sigmas=[.5, 2])
        self.assertEqual(screen["status"], "screened_not_native_validated")
        self.assertEqual(screen["pilot_unfinished_passengers"], 4)
        self.assertEqual(screen["target_cdf"]["0"], .4)
        self.assertEqual(set(screen["best_by_family"]), {"fixed", "weibull", "lognormal"})
        for profile in screen["profiled_shapes"]:
            outcome = frozen_outcomes(rows, profile["best"]["policy"], .2)
            served = sum(row["passengers"] for row in outcome if row["would_complete_in_frozen_pilot"])
            self.assertEqual(served, profile["best"]["selected_passengers"])
            self.assertEqual(served / sum(row["passengers"] for row in rows), profile["best"]["service_rate"])
            self.assertFalse(outcome[-1]["would_complete_in_frozen_pilot"])

    def test_same_tick_pickup_wins_even_with_fractional_patience(self):
        row = {"journey_id": 1, "key": "1", "passengers": 1, "waiting_seconds": 10., "completed": True}
        self.assertTrue(frozen_outcomes([row], {"family": "fixed", "seconds": 9.1}, 1)[0]["would_complete_in_frozen_pilot"])
        self.assertFalse(frozen_outcomes([row], {"family": "fixed", "seconds": 9}, 1)[0]["would_complete_in_frozen_pilot"])

    def test_pilot_extraction_rejects_censored_patience_and_transfer_legs(self):
        result = {"configuration": {"step_size": .2, "service_strategy": {"mode": "door_to_door"},
                  "patience_policy": {"family": "disabled"}},
                  "journeys": {"journeys": [{"journey_id": 1, "passengers": 2, "stage": "completed",
                    "completion_tick": 50, "legs": [{"kind": "direct", "ready_tick": 10, "pickup_tick": 20}]}]}}
        rows, step = extract_pilot(result)
        self.assertEqual(step, .2)
        self.assertEqual(rows[0]["waiting_seconds"], 2)
        result["configuration"]["patience_policy"] = {"family": "fixed", "seconds": 100}
        with self.assertRaisesRegex(ValueError, "disabled"):
            extract_pilot(result)
        result["configuration"]["patience_policy"] = {"family": "disabled"}
        result["journeys"]["journeys"][0]["legs"][0]["kind"] = "access"
        with self.assertRaisesRegex(ValueError, "direct taxi leg"):
            extract_pilot(result)


if __name__ == "__main__":
    unittest.main()
