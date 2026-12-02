"""Local-only Hormuz UI fixture. No live Registry approval or real market prices."""

import argparse
import hashlib
import json
from contextlib import ExitStack
from http.server import ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import grpc
from demo_portfolios import make_portfolios
from gateway import ScenarioClient, handler_for
from hormuz_decision import (
    FIRST,
    FLOW,
    MARK_DAY,
    MARKS,
    PORTFOLIO,
    REVIEW,
    SOURCE,
    TICKERS,
    encoded,
    fixture_archive,
)
from market_rpc import create_server as market_server
from scenario_runner import LIBRARY, load_suite
from scenario_workflow import ScenarioAgent
from scenario_workflow import create_server as planner_server
from simulation_engine.server import create_server as engine_server
from t_simulation_service.server import create_server as simulation_server


class FixtureStore:
    def __init__(self):
        self.rows = {}

    def save(self, key, payload):
        return self.rows.setdefault(key, payload) is payload

    def get(self, key):
        return self.rows.get(key)


def inputs(folder):
    suite, fixture = load_suite(REVIEW / "scenarios/hormuz-portfolio/v3/suite.json")
    base = suite["specification"]
    closure = base["drivers"]["closure_active"]
    base["drivers"]["closure_active"] = {"default": False}
    modules = [*suite["dependencies"], PORTFOLIO]
    history, portfolio, manifest, catalog = (
        folder / f"{name}.json"
        for name in ("history", "portfolio", "manifest", "catalog")
    )
    history.write_bytes(encoded(fixture_archive()))
    stamp = str(MARK_DAY) + "T20:00:00Z"
    portfolio.write_bytes(
        make_portfolios(
            {
                t: {
                    "close_rub": str(p),
                    "available_at": stamp,
                    "instrument_uid": "synthetic-" + t,
                    "source": SOURCE,
                }
                for t, p in MARKS.items()
            },
            stamp,
        )["oil"]
    )
    holdings = json.loads(portfolio.read_bytes())
    quantities = {p["ticker"]: float(p["quantity"]) for p in holdings["positions"]}
    for t in TICKERS:
        base["drivers"][f"quantity_{t}"] = {"default": quantities.get(t, 0)}
    latest = {
        "brent": {
            "dataset": "fred.brent_spot",
            "unit": "USD/bbl",
            "max_age_days": 7,
            "drivers": ["base_brent_usd"],
            "initial": ["brent_usd", "last_traded_brent_usd"],
        },
        "supply": {
            "dataset": "eia.steo.world_supply",
            "unit": FLOW,
            "max_age_days": 60,
            "drivers": ["world_baseline_supply"],
        },
        **{
            t: {
                "dataset": f"moex.close.{t}",
                "unit": "RUB/share",
                "max_age_days": 7,
                "drivers": [f"starting_asset_price_{t}"],
                "initial": [f"asset_price_{t}"],
            }
            for t in TICKERS
        },
    }
    bindings = {
        a: {"dataset": r["dataset"], "unit": r["unit"]}
        for a, r in fixture["series"].items()
    }
    bindings["hormuz_flow"].update(lags=[1], carry_latest_hormuz=True)
    title = "Ормуз: синтетический стресс-тест"
    description = "Локальная проверка: холд против одного переноса из LKOH в SBMM. Цены, лоты и шок условные."
    ident = "test-hormuz-decision"
    entry = {
        "scenario_id": ident,
        "kind": "portfolio",
        "title": title,
        "description": description,
        "source": SOURCE,
        "source_ids": [SOURCE],
        "assumptions": ["Лоты и котировки синтетические."],
        "portfolio_snapshot_id": holdings["portfolio_snapshot_id"],
        "portfolio_sha256": hashlib.sha256(portfolio.read_bytes()).hexdigest(),
        "base": base,
        "stress_drivers": {"closure_active": closure},
        "history_start": str(FIRST),
        "bindings": bindings,
        "modules": modules,
        "market_baselines": latest,
        "rebalance": {
            "sell_ticker": "LKOH",
            "buy_ticker": "SBMM",
            "target_weight_bp": 2000,
            "fee_bp": 10,
            "sell_lot": 1,
            "buy_lot": 1,
        },
    }
    manifest.write_bytes(encoded({"schema_version": 1, "scenarios": [entry]}))
    catalog.write_bytes(
        encoded(
            {
                "portfolioSnapshotId": entry["portfolio_snapshot_id"],
                "portfolioLabel": "Демопортфель",
                "valuationDate": str(MARK_DAY),
                "positionCount": len(quantities),
                "candidates": [
                    {
                        "id": ident,
                        "title": title,
                        "reason": description,
                        "available": True,
                        "endDate": base["timeline"]["end"],
                    }
                ],
            }
        )
    )
    return history, portfolio, manifest, catalog, modules


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--custom-oil-archive", type=Path,
                        help="Exercise the custom path with the archived Brent acceptance inputs and fixture Registry")
    args = parser.parse_args()
    registry_pb = grpc.protos("module_registry/v1/registry.proto")
    with ExitStack() as stack:
        folder = Path(stack.enter_context(TemporaryDirectory()))
        history, portfolio, manifest, catalog, modules = inputs(folder)
        if args.custom_oil_archive:
            evidence = Path(__file__).resolve().parents[1] / "docs/research/artifacts/rebalance-acceptance"
            portfolio.write_bytes((evidence / "portfolio.json").read_bytes())
            doc = json.loads((evidence / "manifest.json").read_bytes())
            entry = doc["scenarios"][0]
            entry["custom_oil_supply"] = True
            doc["scenarios"].append({
                **entry,
                "scenario_id": "fixture-oil-comparison-725",
                "title": "Нефтяной шок −7,25% (тестовый вариант)",
                "description": "Операторский вариант для проверки сравнения, не продуктовый допуск.",
                "assumptions": ["Проверочный шок предложения нефти −7,25%."],
                "stress_drivers": {"supply_ratio": {"default": .9275}},
                "custom_oil_supply": False,
            })
            manifest.write_bytes(encoded(doc))
            modules = entry["modules"]
            history = args.custom_oil_archive.resolve(strict=True)
        stack.enter_context(
            patch.dict("os.environ", {"MARKET_DATA_HISTORY_PATH": str(history)})
        )

        class TestRegistry:
            def Resolve(self, request, **_):
                for ref in modules:
                    if (
                        request.ref.id,
                        request.ref.version,
                        request.ref.sha256.hex(),
                    ) == (ref["id"], ref["version"], ref["sha256"]):
                        raw = (
                            LIBRARY / f"{ref['id']}.v{ref['version']}.yaml"
                        ).read_bytes()
                        return registry_pb.ModuleVersion(
                            ref=request.ref,
                            yaml=raw,
                            status=registry_pb.DEVELOPER_APPROVED,
                        )
                raise ValueError("not in fixture")

        def start(server):
            port = server.add_insecure_port("127.0.0.1:0")
            server.start()
            stack.callback(lambda: server.stop(0).wait())
            return stack.enter_context(grpc.insecure_channel(f"127.0.0.1:{port}"))

        engine = grpc.services("engine_rpc/v1/engine.proto").SimulationEngineStub(
            start(engine_server("E" * 32))
        )
        market = grpc.services("market_data/v1/market.proto").MarketDataStub(
            start(market_server("M" * 32, "Q" * 32))
        )
        planner = start(
            planner_server(
                ScenarioAgent(
                    None,
                    portfolio,
                    manifest,
                    "A" * 32,
                    None,
                    market=market,
                    probe_token="Q" * 32,
                    plan_token="P" * 32,
                )
            )
        )
        runner = start(
            simulation_server(
                TestRegistry(),
                engine,
                "S" * 32,
                "R" * 32,
                "E" * 32,
                store=FixtureStore(),
                market=market,
                market_token="M" * 32,
                planner=grpc.services(
                    "result_delivery/v1/report.proto"
                ).ScenarioPlannerStub(planner),
                plan_token="P" * 32,
                gateway_token="G" * 32,
            )
        )
        client = ScenarioClient(
            planner, "A" * 32, runner_channel=runner, runner_token="G" * 32
        )
        discovery, portfolio_source = None, portfolio
        if args.custom_oil_archive:
            from gateway import DiscoveryClient
            from portfolio_client import PortfolioClient
            from portfolio_rpc import create_server as portfolio_server

            portfolio_source = PortfolioClient(start(portfolio_server(portfolio, "H" * 32)), "H" * 32)
            # Use the real catalog adapter and exercise its explicitly offline, vetted-only mode.
            offline = stack.enter_context(grpc.insecure_channel("127.0.0.1:0"))
            discovery = DiscoveryClient(offline, "D" * 32, portfolio_source, client)
        with ThreadingHTTPServer(
            ("127.0.0.1", args.port),
            handler_for(client, catalog, discovery, portfolio_path=portfolio_source),
        ) as http:
            print(
                f"Test-only fixture Registry at http://127.0.0.1:{http.server_port}",
                flush=True,
            )
            http.serve_forever()


if __name__ == "__main__":
    main()
