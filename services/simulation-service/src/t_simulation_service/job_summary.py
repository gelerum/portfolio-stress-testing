"""Operator-only aggregate of final outcomes in the async scenario queue."""

import json
import os

# Do not return request bytes, run IDs, portfolio identifiers, or planner details.
QUERY = """
    SELECT state, code, count(*)
    FROM scenario_jobs
    WHERE state IN ('complete', 'partial', 'blocked', 'failed')
    GROUP BY state, code
    ORDER BY state, count(*) DESC, code
"""


def summarize(store):
    with store.connect() as conn:
        conn.execute("SET TRANSACTION READ ONLY")
        rows = conn.execute(QUERY).fetchall()
    return {
        "scope": "retained_async_jobs",
        "finished": sum(count for _, _, count in rows),
        "outcomes": [{"state": state, "code": code or None, "count": count}
                     for state, code, count in rows],
    }


def main():
    import psycopg

    from .report_store import ReportStore

    try:
        summary = summarize(ReportStore(os.environ["POSTGRES_PASSWORD"]))
    except (KeyError, psycopg.Error):
        raise SystemExit("Cannot read scenario job summary from the run-results database") from None
    print(json.dumps(summary))


if __name__ == "__main__":
    main()
