FROM python:3.12-slim
COPY --from=ghcr.io/astral-sh/uv:0.9.13 /uv /usr/local/bin/uv
WORKDIR /app
COPY proto/scenario_agent proto/scenario_agent
COPY proto/result_delivery proto/result_delivery
COPY proto/simulation_service proto/simulation_service
COPY proto/module_registry proto/module_registry
COPY proto/module_builder proto/module_builder
COPY proto/review_agent proto/review_agent
COPY proto/market_data proto/market_data
COPY proto/portfolio proto/portfolio
WORKDIR /app/services/scenario-agent
COPY services/scenario-agent/pyproject.toml services/scenario-agent/uv.lock ./
COPY services/scenario-agent/scenario_workflow.py services/scenario-agent/semantic_planner.py services/scenario-agent/price_level.py services/scenario-agent/issuer_interest.py services/scenario-agent/tanker_flow_intake.py services/portfolio/portfolio_snapshot.py services/portfolio/portfolio_client.py ./
RUN uv sync --locked --no-dev && useradd --system --no-create-home scenario
ENV PYTHONPATH=/app/proto PYTHONDONTWRITEBYTECODE=1
RUN chmod -R a+rX /app/proto && chmod a+r ./*.py
USER scenario
CMD [".venv/bin/python", "scenario_workflow.py"]
