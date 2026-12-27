# Adding a market data source

Start with the [catalog](catalog.py). Reuse a loader only if it preserves the source's units, publication rules and revisions. New response formats need an adapter in [loaders.py](loaders.py) and a compatible [archive refresh](history.py). A catalog entry alone does not populate history.

## Define the series

Illustrative entry for a single monthly release, not a live endpoint:

```python
from datetime import date

example = {
    'provider': 'example',
    'source_url': 'https://example.org/monthly-supply.csv',
    'description': 'Monthly average crude oil supply',
    'unit': 'million_bbl/day',
    'frequency': 'monthly',
    'published_at': date(2026, 2, 10),
    'params': {'column': 'supply'},
}
```

Use a stable ID such as `example.monthly_supply`. Specify the primary source and column, distinguish flows from totals and convert values to the declared unit. Monthly and quarterly observations use the first day of their period. Read credentials from the environment, never from the catalog.

## Parse and date observations

Keep transport separate from parsing. This example accepts an already downloaded, size-limited CSV body with ISO dates. It skips source missing-value markers, not numeric zeros.

```python
import csv
import io
from datetime import date


def parse_example(content, series):
    column = series['params']['column']
    reader = csv.DictReader(io.StringIO(content.decode('utf-8-sig')))
    if not {'date', column}.issubset(reader.fieldnames or []):
        raise ValueError('Missing date or value column')
    return [(date.fromisoformat(row['date']), float(row[column]))
            for row in reader if row[column] not in {'', '.'}]
```

For simple pairs, dispatch from `_load_points` and confirm `observation_available_at` gives the correct date. `load_observations` filters the period and checks duplicates and finite values on the generic path. Use more than a date/value pair where necessary:

- **Single release:** record `published_at` and check eligibility before the first publication. Do not treat the first day of a monthly period as its publication date.
- **Multiple releases:** preserve each release date and URL and select an eligible vintage at `as_of`, as for STEO.
- **Revisions and deletions:** keep validity intervals, including removed values. See `load_alfred_history` in [alfred_data.py](alfred_data.py).

## Acceptance checks

1. Compare a sample of values, units and dates against the primary source. Check `list_series()` and `get_market_data()` for identity, availability and attribution.
2. Test `check_coverage()` before and after release. For the illustration, expect `not_yet_published` on February 9 and `available` on February 10 if eligible rows exist. Check the Engine's separate next-midnight convention.
3. Test an empty period (`no_data_as_of`), duplicate dates or versions, `NaN`, infinities and a failed refresh. A failed refresh must not replace the previous archive.
4. Add a later revision and confirm that it cannot alter a historical selection before its availability. Check any derived values against the latest availability of all their inputs.
