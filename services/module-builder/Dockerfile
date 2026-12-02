FROM python:3.12-slim
COPY --from=ghcr.io/astral-sh/uv:0.9.13 /uv /usr/local/bin/uv
WORKDIR /app
COPY proto/module_builder proto/module_builder
COPY proto/module_registry proto/module_registry
COPY services/simulation-engine/pyproject.toml services/simulation-engine/
COPY services/simulation-engine/src services/simulation-engine/src
COPY services/module-registry/modules/base/oil_supply.v1.yaml services/module-registry/modules/base/
COPY services/module-builder/pyproject.toml services/module-builder/uv.lock services/module-builder/
COPY services/module-builder/src services/module-builder/src
WORKDIR /app/services/module-builder
RUN uv sync --locked --no-dev && useradd --system --no-create-home builder
ENV PYTHONPATH=/app/proto
RUN chmod -R a+rX /app/proto /app/services/module-builder/src /app/services/simulation-engine/src /app/services/module-registry/modules
USER builder
CMD [".venv/bin/python", "-m", "t_module_builder.server"]
