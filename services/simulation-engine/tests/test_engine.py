import json
from datetime import date, timedelta

import pytest

from simulation_engine import SimulationError, simulate


def literal(value, unit="1"):
    return {"op": "literal", "value": value, "unit": unit}


def current(name):
    return {"op": "current", "name": name}


def call(op, *args):
    return {"op": op, "args": args}


def field(unit="1", **kwargs):
    return dict(kind="number", unit=unit, **kwargs)


def specification():
    return {
        "schema_version": "1",
        "timeline": {"start": "2026-01-10", "end": "2026-01-12", "sessions": ["2026-01-12"]},
        "fields": {
            "baseline": field("unit"),
            "loss": field(),
            "level": field("unit", minimum=0),
            "stock": field("unit"),
            "price": field("RUB", session_only=True),
        },
        "drivers": {
            "baseline": {"default": 100},
            "loss": {"default": 0, "periods": [{"start": "2026-01-10", "end": "2026-01-11", "value": 0.1}]},
        },
        "reducers": {
            "level": {"mode": "baseline", "base": current("baseline")},
            "stock": {"mode": "previous"},
        },
        "initial": {"stock": [10], "price": [20]},
        "modules": {
            "valuation": {"outputs": {"price": call("multiply", current("level"), literal(2, "RUB/unit"))}},
            "loss1": {
                "contributions": {
                    "level": {"kind": "relative", "direction": "decrease", "value": current("loss")}
                }
            },
            "loss2": {
                "contributions": {
                    "level": {"kind": "relative", "direction": "decrease", "value": current("loss")}
                }
            },
            "compensation": {"contributions": {"level": {"kind": "absolute", "value": literal(5, "unit")}}},
            "spending": {"contributions": {"stock": {"kind": "absolute", "value": literal(-2, "unit")}}},
        },
    }


def snapshot(**series):
    return {
        "schema_version": "1",
        "version": "frozen-test-v1",
        "cutoff": "2026-01-10T00:00:00Z",
        "series": series,
    }


def run(spec=None, data=None):
    return simulate(
        json.dumps(spec if spec is not None else specification()).encode(),
        json.dumps(data if data is not None else snapshot()).encode(),
    )


def reject(code, spec=None, data=None):
    with pytest.raises(SimulationError) as exc:
        run(spec, data)
    assert exc.value.code == code
    return exc.value


def test_daily_reduction_dependencies_and_calendar():
    result = run()
    assert [d.day for d in result.days] == ["2026-01-10", "2026-01-11", "2026-01-12"]
    assert [d.values["level"] for d in result.days] == [85, 85, 105]
    assert [d.values["stock"] for d in result.days] == [8, 6, 4]
    assert [d.values["price"] for d in result.days] == [20, 20, 210]
    assert [d.carried_fields for d in result.days] == [("price",), ("price",), ()]
    assert [d.reducer_bases["stock"] for d in result.days] == [10, 8, 6]
    assert {c.module: c.absolute for c in result.days[0].contributions if c.target == "level"} == {
        "compensation": 5,
        "loss1": -10,
        "loss2": -10,
    }
    spec = specification()
    spec["modules"] = dict(reversed(list(spec["modules"].items())))
    assert run(spec).days == result.days


def test_fsum_preserves_small_residual_and_checks_units():
    spec = specification()
    spec["modules"]["valuation"]["outputs"]["price"] = call(
        "fsum", literal(1e23, "RUB"), literal(1, "RUB"), literal(-1e23, "RUB")
    )
    assert run(spec).days[-1].values["price"] == 1
    spec["modules"]["valuation"]["outputs"]["price"] = call("fsum", literal(1, "RUB"), literal(1, "USD"))
    reject("type_mismatch", spec)
    spec["modules"]["valuation"]["outputs"]["price"] = call("fsum", literal(1, "RUB"))
    reject("wrong_arity", spec)


@pytest.mark.parametrize(
    "case,code",
    [
        ("cycle", "same_day_cycle"),
        ("duplicate", "duplicate_producer"),
        ("missing", "missing_producer"),
        ("unit", "type_mismatch"),
        ("seed", "invalid_initial"),
        ("bool", "invalid_value"),
        ("relative", "invalid_contribution"),
        ("negative_level", "out_of_range"),
        ("overlap", "invalid_driver"),
    ],
)
def test_invalid_models(case, code):
    spec = specification()
    if case == "cycle":
        spec["reducers"]["level"]["base"] = current("level")
    elif case == "duplicate":
        spec["modules"]["spending"]["outputs"] = {"price": literal(1, "RUB")}
    elif case == "missing":
        del spec["modules"]["valuation"]
    elif case == "unit":
        spec["modules"]["compensation"]["contributions"]["level"]["value"] = literal(1, "RUB")
    elif case == "seed":
        del spec["initial"]["stock"]
    elif case == "bool":
        spec["drivers"]["baseline"]["default"] = True
    elif case == "relative":
        spec["modules"]["loss1"]["contributions"]["level"]["value"] = literal(1.1)
    elif case == "negative_level":
        spec["modules"]["compensation"]["contributions"]["level"]["value"] = literal(-200, "unit")
    else:
        spec["drivers"]["loss"]["periods"] *= 2
    reject(code, spec)


