# Risk measures

[calculate_risk.py](calculate_risk.py) is a Python dependency of Simulation Service, not a standalone container.

- `calculate_risk(start, values)` returns the largest loss from positive starting wealth as a fraction, floored at zero. It requires a nonempty finite path. A gain followed by a decline can produce a drawdown even if this measure is zero.
- `calculate_var(losses, confidence=0.95)` takes a nonempty sample of finite, nonnegative loss fractions with equal weights. It returns the first sorted observation whose cumulative share reaches the requested confidence, without interpolation. Use comparable events and horizons.

From the repository root:

```bash
uv run --project services/risk --locked python -c 'from calculate_risk import calculate_risk; print(calculate_risk(100, [95, 97]))'
```

The result `0.05` means a 5% loss from the start. A single `Run` can supply `worst_loss_from_initial` when it has initial and daily `portfolio_rub` values. It cannot infer a loss distribution from that trajectory. The optional [decision-report VaR](../../docs/model.md#historical-simulation) uses joint historical returns and reports RUB, not fractions.
