FROM python:3.12-slim
COPY --from=ghcr.io/astral-sh/uv:0.9.13 /uv /usr/local/bin/uv
WORKDIR /app
COPY services/portfolio/pyproject.toml services/portfolio/uv.lock ./
RUN uv sync --locked --no-dev
COPY proto/portfolio /app/proto/portfolio
COPY services/portfolio/portfolio_rpc.py services/portfolio/portfolio_snapshot.py ./
ENV PYTHONPATH=/app/proto PYTHONDONTWRITEBYTECODE=1
RUN chmod -R a+rX /app/proto && chmod a+r /app/*.py
USER 1000:1000
CMD [".venv/bin/python", "-m", "portfolio_rpc"]
