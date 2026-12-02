"""Stage 3 fixture: one Market Data RPC snapshot per case, two durable reports per contrast.

Uses only the isolated ts-compose-check containers. Registry approval is seeded
with explicit test evidence; this is not a production admission or Discovery run.
"""

import argparse
import base64
import hashlib
import json
import math
import os
import subprocess
import sys
import tempfile
from copy import deepcopy
from datetime import date
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

import grpc

PREFIX = "ts-compose-check"
HERE = Path(__file__).resolve()
REMOTE = "/tmp/stage3-service-decisions.py"
CAPITAL = 1_000_000


def encoded(data):
    return json.dumps(data, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def docker(service, mode, data):
    name = f"{PREFIX}-{service}-1"
    subprocess.run(["docker", "cp", str(HERE), f"{name}:{REMOTE}"], check=True, stdout=subprocess.DEVNULL)
    result = subprocess.run(["docker", "exec", "-i", name, ".venv/bin/python", REMOTE, mode],
                            input=encoded(data), check=True, stdout=subprocess.PIPE)
    return json.loads(result.stdout)


def metadata(key):
    return (("authorization", "Bearer " + os.environ[key]),)


def seed(rows):
    pb, rpc = grpc.protos_and_services("module_registry/v1/registry.proto")
    with grpc.insecure_channel("localhost:50051") as channel:
        stub = rpc.ModuleRegistryStub(channel)

        def call(method, request, role):
            return method(request, metadata=metadata(f"REGISTRY_{role}_TOKEN"), timeout=10)

        for row in rows:
            raw = base64.b64decode(row["raw"], validate=True)
            ref = pb.ModuleRef(id=row["id"], version=row["version"], sha256=bytes.fromhex(row["sha256"]))
            origin = str(uuid4())
            query = pb.ResolveRequest(ref=ref, run_id=origin)
            try:
                stored = call(stub.Resolve, query, "COORDINATOR")
            except grpc.RpcError as exc:
                if exc.code() != grpc.StatusCode.NOT_FOUND:
                    raise
                stored = call(stub.Register, pb.RegisterRequest(yaml=raw, origin_run_id=origin), "BUILDER")
                assert stored.ref == ref and stored.yaml == raw
                evidence = encoded({"fixture_only": True, "source": "Stage 3 offline numerical cross-check",
                                    "module_sha256": row["sha256"]})
                receipt = call(stub.RecordReview, pb.RecordReviewRequest(ref=ref, outcome=pb.PASSED,
                                                                        evidence_json=evidence), "REVIEWER")
                call(stub.Approve, pb.ApproveRequest(ref=ref, review_id=receipt.review_id), "DEVELOPER")
                stored = call(stub.Resolve, query, "COORDINATOR")
            assert stored.ref == ref and stored.yaml == raw and stored.status == pb.DEVELOPER_APPROVED
    return {"isolated_fixture_module_count": len(rows)}


def reports(data, *, read_only):
    from google.protobuf.json_format import MessageToDict, ParseDict

    pb, rpc = grpc.protos_and_services("result_delivery/v1/report.proto")
    auth = metadata("SIMULATION_AGENT_TOKEN")
    with grpc.insecure_channel("localhost:50052") as channel:
        client, store = rpc.ComparisonServiceStub(channel), rpc.ReportStoreStub(channel)
        output = {}
        for name, row in data.items():
            run_id = row if read_only else row["context"]["run_id"]
            key = pb.ReportKey(run_id=run_id)
            if not read_only:
                request = ParseDict(row, pb.ComparisonRequest())
                if name in ("wrong-ref-control", "invalid-snapshot-control"):
                    if name == "wrong-ref-control":
                        request.base.modules[0].sha256 = b"x" * 32
                        expected = grpc.StatusCode.FAILED_PRECONDITION
                    else:
                        request.base.snapshot_json = b"{}"
                        expected = grpc.StatusCode.INVALID_ARGUMENT
                    try:
                        client.RunComparison(request, metadata=auth, timeout=30)
                    except grpc.RpcError as exc:
                        assert exc.code() == expected, exc
                    else:
                        raise ValueError(f"bad input admitted: {name}")
                    try:
                        store.GetReport(key, metadata=auth, timeout=10)
                    except grpc.RpcError as exc:
                        assert exc.code() == grpc.StatusCode.NOT_FOUND, exc
                    else:
                        raise ValueError("bad run persisted a report")
                    continue
                delivered = client.RunComparison(request, metadata=auth, timeout=30)
            stored = store.GetReport(key, metadata=auth, timeout=10, wait_for_ready=read_only)
            if not read_only:
                assert delivered == stored.report
                expected_snapshot = digest(request.base.snapshot_json)
                for branch in (stored.base, stored.stress):
                    assert branch.modules == request.base.modules
                    assert branch.result.snapshot_sha256 == expected_snapshot
            record = MessageToDict(stored, preserving_proto_field_name=True)
            output[name] = {"sha256": digest(stored.SerializeToString(deterministic=True)), "report": record}
    return output


def prepare_market(path, start, first, bindings, baselines):
    from market_rpc import create_server, pb, rpc

    snapshot_token, probe_token = uuid4().hex, uuid4().hex
    query = pb.SnapshotRequest(history_start=first, simulation_start=start,
                               bindings=bindings, baselines=baselines)
    with patch.dict(os.environ, {"MARKET_DATA_HISTORY_PATH": str(path)}):
        server = create_server(snapshot_token, probe_token)
        port = server.add_insecure_port("127.0.0.1:0")
        server.start()
        try:
            with grpc.insecure_channel(f"127.0.0.1:{port}") as channel:
                out = rpc.MarketDataStub(channel).PrepareSnapshot(query,
                    metadata=(("authorization", "Bearer " + snapshot_token),), timeout=10)
        finally:
            server.stop(0).wait(timeout=10)
    return out


def registry_row(raw, name, version, expected=None):
    actual = digest(raw)
    if expected is not None and actual != expected:
        raise ValueError(f"different bytes for {name}@{version}")
    return {"id": name, "version": version, "sha256": actual, "raw": base64.b64encode(raw).decode()}


def branch_request(name, shock, identity, source, modules, snapshot, base, stress, tickers):
    run = str(uuid4())

    def b64(raw):
        return base64.b64encode(raw).decode()

    return {"context": {"run_id": run, "scenario_id": f"{name}-{shock}", "title": f"{name}: {shock}",
                        "portfolio_snapshot_id": identity, "source": source,
                        "assumptions": ["Stage 3 fixture; hypothetical positions and shock.",
                                        "Not a trade, forecast or production scenario admission."]},
            "base": {"run_id": run, "snapshot_json": b64(snapshot), "scenario_yaml": b64(encoded(base)),
                     "modules": [{"id": row["id"], "version": row["version"],
                                  "sha256": b64(bytes.fromhex(row["sha256"]))} for row in modules]},
            "stress_scenario_yaml": b64(encoded(stress)), "tickers": list(tickers)}


def check_baselines(result, baselines, start, max_ages):
    if result.baselines.keys() != baselines.keys():
        raise ValueError("baseline set mismatch")
    for key, value in result.baselines.items():
        age = (date.fromisoformat(start) - date.fromisoformat(value.day)).days
        if value.dataset != baselines[key]["dataset"] or not 1 <= age <= max_ages.get(key, 7):
            raise ValueError(f"stale or unexpected baseline: {key}")


def hormuz(archive):
    from demo_portfolios import make_portfolios
    from hormuz_decision import (
        FIRST,
        FLOW,
        PORTFOLIO,
        REVIEW,
        SOURCE,
        START,
        TICKERS,
        fixture_archive,
    )
    from scenario_runner import LIBRARY, load_suite

    start = str(START)
    archive.write_bytes(encoded(fixture_archive()))
    suite, fixture = load_suite(REVIEW / "scenarios/hormuz-portfolio/v3/suite.json")
    docs = suite["specification"]
    modules = [registry_row((LIBRARY / f"{r['id']}.v{r['version']}.yaml").read_bytes(),
                            r["id"], r["version"], r["sha256"]) for r in [*suite["dependencies"], PORTFOLIO]]
    bindings = {a: {"dataset": r["dataset"], "unit": r["unit"]} for a, r in fixture["series"].items()}
    bindings["hormuz_flow"].update(lags=[1], carry_latest_hormuz=True)
    baselines = {"brent": {"dataset": "fred.brent_spot", "unit": "USD/bbl"},
                 "supply": {"dataset": "eia.steo.world_supply", "unit": FLOW},
                 **{t: {"dataset": f"moex.close.{t}", "unit": "RUB/share"} for t in TICKERS}}
    out = prepare_market(archive, start, str(FIRST), bindings, baselines)
    check_baselines(out, baselines, start, {"supply": 60})
    closure = docs["drivers"]["closure_active"]
    docs["drivers"].update(closure_active={"default": False},
                           base_brent_usd={"default": out.baselines["brent"].value},
                           world_baseline_supply={"default": out.baselines["supply"].value})
    for field in ("brent_usd", "last_traded_brent_usd"):
        docs["initial"][field] = [out.baselines["brent"].value]
    stamp = start + "T00:00:00Z"
    for ticker in TICKERS:
        mark = out.baselines[ticker].value
        docs["drivers"][f"starting_asset_price_{ticker}"] = {"default": mark}
        docs["initial"][f"asset_price_{ticker}"] = [mark]
    portfolios = make_portfolios({t: {"close_rub": str(out.baselines[t].value), "available_at": stamp,
                                      "instrument_uid": f"synthetic-{t}", "source": SOURCE} for t in TICKERS}, stamp)
    requests = {}
    for label, key in [("hold", "oil"), ("shift", "oil-rebalanced")]:
        raw = portfolios[key]
        positions = {p["ticker"]: float(p["quantity"]) for p in json.loads(raw)["positions"]}
        base = deepcopy(docs)
        for ticker in TICKERS:
            base["drivers"][f"quantity_{ticker}"] = {"default": positions.get(ticker, 0)}
        for variant, driver in [("closure", closure), ("zero", {"default": False})]:
            stress = deepcopy(base)
            stress["drivers"]["closure_active"] = driver
            row = branch_request("hormuz", variant, digest(raw), SOURCE, modules, out.snapshot_json,
                                 base, stress, positions)
            row["context"]["assumptions"].extend(f"{t}: {v.dataset} ({v.day}); {v.source}"
                                                 for t, v in sorted(out.baselines.items()))
            requests[f"hormuz/{variant}/{label}"] = row
    return modules, requests


def ofz(archive):
    from ofz_curve_decision import TENORS, WEIGHTS, _module

    start = "2024-02-08"
    held = ("2y", "10y")
    baselines = {t: {"dataset": f"cbr.ofz_zcyc.{t}", "unit": "pct"} for t in TENORS}
    out = prepare_market(archive, start, "2024-02-01", {}, baselines)
    check_baselines(out, baselines, start, {})
    if len({v.day for v in out.baselines.values()}) != 1:
        raise ValueError("mixed OFZ curve observation dates")
    # The Engine cannot instantiate a registered module twice under different namespaces.
    # Derive a demo-only two-sleeve module from the exact pinned single-leg expression.
    expression = _module()["outputs"]["ofz_position_value_rub"]
    outputs = {f"position_value_T{t[:-1]}": json.loads(json.dumps(expression).replace('"ofz_', f'"tenor_{t}_'))
               for t in held}
    tickers = tuple(f"T{t[:-1]}" for t in held)
    outputs["portfolio_rub"] = {"op": "add", "args": [{"op": "current", "name": name} for name in outputs]}
    raw = encoded({"schema_version": "1", "id": "demo_ofz_sleeves", "version": 1,
                   "definition": {"outputs": outputs}})
    modules = [registry_row(raw, "demo_ofz_sleeves", 1)]
    requests = {}
    for label, key in [("hold", "hold-10y"), ("shift", "shorten-to-2y")]:
        weights = WEIGHTS[key]
        fields = {name: {"kind": "number", "unit": "RUB", "minimum": 0} for name in outputs}
        base = {"schema_version": "1", "timeline": {"start": start, "end": start},
                "fields": fields, "drivers": {}}
        for tenor in held:
            for field, unit, lo, hi, value in [
                    ("start_value_rub", "RUB", 0, None, weights.get(tenor, 0) * CAPITAL),
                    ("maturity_years", "1", 0.01, 30, TENORS[tenor]),
                    ("yield_pct", "pct", -50, 100, out.baselines[tenor].value),
                    ("shock_bp", "bp", -500, 500, 0)]:
                name = f"tenor_{tenor}_{field}"
                fields[name] = {"kind": "number", "unit": unit, "minimum": lo, "maximum": hi}
                base["drivers"][name] = {"default": value}
        for variant, shocks in [("long-end-up", (0, 100)), ("front-end-up", (150, 0)), ("zero", (0, 0))]:
            stress = deepcopy(base)
            for tenor, shock in zip(held, shocks, strict=True):
                stress["drivers"][f"tenor_{tenor}_shock_bp"]["default"] = shock
            row = branch_request("ofz", variant, digest(encoded(weights)), "CBR ZCYC; hypothetical zero coupons",
                                 modules, out.snapshot_json, base, stress, tickers)
            row["context"]["assumptions"].extend(f"{t}: {v.value}% ({v.day}); {v.source}"
                                                 for t, v in sorted(out.baselines.items()))
            requests[f"ofz/{variant}/{label}"] = row
    return modules, requests


def compare(stored):
    result = {}
    for scope in sorted({key.rsplit("/", 1)[0] for key in stored}):
        hold, shift = (stored[f"{scope}/{label}"]["report"] for label in ("hold", "shift"))
        assert hold["base"]["modules"] == shift["base"]["modules"]
        snapshots = {r[b]["result"]["snapshot_sha256"] for r in (hold, shift) for b in ("base", "stress")}
        assert len(snapshots) == 1
        daily = []
        for a, b in zip(hold["report"]["series"], shift["report"]["series"], strict=True):
            assert a["date"] == b["date"]
            day = {"date": a["date"], "hold_stress_rub": a.get("stress_rub", 0),
                   "shift_stress_rub": b.get("stress_rub", 0),
                   "stress_shift_minus_hold_rub": b.get("stress_rub", 0) - a.get("stress_rub", 0),
                   "base_shift_minus_hold_rub": b.get("base_rub", 0) - a.get("base_rub", 0)}
            for point in (a, b):
                assert math.isclose(point["base_rub"], CAPITAL, abs_tol=1e-6)
                if scope.endswith("/zero"):
                    assert point["base_rub"] == point["stress_rub"]
            daily.append(day)
        for report in (hold["report"], shift["report"]):
            point = next(p for p in report["series"] if p["date"] == report["contribution_date"])
            assert math.isclose(math.fsum(p.get("delta_rub", 0) for p in report["positions"]),
                                point.get("delta_rub", 0), abs_tol=1e-6)
        result[scope] = {"snapshot_sha256": snapshots.pop(), "daily": daily,
                         "run_ids": [r["context"]["run_id"] for r in (hold, shift)]}
    expected = {"hormuz/closure": 20_000, "ofz/front-end-up": -5206.75, "ofz/long-end-up": 17036.73}
    for scope, row in result.items():
        assert math.isclose(row["daily"][-1]["stress_shift_minus_hold_rub"], expected.get(scope, 0), abs_tol=0.01)
    return result


def main():
    if len(sys.argv) == 2 and sys.argv[1] in ("seed", "run", "read"):
        data = json.load(sys.stdin)
        print(json.dumps(seed(data) if sys.argv[1] == "seed" else reports(data, read_only=sys.argv[1] == "read")))
        return
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rates", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--verify-existing", action="store_true", help="read the same reports after a restart")
    args = parser.parse_args()
    if args.verify_existing:
        initial = json.loads(args.output.read_bytes())["reports"]
        ids = {key: value["report"]["context"]["run_id"] for key, value in initial.items()}
        if docker("simulation-service", "read", ids) != initial:
            raise ValueError("stored reports changed")
        print(f"Read back {len(ids)} identical reports")
        return
    if not args.rates or not args.rates.is_file():
        parser.error("--rates must point to a CBR history archive")
    with tempfile.TemporaryDirectory() as work:
        oil_modules, oil_requests = hormuz(Path(work) / "history.json")
    rate_modules, rate_requests = ofz(args.rates)
    requests = oil_requests | rate_requests
    controls = {"wrong-ref-control": "FAILED_PRECONDITION", "invalid-snapshot-control": "INVALID_ARGUMENT"}
    for key in controls:
        wrong = deepcopy(requests["hormuz/zero/hold"])
        wrong["context"]["run_id"] = wrong["base"]["run_id"] = str(uuid4())
        requests[key] = wrong
    docker("module-registry", "seed", oil_modules + rate_modules)
    stored = docker("simulation-service", "run", requests)
    comparisons = compare(stored)
    args.output.write_text(json.dumps({"comparisons": comparisons, "reports": stored,
                                      "controls_without_report": controls}, indent=2) + "\n")
    for scope, row in comparisons.items():
        final = row["daily"][-1]
        print(f"{scope:<22} {final['date']}  hold {final['hold_stress_rub']:>12,.2f}  "
              f"shift {final['shift_stress_rub']:>12,.2f}  Δ {final['stress_shift_minus_hold_rub']:>+12,.2f} RUB")
    early = next(row for row in comparisons["hormuz/closure"]["daily"] if row["date"] == "2026-02-27")
    print(f"hormuz early          {early['date']}  Δ {early['stress_shift_minus_hold_rub']:+,.2f} RUB")
    print(f"Saved {len(stored)} durable reports in {len(comparisons)} comparisons: {args.output}")


if __name__ == "__main__":
    main()
