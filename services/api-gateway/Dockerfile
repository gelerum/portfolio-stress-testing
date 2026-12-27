FROM docker.io/library/python:3.12-slim
COPY --from=ghcr.io/astral-sh/uv:0.9.13 /uv /usr/local/bin/uv
WORKDIR /app
COPY services/api-gateway/pyproject.toml services/api-gateway/uv.lock ./
RUN uv sync --locked --no-dev
ENV PYTHONPATH=/app/proto:/app/legacy/research_v2/core SIM_CORE_DIR=/app/legacy/research_v2/core PYTHONDONTWRITEBYTECODE=1 GATEWAY_HOST=0.0.0.0
COPY proto/scenario_agent /app/proto/scenario_agent
COPY proto/market_data /app/proto/market_data
COPY proto/discovery_rpc /app/proto/discovery_rpc
COPY legacy/research_v2/core/tsim2 ./legacy/research_v2/core/tsim2
COPY legacy/research_v2/core/scenarios/hormuz_mvp.json ./legacy/research_v2/core/scenarios/hormuz_mvp.json
COPY legacy/research_v2/mvp_compat/t_simulation ./legacy/research_v2/mvp_compat/t_simulation
COPY services/api-gateway/gateway.py services/api-gateway/demo_gateway.py .
RUN chmod -R a+rX /app
# A non-root UID matching the host can read a private bind-mounted snapshot.
ARG DEMO_UID=1000
ARG DEMO_GID=1000
USER ${DEMO_UID}:${DEMO_GID}
CMD [".venv/bin/python", "gateway.py"]
