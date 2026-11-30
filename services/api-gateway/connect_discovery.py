"""Publish Scenario Discovery's test portfolio through the existing API Gateway."""
import argparse
import hashlib
import json
import os
import sys
import tempfile
from datetime import UTC, datetime
from pathlib import Path

import gateway

HERE = Path(__file__).resolve().parent
DISCOVERY = HERE.parent / "scenario-discovery"
sys.path.insert(0, str(DISCOVERY))
import run_scenarios as discovery


def build_catalog(path, demo):
    snapshot = discovery.load_portfolio(path)
    request = {"portfolio": snapshot, "mode": "demo" if demo else "llm"}
    if demo:
        request["news_pack"] = discovery.load_news(discovery.DEFAULT_NEWS, discovery.timestamp(snapshot["as_of"]))
        political = discovery.DEMO_EVENTS
    else:
        discovery.configure(DISCOVERY / "providers.local")
        political = discovery.political_events(discovery.global_markets())
    try:
        result = discovery.discover(request)
    except discovery.RetrievalUnavailable:
        discovery.update_snapshot()
        archive = HERE.parent / "news-parser/data/latest.json"
        result = discovery.discover({**request, "local_vector_search": True,
                                     "news_pack": discovery.load_news(archive, datetime.now(UTC))})

    portfolio = result["portfolio"]
    snapshot_id = portfolio["portfolio_snapshot_id"]
    cards = []
    events = [("portfolio", s["title"], s["description"]) for s in result["scenarios"]]
    events.extend(("global", title, "Учебный пример" if demo else "Событие рынка Polymarket") for title in political)
    for kind, title, reason in events:
        key = json.dumps([snapshot_id, kind, title], ensure_ascii=False).encode()
        cards.append({"id": hashlib.sha256(key).hexdigest(), "kind": kind, "title": title,
                      "reason": reason, "endDate": "не задан", "available": False})
    return {"portfolioSnapshotId": snapshot_id, "portfolioLabel": path.stem,
            "positionCount": len(portfolio["positions"]), "valuationDate": portfolio["as_of"][:10],
            "candidates": cards}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--demo", action="store_true", help="Учебные события без сети и LLM")
    parser.add_argument("--portfolio", type=Path, default=DISCOVERY / "examples/portfolios/oil_portfolio.xlsx")
    parser.add_argument("--export-only", action="store_true", help="Обновить каталог уже работающего шлюза")
    args = parser.parse_args()
    target = Path(os.getenv("SCENARIO_CATALOG_PATH", HERE / "data/discovery.json")).resolve()
    catalog = build_catalog(args.portfolio, args.demo)
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as stream:
        temp = Path(stream.name)
        stream.write(gateway._encode(catalog))
    try:
        temp.replace(target)
    finally:
        temp.unlink(missing_ok=True)
    print(f"Каталог обновлён: {len(catalog['candidates'])} сценариев.", flush=True)
    if not args.export_only:
        os.environ.update(GATEWAY_MODE="catalog", SCENARIO_CATALOG_PATH=str(target))
        gateway.main()


if __name__ == "__main__":
    main()