@pytest.mark.parametrize(
    "bad",
    [
        b"a: 1\na: 2",
        b"a: &a [1]\nb: *a",
        b"a: !!str 1",
        b"---\na: 1\n---\na: 2",
        b"a: " + b"[" * 40 + b"0" + b"]" * 40,
    ],
)
def test_yaml_rejects_ambiguous_or_unbounded_constructs(bad):
    with pytest.raises(SimulationError, match="invalid_yaml"):
        simulate(bad, b"{}")


def test_block_yaml_and_lazy_if():
    spec = b"""
schema_version: '1'
timeline: {start: 2026-01-10, end: 2026-01-10}
fields:
  x: {kind: number}
modules:
  case:
    outputs:
      x:
        op: if
        args:
          - {op: literal, value: true}
          - {op: sqrt, args: [{op: literal, value: 9}]}
          - {op: log, args: [{op: literal, value: 0}]}
"""
    assert simulate(spec, json.dumps(snapshot()).encode()).days[0].values == {"x": 3}
    with pytest.raises(SimulationError, match="numeric_domain"):
        simulate(spec.replace(b"value: true", b"value: false"), json.dumps(snapshot()).encode())
    with pytest.raises(SimulationError, match="invalid_schema"):
        simulate(spec.replace(b"op: log", b"op: import"), json.dumps(snapshot()).encode())


def row(day, value, available_at="2026-01-09T23:59:00Z"):
    return {"day": day, "value": value, "available_at": available_at, "revision": "v1"}


def series(unit, rows):
    return {"unit": unit, "rows": rows, "source": "test-source"}


def test_fixed_observed_reference_and_snapshot_identity():
    spec = specification()
    spec["observed"] = {"archive": field("unit")}
    spec["reducers"]["level"]["base"] = {"op": "observed", "name": "archive", "days": 1}
    data = snapshot(archive=series("unit", [row("2026-01-09", 200, "2026-01-10T03:00:00+03:00")]))
    result = run(spec, data)
    assert [d.values["level"] for d in result.days] == [165, 165, 205]
    assert result.snapshot_version == "frozen-test-v1"
    assert len(result.snapshot_sha256) == 64
    assert simulate(result.specification_yaml, result.snapshot_json) == result
    with pytest.raises(TypeError):
        result.days[0].values["level"] = -1


@pytest.mark.parametrize(
    "rows,code",
    [
        ([row("2026-01-09", 100, "2026-01-10T00:00:01Z")], "look_ahead"),
        ([row("2026-01-10", 100)], "look_ahead"),
        ([row("2026-01-09", 100), row("2026-01-09", 101)], "duplicate_observation"),
        ([row("2026-01-08", 100)], "missing_observation"),
        ([row("2026-01-09", float("inf"))], "invalid_snapshot"),
    ],
)
def test_snapshot_rejects_leaks_and_invalid_data(rows, code):
    spec = specification()
    spec["observed"] = {"archive": field("unit")}
    spec["reducers"]["level"]["base"] = {"op": "observed", "name": "archive", "days": 1}
    reject(code, spec, snapshot(archive=series("unit", rows)))


def test_cutoff_cannot_move_with_simulation():
    data = snapshot()
    data["cutoff"] = "2026-01-11T00:00:00Z"
    reject("invalid_cutoff", data=data)


def test_lag_reads_explicit_seed_then_completed_days():
    spec = specification()
    spec["fields"]["lagged"] = field("unit")
    spec["initial"]["level"] = [11, 22]
    spec["modules"]["lagged"] = {"outputs": {"lagged": {"op": "lag", "name": "level", "days": 2}}}
    assert [d.values["lagged"] for d in run(spec).days] == [11, 22, 85]


