FROM python:3.12-slim-bookworm
COPY --from=ghcr.io/astral-sh/uv:0.9.13 /uv /usr/local/bin/uv
WORKDIR /app
COPY proto proto
COPY services/simulation-engine/pyproject.toml services/simulation-engine/pyproject.toml
COPY services/simulation-engine/src services/simulation-engine/src
COPY services/risk/pyproject.toml services/risk/calculate_risk.py services/risk/
COPY services/simulation-service/pyproject.toml services/simulation-service/uv.lock services/simulation-service/
COPY services/simulation-service/src services/simulation-service/src
COPY services/simulation-service/tests/test_*.py services/simulation-service/tests/
COPY services/api-gateway/pyproject.toml services/api-gateway/uv.lock services/api-gateway/gateway.py services/api-gateway/
COPY services/api-gateway/tests/test_*.py services/api-gateway/tests/
COPY services/scenario-agent/*.py services/scenario-agent/
COPY services/portfolio/portfolio_snapshot.py services/portfolio/portfolio_client.py services/portfolio/
COPY docs/stage-3/geopolitical-stress-scenarios.md docs/stage-3/geopolitical-stress-scenarios.md
COPY docs/stage-3/artifacts/geopolitical-all15-local-acceptance.json docs/stage-3/artifacts/
COPY services/module-registry/modules/base/insured_tanker_transit.v1.yaml services/module-registry/modules/base/
COPY scripts/probe_geopolitical_scenarios.py scripts/test_probe_geopolitical_scenarios.py scripts/test_release_smoke.py scripts/test_tanker_workflow.py scripts/
RUN uv sync --locked --project services/simulation-service && uv sync --locked --project services/api-gateway
CMD ["sh", "-ec", "services/simulation-service/.venv/bin/pytest -q services/simulation-service/tests && services/api-gateway/.venv/bin/pytest -q services/api-gateway/tests && PYTHONPATH=proto:services/portfolio:services/api-gateway:services/scenario-agent services/simulation-service/.venv/bin/pytest -q services/scenario-agent scripts/test_release_smoke.py scripts/test_probe_geopolitical_scenarios.py scripts/test_tanker_workflow.py"]
