FROM python:3.12-slim
COPY --from=ghcr.io/astral-sh/uv:0.9.13 /uv /usr/local/bin/uv
WORKDIR /app
COPY proto/module_registry /app/proto/module_registry
COPY proto/engine_rpc /app/proto/engine_rpc
COPY proto/simulation_service /app/proto/simulation_service
COPY proto/market_data /app/proto/market_data
COPY proto/result_delivery /app/proto/result_delivery
COPY proto/scenario_agent /app/proto/scenario_agent
COPY services/simulation-engine/pyproject.toml /app/services/simulation-engine/
COPY services/simulation-engine/src /app/services/simulation-engine/src
COPY services/risk/pyproject.toml services/risk/calculate_risk.py /app/services/risk/
COPY services/simulation-service/pyproject.toml services/simulation-service/uv.lock /app/services/simulation-service/
COPY services/simulation-service/src /app/services/simulation-service/src
WORKDIR /app/services/simulation-service
RUN uv sync --locked --no-dev && useradd --system --no-create-home simulation
ENV PYTHONPATH=/app/proto PYTHONDONTWRITEBYTECODE=1
RUN chmod -R a+rX /app/proto /app/services/simulation-service/src /app/services/simulation-engine/src /app/services/risk
USER simulation
CMD [".venv/bin/python", "-m", "t_simulation_service.server"]
