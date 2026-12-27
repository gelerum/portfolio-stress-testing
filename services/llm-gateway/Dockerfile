FROM node:22-bookworm-slim AS codex
RUN npm install -g @openai/codex@0.171.0

FROM python:3.14-slim-bookworm
COPY --from=ghcr.io/astral-sh/uv:0.9.13 /uv /usr/local/bin/uv
COPY --from=codex /usr/local/bin/node /usr/local/bin/node
COPY --from=codex /usr/local/lib/node_modules/@openai /usr/local/lib/node_modules/@openai
RUN apt-get update && apt-get install -y --no-install-recommends libstdc++6 \
    && rm -rf /var/lib/apt/lists/* \
    && ln -s /usr/local/lib/node_modules/@openai/codex/bin/codex.js /usr/local/bin/codex \
    && install -d -m 0700 -o 65534 -g 65534 /codex-home /var/log/llm-gateway \
    && install -m 0600 -o 65534 -g 65534 /dev/null /codex-home/.volume-init \
    && install -m 0600 -o 65534 -g 65534 /dev/null /var/log/llm-gateway/requests.jsonl
WORKDIR /app
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev
COPY --chown=65534:65534 gateway.py codex_backend.py .
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 HOME=/codex-home CODEX_HOME=/codex-home
ENV LLM_REQUEST_LOG_PATH=/var/log/llm-gateway/requests.jsonl
USER 65534:65534
EXPOSE 8080
CMD [".venv/bin/python", "gateway.py"]
