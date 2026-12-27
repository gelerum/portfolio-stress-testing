# Historical event checkpoints

The [nine cases](v1/scenarios.json) correspond to entries 2–10 in the four-page historical validation brief (2022–2026). Each specifies an evaluation date, event, horizon, instrument, unit, required data and missing mechanisms. `existing_modules` lists potentially useful components, not a complete approved model. The [observations](v1/observations.json) preserve the supplied checkpoints, source references and caveats. They require independent verification against primary series.

Freeze the module version, calibration and snapshot at the evaluation cutoff before inspecting later prices. Treat the event as a stress condition. Compare every published checkpoint: wheat and nickel change direction within their horizons. Sparse checkpoints cannot reconstruct a daily path. Separate the modeled stress-minus-base effect from the instrument's realized total movement.

## Compare a supplied path

From the repository root, first list the cases. For the second command, supply a JSON file such as the flat nickel control below.

```bash
python3 services/review-agent/historical/compare.py
python3 services/review-agent/historical/compare.py --forecast forecast.json
```

```json
{
  "id": "indonesia-nickel-quota",
  "as_of": "2026-02-10",
  "instrument": "LME Nickel Cash",
  "unit": "USD/t",
  "prices": {"2026-02-10": 16980, "2026-02-11": 16980, "2026-02-17": 16980, "2026-05-11": 16980}
}
```

This is a constant-price control, not a model output. Replace it with an independently generated price level for every required date; extra dates are allowed. The utility computes cumulative returns relative to each series' own starting mark and errors in percentage points. The flat return is 0% versus about +11.63% in the supplied May 11 observation. Inspect the price fields to detect different starting levels.

Six `dated` cases permit preliminary comparisons. `approximate` blocks numerical comparison for KRE, Maersk B and MP Materials until exact sessions, distributions and corporate actions are reconciled in a new observation version. The wheat contract is September 2023 ZW. BTC needs an agreed daily close convention.

These entries are `historical` in the [event catalog](../scenarios/event-catalog.json). They do not count toward automatic review's executable-event minimum. The [review suites](../README.md) use synthetic inputs and predetermined expected values; adding historical evaluation requires the actual dated inputs and matching models.
