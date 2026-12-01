FROM python:3.14-slim
COPY --from=ghcr.io/astral-sh/uv:0.13.1 /uv /usr/local/bin/uv
RUN apt-get update && apt-get install -y --no-install-recommends tesseract-ocr tesseract-ocr-rus \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY services/news-parser/pyproject.toml services/news-parser/uv.lock ./
RUN uv sync --locked --no-dev --no-cache
COPY services/news-parser/*.py ./
COPY proto/news_parser /app/proto/news_parser
ENV PYTHONPATH=/app/proto
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 PATH=/app/.venv/bin:$PATH
CMD ["python", "run_parser.py"]