def regression_case():
    spec = {
        "schema_version": "1",
        "timeline": {"start": "2026-01-10", "end": "2026-01-12"},
        "fields": {"x": field(), "y": field("RUB")},
        "observed": {"x": field(), "y": field("RUB")},
        "drivers": {
            "x": {"default": 8, "periods": [{"start": "2026-01-10", "end": "2026-01-10", "value": 7}]}
        },
        "modules": {
            "fit": {
                "outputs": {
                    "y": {
                        "op": "linear_regression",
                        "target": {"observed": "y", "simulated": "y"},
                        "features": [{"observed": "x", "simulated": "x"}],
                        "predict": [current("x")],
                        "fit": {"start": "2026-01-01", "min_samples": 3, "every_days": 1, "window_days": 5},
                    }
                }
            }
        },
    }
    dates = [str(date(2026, 1, 5) + timedelta(days=i)) for i in range(5)]
    data = snapshot(
        x=series("1", [row(d, i) for i, d in enumerate(dates)]),
        y=series("RUB", [row(d, 2 * i + 1) for i, d in enumerate(dates)]),
    )
    return spec, data


def test_rolling_regression_uses_only_completed_simulated_days():
    spec, data = regression_case()
    result = run(spec, data)
    assert [d.values["y"] for d in result.days] == pytest.approx([15, 17, 17])
    assert [d.fits["y"].samples for d in result.days] == [5, 5, 5]
    assert [d.fits["y"].simulated_samples for d in result.days] == [0, 1, 2]
    assert [d.fits["y"].observed_samples for d in result.days] == [5, 4, 3]


def test_expanding_and_once_regression():
    spec, data = regression_case()
    config = spec["modules"]["fit"]["outputs"]["y"]["fit"]
    del config["window_days"]
    assert [d.fits["y"].samples for d in run(spec, data).days] == [5, 6, 7]
    del config["every_days"]
    assert [d.fits["y"].day for d in run(spec, data).days] == ["2026-01-10"] * 3


@pytest.mark.parametrize(("start", "count", "mean"), [("2026-01-05", 5, 5), ("2026-01-09", 1, 9)])
def test_intercept_only_fit_on_frozen_observations(start, count, mean):
    spec, data = regression_case()
    output = spec["modules"]["fit"]["outputs"]["y"]
    output.update(target={"observed": "y"}, features=[], predict=[], fit={"start": start, "min_samples": 1})
    days = run(spec, data).days
    assert [d.values["y"] for d in days] == pytest.approx([mean] * 3)
    assert [d.fits["y"].observed_samples for d in days] == [count] * 3
    assert [d.fits["y"].day for d in days] == ["2026-01-10"] * 3


def test_bad_regression_and_explicit_alignment():
    spec, data = regression_case()
    del data["series"]["x"]["rows"][0]
    reject("unaligned_training", spec, data)
    spec["modules"]["fit"]["outputs"]["y"]["fit"]["alignment"] = "intersection"
    assert run(spec, data).days[0].fits["y"].samples == 4
    for observation in data["series"]["x"]["rows"]:
        observation["value"] = 0
    reject("invalid_fit", spec, data)


def test_fixed_dates_keep_sample_constant_even_with_refit():
    spec, data = regression_case()
    config = spec["modules"]["fit"]["outputs"]["y"]["fit"]
    config["end"] = "2026-01-08"
    reject("invalid_regression", spec, data)
    del config["window_days"]
    assert [d.fits["y"].samples for d in run(spec, data).days] == [4, 4, 4]
    assert [d.fits["y"].simulated_samples for d in run(spec, data).days] == [0, 0, 0]


def test_stale_carry_is_not_silently_used():
    spec = specification()
    spec["fields"]["price"]["max_carry_days"] = 1
    assert "2026-01-11" in reject("stale_value", spec).location


def test_expensive_regression_is_rejected_before_binding():
    spec, _ = regression_case()
    config = spec["modules"]["fit"]["outputs"]["y"]["fit"]
    config["start"] = "1900-01-01"
    del config["window_days"]
    spec["timeline"]["end"] = "2026-12-30"
    reject("work_limit", spec)


@pytest.mark.parametrize("bad", ["2026-01-10T00:00:00", "2026-01-09T12:00:00+00:90"])
def test_cutoff_requires_valid_explicit_offset(bad):
    reject("invalid_schema", data={**snapshot(), "cutoff": bad})


def test_fails_on_late_nonfinite_result_without_partial_output():
    spec = specification()
    spec["modules"]["valuation"]["outputs"]["price"] = call(
        "multiply",
        literal(1e308, "RUB/unit"),
        current("level"),
    )
    assert "2026-01-12" in reject("numeric_domain", spec).message


def test_unknown_keys_and_numeric_strings_rejected():
    spec = specification()
    spec["initial"]["stock"] = ["10"]
    reject("invalid_schema", spec)
    spec = specification()
    spec["modules"]["valuation"]["execute"] = "not permitted"
    reject("invalid_schema", spec)


def test_snapshot_rejects_duplicate_json_keys():
    with pytest.raises(SimulationError, match="invalid_snapshot"):
        simulate(json.dumps(specification()).encode(), b'{"version":"one","version":"two"}')
