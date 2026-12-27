# LKOH/SBMM archive coverage

This audit describes the archive used for the [historical replay](rebalance-replay.md). The [saved date lists and hashes](artifacts/experiment-plan/archive-coverage.json) record 1,369 LKOH and 1,298 SBMM daily T-Invest marks, from 2022-01-03 through 2026-11-30. Each series had one revision without `published_at`. These observations are not an independent MOEX trading calendar.

| Window | Common | Common weekends | LKOH only | LKOH-only weekends | SBMM only |
| --- | ---: | ---: | ---: | ---: | ---: |
| 2023 H2 | 130 | 0 | 0 | 0 | 0 |
| 2024 H1 | 124 | 1 | 0 | 0 | 0 |
| 2024 H2 | 132 | 2 | 0 | 0 | 0 |
| 2025 H1 | 123 | 0 | 26 | 26 | 0 |
| 2025 H2 | 131 | 1 | 38 | 38 | 0 |
| 2026 H1 | 160 | 34 | 4 | 4 | 0 |

All 68 unmatched dates fell on weekends. This does not distinguish an ineligible session from no trades or a missing provider candle. Removing all weekends would also remove valid paired observations. Dates absent in both series are unclassified. The 2026-03-15 scenario uses a shared archive mark, not an independently confirmed main-session close.

## Cross-checks recorded in the experiment

**MOEX ISS.** The [saved queries and summary](artifacts/experiment-plan/iss-coverage.json) matched all 868 LKOH and 800 SBMM dates across these windows. The audit paginated daily candles to exhaustion and required non-null closes and positive volume. It used TQBR for LKOH, TQTF through 2026-06-19 and TQBR from 2026-06-22 for SBMM. All 68 unmatched dates persisted on those boards. The [full calendar](https://www.moex.com/s2119) returned HTTP 403. The only price difference over 0.005 RUB was LKOH on 2025-04-10: 6,375.50 RUB in the archive versus 6,393 RUB on ISS. The archive was not modified.

**Corporate actions.** [LUKOIL's dividend history](https://www.lukoil.com/InvestorAndShareholderCenter/Securities/Dividends) records distributions during the sample. The [ISS dividends API](https://iss.moex.com/iss/reference/921) returned subscription information. An empty [split response](https://iss.moex.com/iss/reference/57) does not establish that no events occurred. SBMM distributions, total-return entitlement dates and historical vintages remain unverified.

**Sensitivity.** The [paired results](artifacts/experiment-plan/iss-replay-sensitivity.json) replace only the disputed close in memory for 2025 H1. Across 30 pairs (five rules, three fee levels, two execution methods), the largest daily valuation change was 1,965.74 RUB per initial million. Terminal wealth, maximum drawdown, turnover and trade counts did not change. Drift-band retained the highest terminal value for all six fee/execution combinations. This checks one mark, not corporate-action adjustments.

## Audit commands

Run from the root with a local archive. The second command contacts ISS. Use a separately verified CA bundle if required by your environment; the original audit used a [public bundle](https://gu-st.ru/content/Other/doc/russiantrustedca.pem). Do not disable TLS verification.

```bash
archive=services/market-data/data/market-history.json
out=$(mktemp -d)
uv run --no-project python examples/archive_coverage_check.py "$archive"
uv run --no-project python examples/iss_coverage_check.py "$archive" \
  --ca-bundle /path/to/verified-ca.pem > "$out/iss-coverage.json"
PYTHONPATH=services/market-data uv run --project services/market-data --locked \
  python examples/iss_replay_sensitivity.py "$archive" "$out/iss-coverage.json"
```
