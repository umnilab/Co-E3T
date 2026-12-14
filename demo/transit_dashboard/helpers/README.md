# Transit demo helpers

The application-specific Python extensions for `transit_dashboard` and
`transit_cosim` live here. Shared `models/` and `utils/` have been restored to
their repository versions; the independently requested road `trafficState` API
remains in `models/query_APIs/query_roads.py`.

| Local module | Responsibility |
| --- | --- |
| `client.py` | `TransitDemoClient` subclasses the shared client with observed-bus controls, six-seat/reactive taxi controls, long-running zone creation and reduced zone queries. |
| `launch.py` | Adds the verified native overlay to the demo's Java classpath while reusing shared launch configuration and process handles. |
| `transit.py`, `transit_cosim.py` | Dashboard and cosimulation orchestration. |
| `transit_routes.py`, `transit_intermodal.py`, `transit_journeys.py` | Road routes, bus connections and passenger journey transitions. |
| `transit_reservations.py`, `transit_reactive_fleet.py` | Pickup reservations and reactive feeder-fleet dispatch. |
| `transit_calibration.py`, `transit_patience.py`, `transit_observed.py` | Calibration profiles, passenger patience and observed bus replay. |
| `transit_metrics.py`, `transit_performance.py` | Service metrics and efficient state collection. |
| `transit_sites.py`, `transit_voronoi.py` | Stop selection and service-zone display geometry. |

Entry points use `TransitDemoClient` and the local `run_simulation_in_docker`.
These adapters do not monkey-patch shared classes or functions. Generic,
unchanged utilities such as configuration, simulator handles, routing APIs and
preview geometry are still imported from their existing packages. Demo-specific
API and launcher tests are under `demo/transit_dashboard/tests/`.

## Existing experiments and source identity

Relocation changes source paths and hashes. New runs fingerprint the local
helpers, including the client and launcher. A frozen native experiment must not
be resumed under a different source fingerprint. The default dashboard still
loads the recorded scenario settings; its source checks can report the relocated
implementation as an override of the historical calibrated reference. This
refactor does not establish a new native calibration.

The completed native outputs, calibration evidence, slides and recordings were
left unchanged. Pre-relocation source bytes and SHA-256 manifests are preserved
in `output/transit_dashboard_localization_20261207/`:

- `original_sources/` mirrors the original repository paths.
- `demo_sources_before.json` records the demo source snapshots.
- `transit_helpers_manifest.json`, `model_client_manifest.json` and
  `launcher_sources.json` document the shared-to-local moves.

The archived files identify the historical implementation; they are not an
alternative runtime or permission to mix old and new native-run results.

For the completed historical matching audit, use the explicit source archive:

```powershell
python -m demo.transit_dashboard.verify_matching_evidence `
  --source-archive output/transit_dashboard_localization_20261207/original_sources `
  --output output/new_matching_review.json
```

Choose a new output filename. Archive mode verifies the exact recorded source
hashes and identifies each archived file in the report; data and native-cache
checks remain strict. It cannot overwrite an existing report or write inside
the historical dataset/archive. The historical matching notebook uses the same
explicit source archive. The completed weekday comparison remains readable
without source-check exceptions.
