FROM python:3.12-slim
COPY --from=ghcr.io/astral-sh/uv:0.9.13 /uv /usr/local/bin/uv
WORKDIR /app
COPY proto/market_data /app/proto/market_data
COPY services/market-data/pyproject.toml services/market-data/uv.lock ./
COPY services/market-data/*.py ./
RUN uv sync --locked --no-dev --extra rpc && useradd --system --no-create-home market
ENV PYTHONPATH=/app/proto PYTHONDONTWRITEBYTECODE=1
RUN chmod -R a+rX /app/proto && chmod a+r /app/*.py \
    && install -d -m 0770 -o 1000 -g 1000 /market-recovery
USER market
# Tools mode by default. Compose overrides the command for the read-only RPC.
CMD [".venv/bin/python", "-c", "from api import list_series; print(list_series())"]
