"""Prepare Engine observations from the local Market Data archive; never call providers."""

import argparse
import hashlib
import json
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from itertools import pairwise
from pathlib import Path

from api import get_market_data
from catalog import DEMO_TICKERS


@dataclass(frozen=True)
class Binding:
    dataset: str
    unit: str
    # For inputs that require observations at exact lags, validate those dates here.
    lags: tuple[int, ...] = ()
    # Explicit model assumption; only supported for the quarterly EIA transit baseline.
    carry_latest_hormuz: bool = False


class SnapshotUnavailable(ValueError):
    """The local archive cannot provide the requested, point-in-time input."""


def _encoded(document):
    return json.dumps(document, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                      allow_nan=False).encode()


def _derived(dataset):
    family, _, ticker = dataset.rpartition(".")
    if ticker in DEMO_TICKERS and family in ("derived.moex_session_return", "derived.brent_return_before_moex_close"):
        return family, ticker
    return None


def _dataset_inputs(binding):
    derived = _derived(binding.dataset)
    if not derived:
        return (binding.dataset,)
    family, ticker = derived
    if binding.unit != "1" or binding.lags or binding.carry_latest_hormuz:
        raise ValueError(f"{binding.dataset}: returns require unit 1 and no observation overrides")
    if ticker == "SBMM":
        if family != "derived.moex_session_return":
            raise ValueError("SBMM has no Brent training series")
        return (f"moex.close.{ticker}",)
    return (f"moex.close.{ticker}", "fred.brent_spot")


def _training_rows(asset, brent, minimum_day):
    """Use a Brent vintage only when it was already public before each session."""
    def marker(session, values):
        return next((row for row in reversed(values)
                     if row["day"] < session and row["available_at"][:10] <= session), None)

    def change(before, after, with_rows, day):
        if before["value"] <= 0 or after["value"] <= 0:
            raise SnapshotUnavailable(f"nonpositive price in training inputs for {day}")
        return {"day": day, "value": (after["value"] - before["value"]) / before["value"],
                "available_at": max(row["available_at"] for row in with_rows),
                "revision": hashlib.sha256(_encoded(with_rows)).hexdigest()}

    asset_returns, brent_returns = [], []
    for previous, current in pairwise(asset):
        day = current["day"]
        if day < minimum_day:
            continue
        rows = [previous, current]
        if brent is not None:
            first, last = marker(previous["day"], brent), marker(day, brent)
            if first is None or last is None or first["day"] == last["day"]:
                continue
            rows += [first, last]
            brent_returns.append(change(first, last, rows, day))
        asset_returns.append(change(previous, current, rows, day))
    return asset_returns, brent_returns


