"""Small phase timers for transit advances; no sampler or simulator mutation."""
from contextlib import contextmanager
from functools import wraps
import threading
import time


def timed_phase(name, *, advance=False):
    """Instrument an orchestration method without changing its return value."""
    def decorate(method):
        @wraps(method)
        def measured(self, *args, **kwargs):
            before = self.elapsed
            try:
                with self.performance.measure(name):
                    result = method(self, *args, **kwargs)
            finally:
                if advance:
                    self.performance.advanced(self.elapsed - before)
            if advance and isinstance(result, dict):
                result["performance"] = self.performance.snapshot()
            return result
        return measured
    return decorate


class TransitPerformance:
    """Nested named phases are reported separately, never summed as total time."""

    def __init__(self, clock=time.perf_counter):
        self._clock = clock
        self._lock = threading.Lock()
        self._phases = {}
        self._simulated_seconds = 0.0

    @contextmanager
    def measure(self, phase):
        started = self._clock()
        failed = False
        try:
            yield
        except BaseException:
            failed = True
            raise
        finally:
            elapsed = max(0.0, self._clock() - started)
            with self._lock:
                item = self._phases.setdefault(str(phase), {"wall_seconds": 0.0, "calls": 0, "failures": 0})
                item["wall_seconds"] += elapsed
                item["calls"] += 1
                item["failures"] += int(failed)

    def advanced(self, simulated_seconds):
        with self._lock:
            self._simulated_seconds += max(0.0, float(simulated_seconds))

    def snapshot(self):
        with self._lock:
            phases = {key: dict(value) for key, value in self._phases.items()}
            elapsed = self._simulated_seconds
        wall = phases.get("advance", {}).get("wall_seconds", 0.0)
        return {"simulated_seconds": elapsed, "advance_wall_seconds": wall,
                "simulation_seconds_per_wall_second": elapsed / wall if wall > 0 else None,
                "phases": phases,
                "definition": "Cumulative timed advance work, excluding browser pacing and user pauses. Nested phase times overlap; do not sum them. Native step includes the STEP response wait, and snapshot includes query RPCs and Python processing."}
