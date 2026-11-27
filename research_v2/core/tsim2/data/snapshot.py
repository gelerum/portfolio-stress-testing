"""Hashed offline snapshots and point-in-time views over them."""

import csv
import hashlib
import json
from bisect import bisect_right
from dataclasses import asdict, dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

from .catalog import Availability, SeriesSpec


class LookAheadError(LookupError):
    """A model asked for data that was not known at the simulation's `known_at`."""


@dataclass(frozen=True)
class Observation:
    day: date
    value: float
    available_at: date


class Series:
    def __init__(self, spec: SeriesSpec, observations):
        self.spec = spec
        self.obs = sorted(observations, key=lambda o: o.day)
        self.days = [o.day for o in self.obs]

    def __len__(self):
        return len(self.obs)


def _sha256(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _spec_to_json(spec):
    data = asdict(spec)
    data["availability"] = {
        "lag_days": spec.availability.lag_days,
        "published_at": spec.availability.published_at.isoformat() if spec.availability.published_at else None,
    }
    data["params"] = [list(p) for p in spec.params]
    return data


def _spec_from_json(data):
    av = data["availability"]
    return SeriesSpec(
        id=data["id"], unit=data["unit"], frequency=data["frequency"], source=data["source"],
        description=data["description"],
        availability=Availability(av["lag_days"], date.fromisoformat(av["published_at"]) if av["published_at"] else None),
        params=tuple(tuple(p) for p in data["params"]),
    )


class Snapshot:
    """Directory: manifest.json + one CSV per series (date,value,available_at)."""

    def __init__(self, root: Path, series: dict, manifest: dict):
        self.root, self.series, self.manifest = root, series, manifest

    @property
    def digest(self):
        """Hash of data files AND series specs (units, availability): the exact data a run used."""
        joined = "".join(f"{k}:{v['sha256']}:{json.dumps(v['spec'], sort_keys=True, ensure_ascii=False)}"
                         for k, v in sorted(self.manifest["series"].items()))
        return hashlib.sha256(joined.encode()).hexdigest()[:16]

    @staticmethod
    def write(root: Path, series: list[Series], provenance: dict | None = None) -> "Snapshot":
        root.mkdir(parents=True, exist_ok=True)
        entries = {}
        for s in series:
            if not s.obs:
                raise ValueError(f"Пустой ряд {s.spec.id} не записывается в снимок.")
            path = root / f"{s.spec.id}.csv"
            with path.open("w", newline="", encoding="utf-8") as handle:
                writer = csv.writer(handle)
                writer.writerow(["date", "value", "available_at"])
                for o in s.obs:
                    writer.writerow([o.day.isoformat(), repr(o.value), o.available_at.isoformat()])
            entries[s.spec.id] = {"spec": _spec_to_json(s.spec), "file": path.name,
                                  "sha256": _sha256(path), "rows": len(s.obs),
                                  "first": s.obs[0].day.isoformat(), "last": s.obs[-1].day.isoformat()}
        manifest = {"created_at": datetime.now(UTC).isoformat(timespec="seconds"),
                    "provenance": provenance or {}, "series": entries}
        (root / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=1), encoding="utf-8")
        return Snapshot.load(root)

    @staticmethod
    def load(root: Path, verify: bool = True) -> "Snapshot":
        root = Path(root)
        manifest = json.loads((root / "manifest.json").read_text(encoding="utf-8"))
        series = {}
        for sid, entry in manifest["series"].items():
            path = root / entry["file"]
            if verify and _sha256(path) != entry["sha256"]:
                raise ValueError(f"Файл снимка {path.name} изменён после записи (sha256 не совпадает).")
            spec = _spec_from_json(entry["spec"])
            with path.open(encoding="utf-8") as handle:
                obs = [Observation(date.fromisoformat(r["date"]), float(r["value"]),
                                   date.fromisoformat(r["available_at"])) for r in csv.DictReader(handle)]
            if verify:
                days = [o.day for o in obs]
                if days != sorted(set(days)):
                    raise ValueError(f"{sid}: даты не уникальны или не упорядочены.")
                wrong = [o.day for o in obs if o.available_at != spec.availability.available_at(o.day)]
                if wrong:
                    raise ValueError(f"{sid}: available_at не соответствует правилу доступности ряда ({wrong[:3]}).")
            series[sid] = Series(spec, obs)
        return Snapshot(root, series, manifest)

    def view(self, known_at: date) -> "DataView":
        return DataView(self, known_at)

    def evaluation_view(self) -> "DataView":
        """Explicit access to realized data for comparison/backtests, never for the model."""
        return DataView(self, date.max)


class DataView:
    """The only way modules and calibration read data: nothing after `known_at`."""

    def __init__(self, snapshot: Snapshot, known_at: date):
        self.snapshot, self.known_at = snapshot, known_at

    def spec(self, sid) -> SeriesSpec:
        return self._series(sid).spec

    def _series(self, sid):
        try:
            return self.snapshot.series[sid]
        except KeyError:
            raise KeyError(f"Ряда {sid} нет в снимке {self.snapshot.root.name}.") from None

    def history(self, sid, start: date | None = None, end: date | None = None) -> dict[date, float]:
        """Observations with day in [start, end] that are known at `known_at`.

        Asking for days that cannot be known yet is a programming error, not a filter.
        """
        lead = max(0, -self._series(sid).spec.availability.lag_days)   # CBR: tomorrow's rate is known today
        if end is not None and self.known_at != date.max and end > self.known_at + timedelta(days=lead):
            raise LookAheadError(f"{sid}: запрос до {end} при known_at={self.known_at}.")
        return {o.day: o.value for o in self._series(sid).obs
                if o.available_at <= self.known_at
                and (start is None or o.day >= start) and (end is None or o.day <= end)}

    def asof(self, sid, day: date, unit: str | None = None) -> float:
        """Latest known observation with observation day <= `day`."""
        s = self._series(sid)
        if unit is not None and s.spec.unit != unit:
            raise ValueError(f"{sid}: единица {s.spec.unit}, ожидалась {unit}.")
        i = bisect_right(s.days, day)
        while i > 0:
            o = s.obs[i - 1]
            if o.available_at <= self.known_at:
                return o.value
            i -= 1
        raise LookupError(f"{sid}: нет наблюдений на {day}, известных к {self.known_at}.")

    def last_known(self, sid) -> tuple[date, float]:
        s = self._series(sid)
        for o in reversed(s.obs):
            if o.available_at <= self.known_at:
                return o.day, o.value
        raise LookupError(f"{sid}: ничего не известно к {self.known_at}.")
