FROM python:3.12-slim
COPY --from=ghcr.io/astral-sh/uv:0.9.13 /uv /usr/local/bin/uv
WORKDIR /app
COPY services/simulation-engine/pyproject.toml services/simulation-engine/uv.lock ./
COPY services/simulation-engine/src ./src
COPY proto/engine_rpc /app/proto/engine_rpc
RUN uv sync --locked --no-dev --extra rpc && useradd --system --no-create-home engine
ENV PYTHONPATH=/app/proto PYTHONDONTWRITEBYTECODE=1
RUN chmod -R a+rX /app/proto /app/src
USER engine
# Internal gRPC transport; still no providers, Registry or database.
CMD [".venv/bin/python", "-m", "simulation_engine.server"]
