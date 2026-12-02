"""Read candidates through News Parser gRPC, then rerank by portfolio factor."""

import json
import logging
import math
import os
from time import monotonic, sleep
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

import grpc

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
    factors = context["factors"]
    if not factors:
        return []
    queries = [f'{f["name"]}. События, влияющие на компании {", ".join(f["tickers"])}. '
               f'{f.get("profile_context", "")}'.strip()[:4000] for f in factors]
    if equity_close_search and (sber := next((f for f in factors if "SBER" in f["tickers"]), None)):
        factors = [*factors, sber]
        queries.append("Акции Сбербанка SBER на Московской бирже: изменение цены и итоговые котировки "
                       "на закрытии пятничной торговой сессии, в рублях и процентах. Не прогноз.")
    started = monotonic()
    response = _news_call("Search", lambda pb: pb.SearchRequest(queries=queries, as_of=as_of.isoformat()), 310)
    searched = monotonic()
    count = 0
    if len(response.batches) != len(factors):
        raise RetrievalUnavailable("News Parser вернул неверное число пакетов")
    ranker_url = os.getenv("DISCOVERY_RANKER_URL", "http://127.0.0.1:8095").rstrip("/")
    articles = {}
    fields = ("article_id", "title", "text", "published_at", "source_name")
    for factor, query, batch in zip(factors, queries, response.batches, strict=True):
        rows = [{field: getattr(pub, field) for field in fields} for pub in batch.publications]
        if not rows:
            continue
        documents = [(r["title"] + "\n" + r["text"])[:4500] for r in rows]
        result = post_json(ranker_url + "/rerank", {"query": query, "documents": documents})
        count += len(documents)
        scores = result.get("scores") if isinstance(result, dict) else None
        if (not isinstance(scores, list) or len(scores) != len(rows)
                or not all(type(v) in (float, int) and math.isfinite(v) for v in scores)):
            raise ValueError("Ранжировщик вернул неверное число или значение оценок")
        for row, margin in zip(rows, scores, strict=True):
            if margin <= 0:
                continue
            relevance = factor["weight"] / (1 + math.exp(-margin))
            key = row["article_id"]
            if key not in articles:
                articles[key] = {**row, "factor_ids": [], "relevance": 0}
            if factor["id"] not in articles[key]["factor_ids"]:
                articles[key]["factor_ids"].append(factor["id"])
            articles[key]["relevance"] = max(articles[key]["relevance"], relevance)
    LOG.info("Discovery retrieval: factors=%d candidates=%d search=%.2fs rank=%.2fs",
             len(factors), count, searched - started, monotonic() - searched)
    return sorted(articles.values(), key=lambda a: (a["relevance"], a["published_at"], a["article_id"]), reverse=True)[:limit]
