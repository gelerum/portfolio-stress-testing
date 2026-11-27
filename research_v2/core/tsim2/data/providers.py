"""Network providers. The only code that touches the network; models never call it."""

import csv
import io
import re
from datetime import date
from urllib.request import urlopen

from t_simulation import data as mvp_data  # reuse MVP loaders, unchanged

from .catalog import SeriesSpec
from .snapshot import Observation, Series


def _series(spec: SeriesSpec, points) -> Series:
    return Series(spec, [Observation(d, float(v), spec.availability.available_at(d)) for d, v in points])


class TInvestProvider:
    """T-Invest GetCandles via the MVP InvestData (reads the token from .env itself)."""

    def __init__(self):
        self.api = mvp_data.InvestData()
        self._indicatives = None

    def _uid(self, spec):
        kind, ticker = spec.param("kind"), spec.param("ticker")
        if kind == "indicative":
            if self._indicatives is None:
                self._indicatives = self.api.call("InstrumentsService/Indicatives", {})["instruments"]
            return next(i["uid"] for i in self._indicatives if i.get("ticker") == ticker)
        return self.api.instrument(ticker)  # MVP picks EtfBy for SBMM

    def fetch(self, spec, start, end):
        return _series(spec, sorted(self.api.closes(self._uid(spec), start, end).items()))


class FredProvider:
    URL = "https://fred.stlouisfed.org/graph/fredgraph.csv"

    def fetch(self, spec, start, end):
        fid = spec.param("fred_id")
        with urlopen(f"{self.URL}?id={fid}&cosd={start}&coed={end}", timeout=30) as response:
            rows = csv.DictReader(io.TextIOWrapper(response, encoding="utf-8"))
            points = [(date.fromisoformat(r["observation_date"]), r[fid]) for r in rows
                      if r[fid] not in {"", "."}]
        return _series(spec, points)


class CbrProvider:
    URL = "https://www.cbr.ru/scripts/XML_dynamic.asp"

    def fetch(self, spec, start, end):
        url = f"{self.URL}?date_req1={start:%d/%m/%Y}&date_req2={end:%d/%m/%Y}&VAL_NM_RQ={spec.param('cbr_id')}"
        with urlopen(url, timeout=30) as response:
            text = response.read().decode("windows-1251")
        points = []
        for d, m, y, nominal, value in re.findall(
                r'Record Date="(\d\d)\.(\d\d)\.(\d{4})".*?<Nominal>(\d+)</Nominal><Value>([\d,]+)</Value>', text):
            points.append((date(int(y), int(m), int(d)), float(value.replace(",", ".")) / int(nominal)))
        return _series(spec, points)


class EiaHormuzProvider:
    def fetch(self, spec, start, end):
        book = mvp_data._workbook(mvp_data.HORMUZ_URL)
        try:
            rows = list(book["CrudeAndProducts"].values)
        finally:
            book.close()
        flow = next(r for r in rows if r[1] == "Total oil flows through Strait of Hormuz")
        points = []
        for i, value in enumerate(flow):
            label = rows[2][i]
            if isinstance(value, (int, float)) and isinstance(label, str) and re.fullmatch(r"\dQ\d\d", label):
                quarter, year = int(label[0]), 2000 + int(label[2:])
                points.append((date(year, 3 * quarter - 2, 1), value))
        return _series(spec, [(d, v) for d, v in points if start <= d <= end])


class EiaSteoProvider:
    EDITIONS = {"feb26": mvp_data.STEO_URL, "nov26": mvp_data.ACTUAL_STEO_URL}

    def fetch(self, spec, start, end):
        _, series = mvp_data._steo_history(self.EDITIONS[spec.param("edition")], (spec.param("series"),))
        points = [(date(p // 100, p % 100, 1), v) for p, v in sorted(series[spec.param("series")].items())]
        return _series(spec, [(d, v) for d, v in points if start <= d <= end])


PROVIDERS = {"tinvest": TInvestProvider, "fred": FredProvider, "cbr": CbrProvider,
             "eia_hormuz": EiaHormuzProvider, "eia_steo": EiaSteoProvider}


def fetch_all(specs, start, end):
    instances, out = {}, []
    for spec in specs:
        if spec.source not in instances:
            instances[spec.source] = PROVIDERS[spec.source]()
        out.append(instances[spec.source].fetch(spec, start, end))
    return out
