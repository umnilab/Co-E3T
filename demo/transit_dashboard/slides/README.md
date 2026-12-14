# Demand forecast calibration slides

`output/demand_forecast_calibration.pptx` is a four-slide editable addendum:
the model and historical cohort, chronological validation against the weekday
mean baseline, and the subsequent service-week forecast. The existing historical
`Calibration.pptx` source is not changed.

The charts embed their data and source notes. The deck uses the mapped weekday
all-attempts report in `../baseline_data/weekday/demand_forecast.json`. That report
contains the forecast and holdout observations, definitions, source hashes and
metrics. Forecast dates follow the historical source period in July 2023.

## Rebuild

The deck builder uses the installed Presentations skill and its bundled
`@oai/artifact-tool` runtime. These are authoring tools, not dashboard dependencies.
Set `PRESENTATIONS_SKILL_DIR` to the skill directory, `RUNTIME_NODE_MODULES` to the
bundled Node packages, and `RUNTIME_PYTHON` to the bundled Python executable.
Run the bundled Node executable from the repository root:

```powershell
node demo/transit_dashboard/slides/src/build_demand_forecast.mjs `
  demo/transit_dashboard/baseline_data/weekday/demand_forecast.json `
  demo/transit_dashboard/slides/output/demand_forecast_calibration_updated.pptx
```

Choose a new output name. The finalizer validates the package, text layout and
fonts, native charts and their embedded data before delivering the deck. Renders
and validation receipts stay in the ignored `.build/` directory. Inspect every
render after changing the report or the slides.
