# Market Data

Market Data reads a local, versioned JSON archive and prepares inputs for a specified cutoff. It separates **when a value was observed** from **when that version became available**. Refreshing the main archive is an explicit provider operation. The [Engine](../simulation-engine/GUIDE.md) never contacts a data provider.

## Read paths

The internal [gRPC service](market_rpc.py) runs at `market-data-rpc:50057` under the `simulation` profile. See the [protobuf contract](../../proto/market_data/v1/market.proto).

| Method | Question answered |
| --- | --- |
| `CheckArchive` | Can the archive serve this date? This does not guarantee series coverage. |
| `CheckCoverage` | Do the requested datasets, units, lags and availability dates match? Returns the snapshot digest, baseline marks and requested exact lags for planning. |
| `PrepareSnapshot` | What bytes should the Engine execute? Simulation Service checks the digest against the applicable pin. |
| `EquityCloseMove` | Are two verified closes available for the requested move? Eligible gaps can enqueue recovery. |
| `ReferenceCapacity` | Are both verified capacity references available at the cutoff? This is not a general time-series query. |

Planning uses `MARKET_DATA_PROBE_TOKEN`; execution uses `MARKET_DATA_SNAPSHOT_TOKEN`. A coverage probe and a later read are separate requests. A digest mismatch must not silently change the inputs. The [Simulation Service](../simulation-service/README.md) requests one shared execution snapshot for the two market branches.

```mermaid
flowchart TD
    P[Source releases] -->|Explicit refresh| H[History loader]
    H -->|Atomic replacement| A[(Local JSON archive)]
    A --> R[As-of series selection]
    C[(Verified MOEX closes)] -->|Unpinned archive only| R
    R --> B[Dataset and lag bindings]
    B --> V[Snapshot and shared baseline marks]
    V -->|Coverage and digest| S[Scenario Agent]
    V -->|Execution bytes| T[Simulation Service]
```

[The Python API](api.py) accepts inclusive `YYYY-MM-DD` dates starting at `2022-01-01`. `list_series()` describes the catalog; `check_coverage()` returns counts and boundaries, not values; `get_market_data()` returns observations and provenance or an `error`. Run Python examples from `services/market-data` in its uv environment.

```python
from api import check_coverage, get_market_data, list_series

print(list_series())
print(check_coverage(['fred.brent_spot', 'cbr.usd_rub'], '2026-02-01', '2026-02-24'))
snapshot = get_market_data(['eia.steo.world_supply'], '2025-01-01', '2026-02-24')
if 'error' not in snapshot:
    print(snapshot['series']['eia.steo.world_supply']['observations'])
```

`available` means at least one observation, not sufficient data for a calculation. Other per-series results include `unknown_series`, `not_yet_published` and `no_data_as_of`. A missing archive or cutoff beyond `through` can return `history_unavailable`. Reads reuse the cached archive until replacement. The old [SQL schema](init.sql) is not the active archive, and legacy CSV snapshots are not interchangeable with it.

## Build Engine inputs

[The adapter](engine_snapshot.py) binds each `observed` alias to a dataset and unit. From `services/market-data`, with an existing archive and this example saved as `bindings.json`:

```json
{
  "hormuz_flow": {
    "dataset": "eia.hormuz_oil_flow",
    "unit": "million_bbl/day",
    "lags": [1],
    "carry_latest_hormuz": true
  }
}
```

```bash
uv run --locked python -m engine_snapshot bindings.json \
  --history-start 2022-01-01 --simulation-start 2026-02-27 --output engine-snapshot.json
```

Without `carry_latest_hormuz`, lag one requires an actual observation on the day before the start. With it, the latest published quarterly value can serve as an assumed daily baseline marked `carry:`. It is not a new daily measurement.

The snapshot cutoff is midnight UTC at the start. Date-only availability becomes the **following midnight UTC**. For paired MOEX/Brent returns, select a Brent mark strictly before each session and available by that session. Skip pairs without a new Brent observation. The adapter does not search for an earlier vintage in place of a later revision in the selected slice. The supported equity training path needs at least 30 pairs from 2024 onward; SBMM needs one return without Brent. Insufficient coverage is an error, not a reason to synthesize prices.

