FROM python:3.12-slim
COPY --from=ghcr.io/astral-sh/uv:0.9.13 /uv /usr/local/bin/uv
WORKDIR /app
COPY proto/module_registry proto/module_registry
COPY proto/review_agent proto/review_agent
COPY services/simulation-engine/pyproject.toml services/simulation-engine/
COPY services/simulation-engine/README.md services/simulation-engine/
COPY services/simulation-engine/src services/simulation-engine/src
WORKDIR /app/services/review-agent
COPY services/review-agent/pyproject.toml services/review-agent/uv.lock ./
RUN uv sync --locked --no-dev && useradd --system --no-create-home reviewer
COPY services/review-agent/*.py ./
COPY services/review-agent/scenarios scenarios
COPY services/module-registry/modules/base/*.yaml /app/services/module-registry/modules/base/
COPY services/module-registry/modules/base/README.md /app/services/module-registry/modules/base/
ENV PYTHONPATH=/app/proto
RUN chmod -R a+rX /app/proto ./scenarios /app/services/simulation-engine/src /app/services/module-registry/modules \
    && chmod a+r ./*.py /app/services/simulation-engine/README.md
USER reviewer
CMD [".venv/bin/python", "server.py"]
