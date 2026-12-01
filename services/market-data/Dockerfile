FROM python:3.12-slim
COPY --from=ghcr.io/astral-sh/uv:0.9.13 /uv /usr/local/bin/uv
WORKDIR /app
COPY services/market-data/pyproject.toml services/market-data/uv.lock ./
COPY services/market-data/*.py ./
RUN uv sync --locked --no-dev && useradd --system --no-create-home market
ENV PYTHONDONTWRITEBYTECODE=1
USER market
# Python library, not an HTTP daemon. Override the command for a data request.
CMD [".venv/bin/python", "-c", "from api import list_series; print(list_series())"]
