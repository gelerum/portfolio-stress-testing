FROM python:3.12-slim
COPY --from=ghcr.io/astral-sh/uv:0.9.13 /uv /usr/local/bin/uv
WORKDIR /app/services/scenario-discovery
COPY services/scenario-discovery/pyproject.toml services/scenario-discovery/uv.lock ./
COPY services/scenario-discovery/src ./src
RUN uv sync --locked --no-dev && useradd --system --no-create-home discovery
COPY services/scenario-discovery/run_scenarios.py ./
COPY services/scenario-discovery/examples ./examples
COPY services/news-parser/collect_news.py /app/services/news-parser/
COPY proto/news_parser /app/proto/news_parser
COPY proto/discovery_rpc /app/proto/discovery_rpc
COPY proto/market_data /app/proto/market_data
COPY proto/company_profiler /app/proto/company_profiler
COPY services/company-profiler/company_profile.py services/company-profiler/profile_client.py /app/services/company-profiler/
ENV PYTHONPATH=/app/proto:/app/services/company-profiler PYTHONDONTWRITEBYTECODE=1
RUN chmod -R a+rX /app/proto ./src ./examples /app/services/news-parser /app/services/company-profiler \
    && chmod a+r ./run_scenarios.py
USER discovery
# One-shot offline demonstration; full discovery needs external news/LLM services.
CMD [".venv/bin/python", "run_scenarios.py", "--mode", "demo"]
