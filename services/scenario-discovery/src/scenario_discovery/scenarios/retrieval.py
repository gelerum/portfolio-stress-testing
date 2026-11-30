"""Retrieve indexed parser revisions by cosine distance, then rerank by portfolio factor."""

import json
import math
import os
from datetime import timedelta
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

import psycopg
from psycopg.rows import dict_row


CONFIG_KEY = "qwen3-embedding-0.6b@97b0c614:v1"
DEFAULT_DSN = "postgresql://alfa:alfa_dev_password@127.0.0.1:55438/alfa_hack"


class RetrievalUnavailable(ValueError):
    """The live retrieval infrastructure cannot be reached."""


NEIGHBORS = """
    SELECT r.article_id, r.title, left(coalesce(nullif(r.body,''), r.description, r.title), 3000) AS text,
           r.published_at, n.source_name
    FROM news_embeddings e
    JOIN news_revisions r USING (article_id, content_version)
    JOIN news n USING (article_id)
    WHERE e.embedding_config_id = %(config)s AND n.duplicate_of_id IS NULL
      AND r.published_at BETWEEN %(since)s AND %(as_of)s
      AND e.created_at <= %(as_of)s AND r.recorded_at <= %(as_of)s
      AND NOT EXISTS (SELECT 1 FROM news_revisions newer WHERE newer.article_id = r.article_id
                      AND newer.recorded_at <= %(as_of)s AND (newer.recorded_at, newer.content_version)
                                                        > (r.recorded_at, r.content_version))
    ORDER BY e.embedding <=> %(vector)s::vector, r.article_id
    LIMIT 16
"""


def post_json(url, payload):
    request = Request(url, data=json.dumps(payload, ensure_ascii=False).encode(),
                      headers={"Content-Type": "application/json"})
    try:
        with urlopen(request, timeout=300) as response:
            return json.load(response)
    except HTTPError as error:
        raise ValueError(f"Запрос к {url} завершился с HTTP {error.code}") from None
    except (URLError, TimeoutError) as error:
        raise RetrievalUnavailable(f"Сервис поиска недоступен: {url}") from error


def ranked_news(context, as_of):
    factors = context["factors"]
    if not factors:
        return []
    queries = [f'{f["name"]}. События, влияющие на компании {", ".join(f["tickers"])}.' for f in factors]
    embeddings_url = os.getenv("DISCOVERY_EMBEDDINGS_URL", "http://127.0.0.1:8094").rstrip("/")
    ranker_url = os.getenv("DISCOVERY_RANKER_URL", "http://127.0.0.1:8095").rstrip("/")
    encoded = post_json(embeddings_url + "/embed", {"role": "query", "inputs": queries})
    vectors = encoded.get("embeddings") if isinstance(encoded, dict) else None
    if (not isinstance(vectors, list) or len(vectors) != len(factors)
            or encoded.get("role") != "query" or encoded.get("normalized") is not True
            or not encoded.get("model") or not encoded.get("revision")
            or any(not isinstance(v, list) or len(v) != 1024 or not finite_numbers(v) for v in vectors)):
        raise ValueError("Некорректные векторы поисковых запросов")
    try:
        with psycopg.connect(os.getenv("DISCOVERY_NEWS_DSN", DEFAULT_DSN),
                             row_factory=dict_row, connect_timeout=8) as db:
            db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            config = db.execute("""
                SELECT embedding_config_id FROM embedding_configs
                WHERE config_key=%s AND model_id=%s AND model_revision=%s AND dimensions=1024 AND normalize
                """, (os.getenv("EMBEDDING_CONFIG_KEY", CONFIG_KEY), encoded["model"], encoded["revision"])).fetchone()
            if not config:
                raise ValueError("В базе нет совместимого индекса новостей. Проверьте этап эмбеддингов парсера.")
            batches = [db.execute(NEIGHBORS, {"config": config["embedding_config_id"], "vector": json.dumps(v),
                                              "as_of": as_of, "since": as_of - timedelta(days=14)}).fetchall()
                       for v in vectors]
    except psycopg.Error as error:
        raise RetrievalUnavailable("Не удалось прочитать векторный индекс PostgreSQL. Проверьте DISCOVERY_NEWS_DSN и схему базы.") from error

    articles = {}
    for factor, query, rows in zip(factors, queries, batches, strict=True):
        if not rows:
            continue
        documents = [(r["title"] + "\n" + r["text"])[:4500] for r in rows]
        response = post_json(ranker_url + "/rerank", {"query": query, "documents": documents})
        scores = response.get("scores") if isinstance(response, dict) else None
        if not isinstance(scores, list) or len(scores) != len(rows) or not finite_numbers(scores):
            raise ValueError("Ранжировщик вернул неверное число или значение оценок")
        for row, margin in zip(rows, scores, strict=True):
            # Qwen returns the logit difference yes - no. A positive margin favours relevance.
            if margin <= 0:
                continue
            relevance = factor["weight"] / (1 + math.exp(-margin))
            key = row["article_id"]
            if key not in articles:
                articles[key] = {**row, "published_at": row["published_at"].isoformat(), "factor_ids": [], "relevance": 0}
            articles[key]["factor_ids"].append(factor["id"])
            articles[key]["relevance"] = max(articles[key]["relevance"], relevance)
    return sorted(articles.values(), key=lambda a: (a["relevance"], a["published_at"], a["article_id"]), reverse=True)[:8]


def finite_numbers(values):
    return all(type(value) in (float, int) and math.isfinite(value) for value in values)