def build_engine_snapshot(bindings: dict[str, Binding], *, history_start: date, simulation_start: date,
                          observation_as_of: date | None = None) -> bytes:
    """Treat a date-only publication as available by the following midnight UTC."""
    prior = simulation_start - timedelta(days=1)
    observed_through = observation_as_of or prior
    if not history_start <= observed_through <= prior:
        raise ValueError("history and publication cutoff must precede simulation start")
    cutoff = datetime.combine(simulation_start, time.min, UTC)
    series = {}
    required = list(dict.fromkeys(dataset for b in bindings.values() for dataset in _dataset_inputs(b)))
    raw_series = {}
    if required:
        response = get_market_data(required, history_start.isoformat(), observed_through.isoformat())
        if "error" in response:
            error = response["error"]
            raise SnapshotUnavailable(f'{error["code"]}: {error.get("series_id", "")} {error["message"]}'.strip())
        raw_series = response["series"]

    def raw_rows(dataset):
        item = raw_series[dataset]
        rows = {}
        unit = {"mb/d": "million_bbl/day"}.get(item["unit"], item["unit"])
        metadata = {k: item[k] for k in ("provider", "source_url", "unit", "published_at", "params")}
        for observation in item["observations"]:
            day = date.fromisoformat(observation["date"])
            known = date.fromisoformat(observation["available_at"])
            available_at = datetime.combine(known + timedelta(days=1), time.min, UTC)
            if day >= simulation_start or available_at > cutoff:
                raise SnapshotUnavailable(f"{dataset}: archive observation violates cutoff")
            if day in rows:
                raise SnapshotUnavailable(f"{dataset}: duplicate observation for {day}")
            rows[day] = {"day": day.isoformat(), "value": observation["value"],
                         "available_at": available_at.isoformat(),
                         "revision": hashlib.sha256(_encoded([dataset, metadata, observation])).hexdigest()}
        if not rows:
            raise SnapshotUnavailable(f"{dataset}: no observations")
        return rows, unit

    prepared = {dataset: raw_rows(dataset) for dataset in required}
    training = {}
    for alias, binding in bindings.items():
        derived = _derived(binding.dataset)
        if derived:
            family, ticker = derived
            if ticker not in training:
                asset = prepared[f"moex.close.{ticker}"]
                brent = prepared.get("fred.brent_spot") if ticker != "SBMM" else None
                if asset[1] != "RUB" or (brent and brent[1] != "USD/bbl"):
                    raise SnapshotUnavailable(f"{ticker}: unexpected input units for training")
                training[ticker] = _training_rows([asset[0][d] for d in sorted(asset[0])],
                    [brent[0][d] for d in sorted(brent[0])] if brent else None, "2024-01-01")
            rows = training[ticker][int(family == "derived.brent_return_before_moex_close")]
            minimum = 1 if ticker == "SBMM" else 30
            if len(rows) < minimum:
                raise SnapshotUnavailable(f"{ticker}: {len(rows)} training returns; need {minimum}")
            sources = sorted({raw_series[dataset]["source_url"] for dataset in _dataset_inputs(binding)})
            series[alias] = {"dataset": binding.dataset, "source": "Market Data returns: " + ", ".join(sources),
                             "unit": "1", "rows": rows}
            continue
        if any(type(lag) is not int or lag < 1 for lag in binding.lags):
            raise ValueError(f"{alias}: expected positive integer lags")
        rows, unit = prepared[binding.dataset]
        # The candles report rubles per security, although the archive labels their currency RUB.
        if binding.dataset.startswith("moex.close.") and unit == "RUB" and binding.unit == "RUB/share":
            unit = "RUB/share"
        if unit != binding.unit:
            raise SnapshotUnavailable(f"{alias}: archive unit {unit} does not match {binding.unit}")
        item = raw_series[binding.dataset]
        source = item["source_url"]
        if binding.carry_latest_hormuz:
            if binding.dataset != "eia.hormuz_oil_flow" or item["frequency"] != "quarterly" or binding.lags != (1,):
                raise ValueError(f"{alias}: carry-forward is restricted to the quarterly transit baseline at lag 1")
            latest = rows[max(rows)]
            rows = {prior: {**latest, "day": prior.isoformat(), "revision": "carry:" + latest["revision"]}}
        for lag in binding.lags:
            expected = simulation_start - timedelta(days=lag)
            if expected not in rows:
                raise SnapshotUnavailable(f"{alias}: required observation missing for {expected}")
        series[alias] = {"dataset": binding.dataset, "source": source, "unit": unit,
                         "rows": [rows[day] for day in sorted(rows)]}
    return _versioned({"schema_version": "1", "cutoff": cutoff.isoformat(), "series": series})


def _versioned(core, baseline=None):
    payload = core if baseline is None else [core, baseline]
    return _encoded({**core, "version": "market-data-v1:" + hashlib.sha256(_encoded(payload)).hexdigest()})


def prepare_engine_inputs(bindings: dict[str, Binding], latest_values: dict[str, Binding], *,
                          history_start: date, simulation_start: date, observation_as_of: date | None = None):
    """Prepare observation aliases and latest baseline values from one archive read."""
    combined = dict(bindings)
    aliases = {}
    for i, (name, binding) in enumerate(latest_values.items()):
        alias = f"_latest_value_{i}"
        if alias in combined or binding.lags or binding.carry_latest_hormuz or _derived(binding.dataset):
            raise ValueError(f"{name}: expected an unmodified source series for a baseline value")
        combined[alias] = binding
        aliases[name] = alias
    encoded = build_engine_snapshot(combined, history_start=history_start, simulation_start=simulation_start,
                                    observation_as_of=observation_as_of)
    if not aliases:
        return encoded, {}
    core = json.loads(encoded)
    core.pop("version")
    values = {}
    for name, alias in aliases.items():
        series = core["series"].pop(alias)
        values[name] = {**series["rows"][-1], "source": series["source"], "dataset": series["dataset"]}
    return _versioned(core, values), values


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("bindings", type=Path, help="JSON mapping Engine aliases to dataset, unit and optional lags")
    parser.add_argument("--history-start", type=date.fromisoformat, required=True)
    parser.add_argument("--simulation-start", type=date.fromisoformat, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    bindings = {}
    for alias, spec in json.loads(args.bindings.read_bytes()).items():
        spec["lags"] = tuple(spec.get("lags", ()))
        bindings[alias] = Binding(**spec)
    args.output.write_bytes(build_engine_snapshot(bindings, history_start=args.history_start,
                                                  simulation_start=args.simulation_start))


if __name__ == "__main__":
    main()
