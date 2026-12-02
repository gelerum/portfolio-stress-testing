FROM python:3.12-slim
COPY --from=ghcr.io/astral-sh/uv:0.9.13 /uv /usr/local/bin/uv
WORKDIR /app
COPY services/company-profiler/pyproject.toml services/company-profiler/uv.lock ./
RUN uv sync --locked --no-dev
COPY proto/company_profiler /app/proto/company_profiler
COPY services/company-profiler/company_profile.py services/company-profiler/profile_store.py services/company-profiler/profile_rpc.py services/company-profiler/profile_fetch.py services/company-profiler/import_profiles.py ./
ENV PYTHONPATH=/app/proto PYTHONDONTWRITEBYTECODE=1 PGCONNECT_TIMEOUT=3
RUN chmod -R a+rX /app/proto && chmod a+r /app/*.py
USER 1000:1000
CMD [".venv/bin/python", "-m", "profile_rpc"]
