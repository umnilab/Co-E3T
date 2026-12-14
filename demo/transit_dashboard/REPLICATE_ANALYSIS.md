# Five-seed weekday analysis

The native runner is [`weekday_replicates.py`](weekday_replicates.py). It freezes
the selected scenario and varies only the native simulator seed over 40–44.
Demand and original-party patience seeds stay at 42 in every round, and each
door-to-door/connecting pair shares its native seed. It records
five completed 120-hour comparisons and mean/sample SD (`ddof=1`) for performance
and fleet metrics. It preserves the original seed-42 evidence read-only.
The paired native seed does not guarantee identical later random draws because
policy-specific event and fleet sequences may consume them differently. The
exact shared invariants are original demand, injection times and sampled
original-party patience budgets.

## Completed native-only comparison

All five pairs completed the 120-hour Monday–Friday horizon and passed the native
evidence audits on December 7, 2026. Each run used the same 1,560 original
passengers and the same sampled patience budgets. Results below are arithmetic
means and sample SD across simulator seeds 40–44; demand and patience seeds are
fixed at 42. The earlier joint-seed diagnostics are excluded.

| Metric | Door to door: mean ± SD | Connecting: mean ± SD |
|---|---:|---:|
| Total vehicle mileage (mi) | 13,435.67 ± 162.75 | 9,045.93 ± 72.81 |
| Served original passengers | 850.80 ± 12.60 | 800.80 ± 4.38 |
| Service rate (%) | 54.54 ± 0.81 | 51.33 ± 0.28 |
| Completed-passenger waiting (min) | 20.06 ± 1.77 | 36.63 ± 0.27 |
| Deadhead mileage (mi) | 8,867.00 ± 106.34 | 5,654.91 ± 87.38 |
| Vacant time (vehicle-hours) | 2,043.58 ± 2.25 | 5,557.29 ± 33.24 |
| Net energy consumption (kWh) | 4,717.99 ± 53.54 | 3,158.55 ± 31.84 |

The paired connecting-minus-direct mileage difference is −4,389.74 ± 103.63 mi;
served passengers differ by −50.00 ± 16.60, service by −3.21 ± 1.06 percentage
points, and waiting by +16.57 ± 1.94 min. Fixed bus mileage and energy are excluded.
The connecting fleet contains 55.80 ± 1.48 distinct taxis, versus 18 in every
baseline. Of served connecting-policy passengers, 30.30 ± 0.19% complete an
actual access–bus–egress chain. Recovery taxis are counted separately.

Calibration remains qualified. All five baseline service gaps satisfy the
3-percentage-point annual tolerance. Waiting Wasserstein-1 satisfies the
5-minute tolerance in three rounds; seed 41 is 7.70 min and seed 44 is 6.36 min.
Across all five seeds, waiting W1 is 5.56 ± 1.43 min. These misses are retained
without refitting or filtering. The earlier retrospective April–June service
gap of 3.63 percentage points also remains a qualification. Observed pickup
lateness and administrative noncompletion are proxies, not identified behavioral
patience or independent validation.

Full precision and provenance:
[summary CSV](../../output/transit_weekday_native_seeds40_44_20261207/summary.csv),
[per-seed CSV](../../output/transit_weekday_native_seeds40_44_20261207/per_seed.csv),
[passenger outcomes](../../output/transit_weekday_native_seeds40_44_20261207/passenger_outcomes.json),
and [registered plan](../../output/transit_weekday_native_seeds40_44_20261207/plan.json).

## Reproduce the analysis

After all five native pairs and their audits finish, collect passenger outcomes:

```powershell
.\output\metsr_live_venv\Scripts\python.exe -m demo.transit_dashboard.replicate_outcomes
```

The default analysis folder is `output/transit_weekday_native_seeds40_44_20261207`.
The runner requires this explicit folder and `--seed-mode native-only`:

```powershell
.\output\metsr_live_venv\Scripts\python.exe -m demo.transit_dashboard.weekday_replicates --work output/transit_weekday_native_seeds40_44_20261207 --seed-mode native-only --stage run --resume
```

Use `--work <folder>` for a compatible frozen native-only study. The earlier
joint-seed folder is excluded from final results. The analysis command is
read-only with respect to native evidence and writes only derived
`passenger_outcomes.json` and `passenger_outcomes.csv` into that study folder.
An explicit `--check-seed 42` creates a labeled one-seed check artifact; it
cannot produce a five-seed summary.

[`replicate_outcomes.py`](replicate_outcomes.py) verifies the plan, every bound
native-file hash, five passed audit proofs per pair (including actual native
launch seed/port properties), source fingerprints,
configuration and full simulation horizon. It also verifies identical actual
original demand and sampled patience budgets across all five rounds; matching
seed labels alone is insufficient. Actual completed taxi/bus lifecycle
samples must match every completed original leg. Each original passenger is
counted once as Direct, Connected, Recovery, Abandoned or Unfinished. A planned
connection or completed first mile alone does not count as a completed bus chain.
Unfinished passengers remain in the common-horizon denominator.

Shares and completed-wait CDFs are calculated within each seed and then averaged
equally across the five seeds. Waiting uses the existing original-journey metric:
`sum(pickup_tick - ready_tick) * step_size`, with party-size weights. No extra
transfer buffer is added. Annual service-gap and waiting-Wasserstein diagnostics
retain every seed and every failed check; they neither refit the law nor filter
the comparison.

Open [`notebooks/weekday_seed_comparison.ipynb`](notebooks/weekday_seed_comparison.ipynb)
after collection to verify every performance/fleet mean, sample SD and paired
difference SD independently from the CSV and native evidence. The notebook also
displays actual passenger paths, unpooled service rates, completed-wait CDFs and
calibration diagnostics. Its cells never launch a simulator.

Tests:

```powershell
.\output\metsr_live_venv\Scripts\python.exe -m unittest demo.transit_dashboard.tests.test_weekday_replicates demo.transit_dashboard.tests.test_replicate_outcomes
```
