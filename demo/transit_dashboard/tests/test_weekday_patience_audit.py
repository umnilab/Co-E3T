import copy
import json
from pathlib import Path
import tempfile
import unittest

from demo.transit_dashboard.audit_weekday_patience import audit_result, audit_pair, PatienceAuditError
from demo.transit_dashboard.helpers.transit_patience import sample_patience


class WeekdayPatienceAuditTests(unittest.TestCase):
    def fixture(self, kind="pending"):
        policy = {"family": "fixed", "seconds": 10, "seed": 42}
        def leg(identifier, kind, ready, generated, picked, completed):
            return {"request_id": identifier, "kind": kind, "mode": "bus" if kind == "bus" else "taxi",
                    "ready_tick": ready, "generation_tick": generated,
                    "pickup_tick": picked, "completion_tick": completed}
        legs = {
            "pending": [leg(101, "direct", 0, 0, None, None)],
            "transfer": [leg(101, "access", 0, 0, 10, 40)],
            "connecting": [leg(101, "access", 0, 0, 10, 40), leg(102, "bus", 40, 45, None, None)],
            "completed": [leg(101, "direct", 0, 0, 20, 200)],
            "tie": [leg(101, "direct", 0, 0, 50, 200)],
            "onboard": [leg(101, "direct", 0, 0, 20, None)],
        }[kind]
        abandoned = kind in {"pending", "transfer", "connecting"}
        end = 50 if kind == "pending" else 80
        journey = {"journey_id": 1, "origin": "A", "destination": "Z", "passengers": 2,
                   "generation_tick": 0, "requested_seconds": 0, "legs": legs,
                   "completion_tick": 200 if kind in {"completed", "tie"} else None,
                   "stage": "abandoned" if abandoned else "direct" if kind == "onboard" else "completed",
                   "patience": sample_patience(policy, 1), "abandoned_tick": end if abandoned else None}
        if abandoned:
            journey.update(abandonment_reason="passenger_patience_exhausted", abandonment_wait_ticks=50)
            journey["patience"].update(total_wait_seconds_at_abandonment=10, deadline_tick=end,
                                       expired_tick=end, observed_tick=end, cancellation_lateness_seconds=0)
            if kind != "transfer":
                journey["patience"]["native_cancellation"] = {
                    "confirmed": True, "native_response": {"status": "ok", "data": [
                        {"requestId": legs[-1]["request_id"], "status": "ok"}]}}
        settings = {"patience_policy": policy, "step_size": .2, "service_date": "2025-02-17",
                    "duration_seconds": 432000, "start_time": "00:00:00"}
        result = {"mode": "live", "at_horizon": True, "elapsed_seconds": 432000, "configuration": settings,
                  "source_hashes": {"network": "unchanged", "native_image": "unchanged"},
                  "bus_supply": {"bundle_sha256": "unchanged", "timetable_fallback_runs": 0,
                                 "daily": [{"date": "2025-02-" + str(day)} for day in range(17, 22)]},
                  "journeys": {"journeys": [journey], "generated_requests": 1, "generated_passengers": 2,
                               "patience_model": policy, "patience_abandoned_requests": int(abandoned),
                               "patience_abandoned_passengers": 2 * int(abandoned)}}
        export = {"state": {"mode": "live", "tick": 2160000, "seconds": 432000,
                            "demand": {"events": [{"origin": "A", "destination": "Z", "passengers": 2, "time_seconds": 0}]}}}
        pickups = [{"requestId": item["request_id"], "pickupTick": item["pickup_tick"],
                    "completionTick": item["completion_tick"], "passengers": 2}
                   for item in legs if item["pickup_tick"] is not None]
        journals = [{"transitMetrics": {"version": 1, "pickupSamples": pickups}}]
        return result, export, journals

    def test_waiting_transfer_and_onboard_time_cases(self):
        for kind in ("pending", "transfer", "connecting", "completed", "tie", "onboard"):
            with self.subTest(kind=kind):
                result = audit_result(*self.fixture(kind))
                self.assertEqual(result["status"], "passed")
                self.assertEqual(result["maximum_budget_overshoot_seconds"], 0)
                self.assertEqual(result["transfer_gap_abandonments"], int(kind == "transfer"))

    def test_forged_cached_wait_does_not_hide_overshoot(self):
        result, export, journals = self.fixture()
        result["journeys"]["journeys"][0]["abandoned_tick"] = 100
        with self.assertRaisesRegex(PatienceAuditError, "cumulative waiting exceeded"):
            audit_result(result, export, journals)

    def test_early_expiry_and_onboard_expiry_rejected(self):
        result, export, journals = self.fixture()
        result["journeys"]["journeys"][0]["abandoned_tick"] = 45
        with self.assertRaisesRegex(PatienceAuditError, "before its tolerance"):
            audit_result(result, export, journals)
        result, export, journals = self.fixture()
        journey = result["journeys"]["journeys"][0]
        journey["legs"][0]["pickup_tick"] = 50
        journey["abandoned_tick"] = 80
        journey["patience"].update(expired_tick=80, deadline_tick=80, observed_tick=80)
        journey["patience"].pop("native_cancellation")
        journals[0]["transitMetrics"]["pickupSamples"].append({"requestId": 101, "pickupTick": 50, "completionTick": None, "passengers": 2})
        with self.assertRaisesRegex(PatienceAuditError, "while onboard"):
            audit_result(result, export, journals)

    def test_cancellation_must_identify_the_actual_native_request(self):
        result, export, journals = self.fixture()
        receipt = result["journeys"]["journeys"][0]["patience"]["native_cancellation"]
        receipt["native_response"]["data"][0]["requestId"] = 999
        with self.assertRaisesRegex(PatienceAuditError, "different or failed request"):
            audit_result(result, export, journals)

    def test_canceled_request_cannot_appear_in_native_pickup_journal(self):
        result, export, journals = self.fixture()
        journals[0]["transitMetrics"]["pickupSamples"].append({"requestId": 101, "pickupTick": 51, "completionTick": 100})
        with self.assertRaisesRegex(PatienceAuditError, "native pickup journal"):
            audit_result(result, export, journals)

    def test_original_event_party_and_draw_are_bound(self):
        result, export, journals = self.fixture()
        export["state"]["demand"]["events"][0]["passengers"] = 3
        with self.assertRaisesRegex(PatienceAuditError, "original passengers"):
            audit_result(result, export, journals)
        result, export, journals = self.fixture()
        result["journeys"]["journeys"][0]["patience"].update(sample_patience(result["configuration"]["patience_policy"], "new-leg-key"))
        with self.assertRaisesRegex(PatienceAuditError, "original-party draw"):
            audit_result(result, export, journals)

    def test_delayed_generation_cannot_reset_the_original_wait_clock(self):
        result, export, journals = self.fixture()
        result["journeys"]["journeys"][0]["generation_tick"] = 20
        with self.assertRaisesRegex(PatienceAuditError, "original scheduled event"):
            audit_result(result, export, journals)

    def write_fixture(self, folder, values):
        folder.mkdir()
        for name, content in zip(("metrics.json", "experiment.json", "native_taxi_metrics.json"), values):
            (folder / name).write_text(json.dumps(content), encoding="utf-8")

    def test_pair_rejects_different_original_demand_despite_same_fixed_budget(self):
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)
            self.write_fixture(folder / "baseline", self.fixture())
            changed = self.fixture()
            changed[0]["journeys"]["journeys"][0]["origin"] = "OTHER"
            changed[1]["state"]["demand"]["events"][0]["origin"] = "OTHER"
            self.write_fixture(folder / "intermodal", changed)
            with self.assertRaisesRegex(PatienceAuditError, "identical original events"):
                audit_pair(folder)

    def test_pair_checks_common_inputs_and_identical_draws(self):
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)
            self.write_fixture(folder / "baseline", self.fixture())
            self.write_fixture(folder / "intermodal", self.fixture("connecting"))
            self.assertEqual(audit_pair(folder)["common_patience_budgets"], 1)
            path = folder / "intermodal/metrics.json"
            changed = json.loads(path.read_text())
            changed["source_hashes"]["native_image"] = "different"
            path.write_text(json.dumps(changed), encoding="utf-8")
            with self.assertRaisesRegex(PatienceAuditError, "fingerprints differ"):
                audit_pair(folder)


if __name__ == "__main__":
    unittest.main()
