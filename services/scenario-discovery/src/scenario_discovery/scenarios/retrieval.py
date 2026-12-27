"""Read candidates through News Parser gRPC, then rerank by portfolio factor."""

import json
import logging
import math
import os
from time import monotonic, sleep
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

import grpc

from .news_events import group_events
from .news_queries import news_queries

LOG = logging.getLogger(__name__)


class RetrievalUnavailable(ValueError):
    """The live retrieval infrastructure cannot be reached."""


def post_json(url, payload):
    request = Request(url, data=json.dumps(payload, ensure_ascii=False).encode(),
                      headers={"Content-Type": "application/json"})
    # A busy worker usually needs tens of seconds to finish its current batch.
    # Retry only HTTP 429, with at most 47 seconds of backoff per batch.
    for delay in (1, 2, 4, 8, 16, 16, 0):
        try:
            with urlopen(request, timeout=300) as response:
                return json.load(response)
        except HTTPError as error:
            status = error.code
            error.close()
            if status != 429 or not delay:
                raise RetrievalUnavailable(f"Ранжировщик вернул HTTP {status}") from None
            sleep(delay)
        except (URLError, TimeoutError) as error:
            raise RetrievalUnavailable(f"Сервис поиска недоступен: {url}") from error


def _news_call(method, message, timeout):
    token = os.getenv("NEWS_PARSER_RPC_TOKEN")
    if not token:
        raise RetrievalUnavailable("Укажите NEWS_PARSER_RPC_TOKEN")
    pb, rpc = grpc.protos_and_services("news_parser/v1/news.proto")
    target = os.getenv("NEWS_PARSER_RPC_TARGET", "127.0.0.1:50055")
    with grpc.insecure_channel(target) as channel:
        try:
            return getattr(rpc.NewsParserStub(channel), method)(message(pb), timeout=timeout,
                                                               metadata=(("authorization", f"Bearer {token}"),))
        except grpc.RpcError as error:
            raise RetrievalUnavailable(f"News Parser: {error.code().name}") from error


def select_markets():
    response = _news_call("SelectMarkets", lambda pb: pb.SelectMarketsRequest(), 60)
    return [{"id": m.id, "question": m.question} for m in response.markets]


def ranked_news(context, as_of, *, limit=8, equity_close_search=False):
    queries = news_queries(context, equity_close_search=equity_close_search)
    if not queries:
        return []
    started = monotonic()
    response = _news_call("Search", lambda pb: pb.SearchRequest(
        queries=[q.text for q in queries], as_of=as_of.isoformat(),
        lexical_queries=[{"terms": q.terms} for q in queries]), 310)
    searched = monotonic()
    count = 0
    if len(response.batches) != len(queries):
        raise RetrievalUnavailable("News Parser вернул неверное число пакетов")
    ranker_url = os.getenv("DISCOVERY_RANKER_URL", "http://127.0.0.1:8095").rstrip("/")
    articles = {}
    fields = ("article_id", "title", "text", "published_at", "source_name")
    for query, batch in zip(queries, response.batches, strict=True):
        rows = [{field: getattr(pub, field) for field in fields} for pub in batch.publications]
        if not rows:
            continue
        documents = [(r["title"] + "\n" + r["text"])[:4500] for r in rows]
        result = post_json(ranker_url + "/rerank", {"query": query.text, "documents": documents})
        count += len(documents)
        scores = result.get("scores") if isinstance(result, dict) else None
        if (not isinstance(scores, list) or len(scores) != len(rows)
                or not all(type(v) in (float, int) and math.isfinite(v) for v in scores)):
            raise ValueError("Ранжировщик вернул неверное число или значение оценок")
        for row, margin in zip(rows, scores, strict=True):
            if margin <= 0:
                continue
            relevance = query.weight / (1 + math.exp(-margin))
            key = row["article_id"]
            candidate = articles.setdefault(key, {**row, "factor_ids": [], "relevance": 0, "ticker_scope": {}})
            for factor_id in query.factor_ids:
                if factor_id not in candidate["factor_ids"]:
                    candidate["factor_ids"].append(factor_id)
                prior = candidate["ticker_scope"].setdefault(factor_id, [])
                candidate["ticker_scope"][factor_id] = (
                    sorted(set(prior).union(query.scope)) if prior is not None and query.scope else None
                )
            candidate["relevance"] = max(candidate["relevance"], relevance)
    ranked = sorted(articles.values(), key=lambda a: (a["relevance"], a["published_at"], a["article_id"]), reverse=True)
    # The verified close path needs the original price evidence before grouping.
    events = ranked if equity_close_search else group_events(ranked)
    LOG.info("Discovery retrieval: queries=%d candidates=%d events=%d search=%.2fs rank=%.2fs",
             len(queries), count, len(events), searched - started, monotonic() - searched)
    return events[:limit]