## Refresh and storage

Run the following operator commands from the repository root. They can contact external providers and replace local data. Preserve any research snapshot first. Configure `FRED_API_KEY` and `T_INVEST_TOKEN` using the [root template](../../.env.example). Use a verified `T_INVEST_CA_BUNDLE` for the T-Invest loader if required; do not disable TLS validation.

```bash
uv run --directory services/market-data --locked python -m history
uv run --directory services/market-data --locked python example.py
```

[History refresh](history.py) assembles data in memory before atomic replacement of `services/market-data/data/market-history.json`. A loader failure leaves the previous file intact. `--through YYYY-MM-DD` changes the end date; `--path` or `MARKET_DATA_HISTORY_PATH` selects the file. Paths after `--directory` are relative to the service directory. Compose mounts the archive directory from `MARKET_DATA_HISTORY_HOST_DIR`. Use a writable persistent mount for container refreshes; a disposable container's filesystem is not a backup.

`docker compose -f compose.yaml --profile tools run --rm market-data` is a one-shot catalog tool. The RPC server is a different process. For offline tests from the root:

```bash
PYTHONPATH="$PWD/proto" uv run --directory services/market-data --locked --extra rpc --with pytest python -m pytest -q
```

### Source-specific availability

| Source | Interpretation and limits |
| --- | --- |
| ALFRED Brent | Store revision validity intervals. Do not equate an observation date with its publication date. |
| EIA STEO | Select the latest eligible release. Monthly and quarterly values are dated at period start. |
| Bank of Russia | FX uses the effective date. [Key rate](https://www.cbr.ru/hd_base/KeyRate/) is the rate in force, not the announcement surprise. [OFZ zero-coupon curve](https://www.cbr.ru/hd_base/zcyc_params/) gives standard tenors, not a specific bond's price or coupon. [RUONIA](https://www.cbr.ru/hd_base/ruonia/dynamics/) has a separate publication date. |
| Public context | One dated release per series, not a history of all revisions. Earlier observations in that release are not necessarily known at earlier cutoffs. |

`cbr.key_rate`, `cbr.ruonia` and `cbr.ofz_zcyc.*` use annual percentage units: 16 means 16%, and 100 bp means 1 percentage point. Curve tenors range from three months to 30 years. Missing dates are not interpolated. Prefer an age-limited latest mark over a mandatory daily lag when appropriate. For the key rate and curve the row date is an assumed publication date, not proof against later revisions.

```bash
uv run --directory services/market-data --locked python -m history --rates-only
```

This produces a separate `data/cbr-rates-history.json` by default. Point `MARKET_DATA_HISTORY_PATH` at that file for rates-only reads. Missing series do not trigger live downloads.

### Public context

```bash
uv run --directory services/market-data --locked python -m history --public-context --missing-only
```

The [context catalog](public_context.py) defines 58 [ALFRED](https://alfred.stlouisfed.org/), 67 [EIA International](https://www.eia.gov/opendata/bulkfiles.php) and 16 [Eurostat](https://doi.org/10.2908/NRG_TI_OILM) series. Catalog entries are not proof of local coverage. `--missing-only` preserves existing series; omitting it refreshes the public subset. Neither operation advances `through`. A release too new for the archive requires an updated main archive. Missing values stay missing; explicit zeros remain zeros.

EU crude imports by partner are not a country's total exports. Annual production is a flow, not reserves or a daily shock response. FX, rates, credit spreads, volatility, energy prices and sector output can contextualize a hypothesis without providing an event-to-price model. Check the exact release, unit and frequency before binding a series. See [adding a source](SOURCE_TEMPLATE.md).

## Recover missing equity closes

`market-data-search` and `market-data-verify` support a restricted MOEX/TQBR close-pair request inside the archive horizon. The RPC enqueues work rather than fetching prices inline. A search worker records a candidate; a verifier independently rereads MOEX ISS over HTTPS and checks identity, board, currency, dates and values. Agreement publishes observations and both response hashes transactionally in a [SQLite WAL supplement](close_recovery.py). This is a second read of the same provider, not an independent price source.

Native observations take precedence. Pinned archives do not use the supplement. Recovery assumes next-day availability and cannot reconstruct an ISS revision history. The `market-close-recovery` volume retains jobs and verified observations. Jobs deduplicate by instrument and day, use expiring leases and bounded retries, and can reopen after a ten-minute delay following source failure. The original asynchronous run can retry coverage under the same ID. Check volume ownership when changing worker UID/GID. Mount a trusted `REQUESTS_CA_BUNDLE` for both workers if needed.

## Reference capacity pilot

[Web discovery](web_discovery.py) supports a narrow Maghreb–Europe technical capacity contract, not arbitrary web data. SearXNG helps locate a publication. The adapter checks official EIA PDF bytes, route, unit and extracted values against pinned expectations. It publishes the two editions together, not a snippet, an average or a measured gas flow.

Configure `SEARXNG_URL` and `SEARXNG_API_KEY` privately. Use HTTPS and pass the key by header, not URL. The default is `X-API-Key`; `SEARXNG_AUTH=bearer` supports a bearer proxy. To run the worker manually:

```bash
docker compose -f compose.yaml --profile data-discovery run --rm market-data-web-discovery
```

For a host run use `uv run --project services/market-data --locked python services/market-data/web_discovery.py --archive services/market-data/data/verified-references.sqlite3`. Set `MARKET_REFERENCE_ARCHIVE` consistently for readers. `api.get_reference_data('eia.maghreb_europe.reference_capacity', as_of)` reads the evidence. Compose shares `/market-recovery/verified-references.sqlite3` between the worker and RPC service.

A current capture is usable from the next UTC day, not the PDF's printed date. `--historical-eia` checks pinned Wayback captures from 2024-05-29 and 2025-07-07; historical availability starts after each capture. First capture evidence is retained. Missing references can trigger a background search with a cooldown after failure. Later evidence cannot fill an earlier cutoff. The report compares conditional quantities, not portfolio value.

## Geopolitical risk vintages

`gpr.global.daily` is Caldara and Iacoviello's daily Recent GPR (`GPRD`), an index of news coverage, not an event probability or asset return. See the [authors' release archive](https://github.com/iacoviel/iacoviel.github.io/tree/master/gpr_archive_files) and [source and CC BY 4.0 attribution](https://www.matteoiacoviello.com/gpr.htm). Imports are explicit. Use a copy of the archive and a new evidence directory:

```bash
uv run --directory services/market-data --locked python -m gpr_data \
  --archive data/market-history.json --release 20261116 --release 20261123
uv run --directory services/market-data --locked python -m gpr_evidence \
  --archive data/market-history.json --output data/gpr-evidence-audit
```

The release name and commit timestamp **do not prove publication**. [The importer](gpr_data.py) uses evidence of a matching public push to `master` or the first retrieval time. Eligibility starts the next UTC day and must fit within `through`. Commit-only evidence is insufficient. Reimporting unchanged bytes preserves earlier evidence; unexpected changes are rejected. The unversioned current release is not a historical substitute. `NoDataAsOf` is not zero risk.

[Evidence capture](gpr_evidence.py) records API responses, spreadsheets, hashes and row checks. Preserve the entire directory privately with the archive; recent events expire from the API. For older releases, [GH Archive verification](gpr_gharchive.py) checks a specified UTC hour against the push, first parent, changed path and Git blob. For example, after preparing a research copy at the indicated path:

```bash
uv run --directory services/market-data --locked python -m gpr_gharchive \
  --archive data/gpr-research-20261204/market-history-with-2022.json \
  --output data/gpr-20220224-replay --hour 2022-03-01T14 \
  --candidate 20220224=b741708861f96abee24af085381a0a1da15fa375 \
  --expected-shard-sha256 527bc4d39a0accb5ad7b17d68b6a5390f3332ae65f38b7fb4fe7eeda24c88a47
```

Use `--evidence-only` instead of `--archive` to inspect candidates without importing. Evidence includes the compressed shard hash, event line, commit response and spreadsheet, not the entire shard. Conflicting releases on one availability date require investigation. One hour of [GH Archive](https://www.gharchive.org/) cannot establish the absence of other releases. These records are not signed publication attestations or financial validation.
