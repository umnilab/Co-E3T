"""Bounded bookkeeping for physical, prebooked-trip prepositioning.

This module never creates requests or moves vehicles. Event ordinals identify
the immutable, time-sorted demand list; native commands remain in TransitService.
"""
from __future__ import annotations

from bisect import bisect_right
import math


def validate_lookahead(value):
    try:
        seconds = float(value)
    except (TypeError, ValueError, OverflowError):
        raise ValueError("Reservation lookahead must be between 0 and 3600 seconds") from None
    if isinstance(value, bool) or not math.isfinite(seconds) or not 0 <= seconds <= 3600:
        raise ValueError("Reservation lookahead must be between 0 and 3600 seconds")
    return seconds


class ReservationLookahead:
    """One attempt per event, one future event per taxi; all holds expire."""

    policy = "physical_empty_prepositioning"

    def __init__(self, seconds=0, events=()):
        self.seconds = validate_lookahead(seconds)
        self.events = events
        self.times = [event["time_seconds"] for event in events]
        self.attempted = set()
        self.holds = {}  # taxi ID -> (event ordinal, desired elapsed seconds)
        self._no_idle = set()
        self._missing_positions = set()
        self.failure = None
        self.counts = {key: 0 for key in ("attempted", "successful", "failed", "released",
                      "released_late", "released_after_desired", "peak_active_holds")}
        self.max_release_delay_seconds = 0.0

    def assert_ready(self):
        if self.failure is not None:
            raise RuntimeError("Reservation repositioning previously failed; restart with a fresh simulator. " + self.failure)

    def upcoming(self, elapsed, horizon=None):
        if not self.seconds:
            return []
        first = bisect_right(self.times, elapsed + 1e-8)
        last = bisect_right(self.times, elapsed + self.seconds + 1e-8)
        return [(index, self.events[index]) for index in range(first, last)
                if index not in self.attempted and self.events[index]["mode"] == "taxi"
                and (horizon is None or self.times[index] < horizon)]

    def next_deadline(self, elapsed, horizon=None):
        """Only future window-entry deadlines: passed deadlines cannot spin."""
        if not self.seconds:
            return math.inf
        index = bisect_right(self.times, elapsed + self.seconds + 1e-8)
        for index in range(index, len(self.events)):
            event = self.events[index]
            if horizon is not None and event["time_seconds"] >= horizon:
                break
            if event["mode"] == "taxi" and index not in self.attempted:
                return event["time_seconds"] - self.seconds
        return math.inf

    def release(self, elapsed, available_ids):
        for taxi_id, (_, desired) in list(self.holds.items()):
            if desired <= elapsed + 1e-8:
                del self.holds[taxi_id]
                self.counts["released"] += 1
                # Unavailable can mean still moving, charging or otherwise busy;
                # never claim it arrived or override native charging/availability.
                self.counts["released_late"] += taxi_id not in available_ids
                delay = max(0.0, elapsed - desired)
                self.counts["released_after_desired"] += delay > 1e-8
                self.max_release_delay_seconds = max(self.max_release_delay_seconds, delay)

    def no_idle(self, event_index, *, missing_positions=False):
        self._no_idle.add(event_index)
        if missing_positions:
            self._missing_positions.add(event_index)

    def begin(self, event_index, taxi_id):
        self.assert_ready()
        if event_index in self.attempted or taxi_id in self.holds:
            raise RuntimeError("Reservation event or taxi is already assigned")
        # Commit the attempt before an uncertain native mutation. Never retry it.
        self.attempted.add(event_index)
        self.counts["attempted"] += 1

    def succeeded(self, event_index, taxi_id):
        self.holds[taxi_id] = (event_index, self.times[event_index])
        self.counts["successful"] += 1
        self.counts["peak_active_holds"] = max(self.counts["peak_active_holds"], len(self.holds))

    def failed(self, error):
        self.counts["failed"] += 1
        self.failure = str(error)[:500]

    def audit(self):
        return {"policy": self.policy, "lookahead_seconds": self.seconds,
                "enabled": self.seconds > 0, **self.counts,
                "active_holds": len(self.holds), "events_without_eligible_idle_taxi": len(self._no_idle),
                "events_with_missing_positions": len(self._missing_positions),
                "max_release_delay_seconds": self.max_release_delay_seconds,
                "failure": self.failure,
                "release_definition": "Hold expires at desired request time; released_late counts taxis unavailable then (including moving or charging).",
                "request_timing": "Requests are injected only at desired time; prepositioning does not alter native waiting clocks."}
