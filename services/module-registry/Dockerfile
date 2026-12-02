FROM python:3.12-slim
COPY --from=ghcr.io/astral-sh/uv:0.9.13 /uv /usr/local/bin/uv
WORKDIR /app
COPY proto/module_registry /app/proto/module_registry
COPY services/simulation-engine/pyproject.toml /app/services/simulation-engine/
COPY services/simulation-engine/src /app/services/simulation-engine/src
COPY services/module-registry/pyproject.toml services/module-registry/uv.lock /app/services/module-registry/
COPY services/module-registry/src /app/services/module-registry/src
WORKDIR /app/services/module-registry
RUN uv sync --locked --no-dev && useradd --system --no-create-home registry
ENV PYTHONPATH=/app/proto
RUN chmod -R a+rX /app/proto /app/services/module-registry/src /app/services/simulation-engine/src
USER registry
CMD [".venv/bin/python", "-m", "t_module_registry.server"]
