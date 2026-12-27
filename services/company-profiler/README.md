# Company Profiler

Discovery reads versioned instrument context over `company-profiler:50059`. The service owns a separate PostgreSQL database. [Selection](company_profile.py) checks instrument identity and availability at the requested time. A profile improves search context; it is not a calibrated exposure or permission to value a security.

## Metadata on a cache miss

A missing share or bond can enqueue an asynchronous MOEX ISS lookup without blocking Discovery. [The queue](profile_fetch.py) holds up to 256 jobs, deduplicates pending requests and backs off failed lookups for ten minutes. The external request uses the ticker, not the holding quantity, weight or account UID. Known instruments do not require another fetch on each read.

Automatic metadata may include a name, ISIN, type and, for bonds, maturity, face value and quoted coupon rate. This is not a payment calendar. `available_at` records retrieval, so a newly fetched profile is not backdated. If an additional trusted CA is required, mount a verified PEM read-only and set `COMPANY_PROFILER_MOEX_CA_BUNDLE` inside the container. Keep TLS verification enabled.

## Import reviewed factors

Configure `COMPANY_PROFILER_RPC_TOKEN` and `COMPANY_PROFILES_DB_PASSWORD` in the root environment. From the repository root, with a reviewed `profiles.json`:

```bash
docker compose -f compose.yaml --profile recommendations up -d --build company-profiler
docker compose -f compose.yaml --profile recommendations exec -T company-profiler .venv/bin/python -m import_profiles < profiles.json
```

Identical imports are repeatable. Changed content needs a new version; a conflict rejects the batch. Illustrative shape (replace the UID and timestamp with verified values):

```json
{
  "schema_version": 1,
  "profiles": [{
    "instrument_uid": "<portfolio instrument UID>",
    "ticker": "LKOH",
    "version": 1,
    "available_at": "2026-12-01T10:00:00+00:00",
    "source_url": "https://www.lukoil.com/Company/BusinessOperation",
    "factors": {"oil": "Crude production and exposure to export disruptions."}
  }]
}
```

Use the primary source and actual availability time. [Discovery factors](../scenario-discovery/src/scenario_discovery/scenarios/factors.py) define supported keys. Discovery adds profile text to retrieval and reranking queries and derives weights from positions. Without profile data it can use static mappings. The [ranking pilot](../../docs/research/company-profiler-ranking-pilot.md) did not establish a consistent improvement or measure retrieval recall.

Optional enrichment uses `ShareBy` to check a share UID and ticker and obtain its name. With an authorized `T_INVEST_TOKEN` in the root `.env`, run `PYTHONPATH=services/portfolio uv run --project services/company-profiler --locked python services/company-profiler/import_profiles.py --enrich < profiles.json > enriched.json`. The name is not available before its retrieval time. Operators still review factors and primary sources; automatic metadata is not a replacement for that review.
