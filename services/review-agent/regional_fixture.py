"""Build a two-day synthetic scenario from a basic module's versioned test inputs."""

START = "2025-03-01"
END = "2025-03-02"


def regional_fixture(suite):
    fields = {}
    observed = {}
    series = {}
    drivers = {}
    for name, entry in suite["test_observations"].items():
        observed[name] = {"kind": "number", "unit": entry["unit"], **entry.get("bounds", {})}
        series[name] = {
            "dataset": entry["dataset"],
            "unit": entry["unit"],
            "source": "synthetic_fixture",
            "rows": [{
                "day": "2025-02-28",
                "available_at": "2025-02-28T18:00:00Z",
                "revision": "fixture-v1",
                "value": entry["value"],
            }],
        }
    for name, entry in suite["test_drivers"].items():
        fields[name] = {"kind": "number", **entry["field"]}
        drivers[name] = {"default": entry["base"]}
        if "stress" in entry:
            drivers[name]["periods"] = [{"start": END, "end": END, "value": entry["stress"]}]
    for name, field in suite["test_outputs"].items():
        fields[name] = {"kind": "number", **field}
    spec = {
        "schema_version": "1",
        "timeline": {"start": START, "end": END},
        "fields": fields,
        "observed": observed,
        "drivers": drivers,
    }
    if "initial" in suite:
        spec["initial"] = suite["initial"]
    if "reducers" in suite:
        spec["reducers"] = suite["reducers"]
    snapshot = {
        "schema_version": "1",
        "version": "regional-synthetic-v1",
        "cutoff": START + "T00:00:00Z",
        "series": series,
    }
    return spec, snapshot
