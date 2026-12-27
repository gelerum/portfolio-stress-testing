# Historical replay: LKOH and SBMM

[Project overview](../../README.md) · [Replay implementation](../../examples/rebalance_replay.py) · [Coverage audit](archive-coverage-audit.md)

Does shifting from 80% to 60% LKOH reduce drawdown, and what does that cost in terminal wealth? This offline experiment applies five rules to the same archived price paths. It does not call the service, create a `RunReport` or simulate actual orders. SBMM is a priced instrument, not cash or a guaranteed return.

## Reproduce the comparison

Supply a local Market Data history file with both `moex.close.LKOH` and `moex.close.SBMM` for the six windows. The raw T-Invest archive is not included in Git. From the repository root:

```bash
out=$(mktemp -d)
PYTHONPATH=services/market-data uv run --project services/market-data --locked python examples/rebalance_replay.py \
  --archive services/market-data/data/market-history.json --output "$out/replay.json"
```

The console summarizes the 10 bp runs. JSON includes the common closes, `prices_sha256` per window, daily values relative to holding, trades, turnover and hypothesis checks. Keep this output private if the source terms restrict redistribution. Compare the input hashes before attributing a changed result to code. Two runs against the same local archive (`archive_through: 2026-12-01`) produced identical JSON bytes. This checks repeatability on one input, not access to historical vintages.

Without the archive, run the [synthetic tests](../../examples/test_rebalance_replay.py):

```bash
uv run --project services/simulation-engine --locked --extra rpc python -m pytest -q examples/test_rebalance_replay.py services/risk/test_risk.py
```

## Protocol

Reset to 1,000,000 RUB at 80% LKOH and 20% SBMM at the start of **each** non-overlapping half-year. Do not compound results across windows. Use only dates with both closes; do not fill missing marks or execute beyond the window. Each window must contain at least 100 common observations.

| Rule | When to rebalance |
| --- | --- |
| `hold` | Never; quantities stay fixed. |
| `upfront` | Move to 60/40 on the first common close. |
| `staggered` | Target 73⅓%, 66⅔% and 60% LKOH on common closes 1, 6 and 11. |
| `monthly` | Target 60/40 on the first common close of each calendar month. |
| `drift-band` | Target 60/40 initially, then reset if the previous common close indicates more than five percentage points of drift. Skip the signal if that close was not available before the execution day. |

The CLI uses `target-at-close`: the drift signal uses an earlier mark, but sizing assumes fractional quantities at the fill close. The optional fixed-order research path is not the CLI default. Charge 0, 10 or 30 basis points on **each** amount bought or sold, including the initial shift. Fees reduce wealth. Turnover counts both sides. Drawdown uses each rule's running peak, including initial capital before fees.

## Results

Six windows × five rules × three fee levels give 90 paths, not 90 independent samples. At **10 bp per side**, both differences below are upfront minus hold. A negative drawdown difference means a smaller drawdown. Amounts are rounded after subtraction.

| Window | Common closes | Terminal difference (RUB) | Drawdown difference (pp) | Highest terminal value |
| --- | ---: | ---: | ---: | --- |
| 2023 H2 | 130 | −53,381 | −2.46 | hold |
| 2024 H1 | 124 | +3,011 | −3.35 | monthly |
| 2024 H2 | 132 | +21,448 | −3.75 | drift-band |
| 2025 H1 | 123 | +43,237 | −4.74 | drift-band |
| 2025 H2 | 131 | +30,440 | −5.83 | drift-band |
| 2026 H1 | 160 | +59,092 | −6.96 | upfront |

- **H1:** upfront reduces maximum drawdown in at least four windows at 10 bp. Observed: **6/6**. It still finished behind hold in 2023 H2.
- **H2:** drift-band reduces turnover versus monthly in at least four windows at 10 bp. Observed: **4/6**. In 2026 H1 its turnover was approximately 569,000 RUB versus 518,000 RUB for monthly.
- **H3:** changing fees from 0 to 30 bp changes the terminal winner in at least one window, treating differences within 0.01 RUB as ties. Observed: **0/6**. Winners changed across windows, not across those fee endpoints.

Staggered finished ahead of upfront in two windows. These are descriptive checks, not significance tests. The selected pair and short sample do not establish rule superiority or an optimal threshold. There is no independent holdout here.

The [archive audit](archive-coverage-audit.md) identified 68 LKOH-only dates, all on weekends. Common weekend observations are retained. The comparison is price-only: no dividends, corporate-action reconstruction, taxes, spreads, liquidity constraints or verified fills. Availability dates do not establish an unrevised historical tape. A total-return backtest would require additional evidence.
