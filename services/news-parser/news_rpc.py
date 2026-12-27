"""Read the shared news index over gRPC; ingestion remains a separate process."""

import hmac
import json
import logging
import math
import os
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from urllib.request import Request, urlopen

import grpc
import psycopg
from embedder import DEFAULT_CONFIG_KEY
from polymarket import global_markets
from psycopg.rows import dict_row

pb, rpc = grpc.protos_and_services("news_parser/v1/news.proto")
LOG = logging.getLogger(__name__)
PUBLICATION = """r.article_id, left(r.title, 800) AS title,
           left(coalesce(nullif(r.body,''), r.description, r.title), 3000) AS text,
           r.published_at, left(n.source_name, 200) AS source_name"""
VISIBLE = """
    n.duplicate_of_id IS NULL AND r.published_at BETWEEN %(since)s AND %(as_of)s
      AND r.recorded_at <= %(as_of)s
      AND NOT EXISTS (SELECT 1 FROM news_revisions newer WHERE newer.article_id = r.article_id
                      AND newer.recorded_at <= %(as_of)s AND (newer.recorded_at, newer.content_version)
                                                        > (r.recorded_at, r.content_version))
"""
NEIGHBOR_FILTER = f"""
    FROM news_embeddings e
    JOIN news_revisions r USING (article_id, content_version)
    JOIN news n USING (article_id)
    WHERE e.embedding_config_id = %(config)s AND e.created_at <= %(as_of)s AND {VISIBLE}
    ORDER BY e.embedding <=> %(vector)s::vector, r.article_id LIMIT 16
"""
# Match the existing GIN expression on immutable revisions.
FTS_DOCUMENT = "to_tsvector('russian', coalesce(r.title,'') || ' ' || coalesce(r.body,'') || ' ' || coalesce(r.description,''))"
FTS_PREFIX = """
    WITH phrases AS (
        SELECT phraseto_tsquery('russian', term) AS phrase FROM unnest(%(terms)s::text[]) AS terms(term)
    ), lexical AS (
        SELECT coalesce(string_agg('(' || phrase::text || ')', ' | ')
                        FILTER (WHERE numnode(phrase) > 0), '')::tsquery AS query FROM phrases
    )
"""
FTS_FILTER = f"""
    FROM news_revisions r JOIN news n USING (article_id) CROSS JOIN lexical
    WHERE numnode(lexical.query) > 0 AND {FTS_DOCUMENT} @@ lexical.query AND {VISIBLE}
    ORDER BY ts_rank_cd({FTS_DOCUMENT}, lexical.query) DESC, r.published_at DESC, r.article_id LIMIT 8
"""


def _nearby_publications(db, params, *, lexical=False):
    prefix, condition = (FTS_PREFIX, FTS_FILTER) if lexical else ('', NEIGHBOR_FILTER)
    try:
        with db.transaction():
            return db.execute(f"{prefix} SELECT {PUBLICATION} {condition}", params).fetchall()
    except psycopg.errors.CharacterNotInRepertoire:
        # Do not let one damaged RSS revision break every portfolio search.
        neighbors = db.execute(f"{prefix} SELECT r.article_id, r.content_version {condition}", params).fetchall()
        rows = []
        for neighbor in neighbors:
            try:
                with db.transaction():
                    row = db.execute(f"""SELECT {PUBLICATION} FROM news_revisions r JOIN news n USING (article_id)
                        WHERE (r.article_id, r.content_version) = (%(article_id)s, %(content_version)s)""", neighbor).fetchone()
                if row is not None:
                    rows.append(row)
            except psycopg.errors.CharacterNotInRepertoire:
                LOG.warning("Ignoring news revision with invalid text encoding")
        return rows


def _merge_candidates(semantic, lexical):
    # Preserve both channel budgets; one revision per article is visible at as_of.
    return list({row['article_id']: row for row in [*semantic, *lexical]}.values())


def search(dsn, queries, as_of, lexical_queries=None):
    base = os.environ.get("EMBEDDING_BASE_URL", "http://news-embeddings:8000").rstrip("/")
    vectors, configs = [], set()
    for start in range(0, len(queries), 8):  # The embedding API accepts at most eight inputs.
        encoded, batch = embed_queries(base, queries[start:start + 8])
        configs.add((encoded["model"], encoded["revision"]))
        vectors.extend(batch)
    if len(configs) != 1:
        raise ValueError("Embedding configuration changed during query")
    model, revision = configs.pop()
    with psycopg.connect(dsn, row_factory=dict_row, connect_timeout=8) as db:
        db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        config = db.execute("""
            SELECT embedding_config_id FROM embedding_configs
            WHERE config_key=%s AND model_id=%s AND model_revision=%s AND dimensions=1024 AND normalize
            """, (os.getenv("EMBEDDING_CONFIG_KEY", DEFAULT_CONFIG_KEY), model, revision)).fetchone()
        batches = []
        for vector, terms in zip(vectors, lexical_queries or [()] * len(queries), strict=True):
            params = {"as_of": as_of, "since": as_of - timedelta(days=14)}
            semantic = _nearby_publications(db, {**params, "config": config["embedding_config_id"],
                                                 "vector": json.dumps(vector)}) if config else []
            lexical = _nearby_publications(db, {**params, "terms": terms}, lexical=True) if terms else []
            batches.append(_merge_candidates(semantic, lexical))
        return batches


def embed_queries(base, queries):
    request = Request(base + "/embed", data=json.dumps({"role": "query", "inputs": queries}).encode(),
                      headers={"Content-Type": "application/json"})
    with urlopen(request, timeout=300) as response:
        encoded = json.load(response)
    vectors = encoded.get("embeddings") if isinstance(encoded, dict) else None
    if (not isinstance(vectors, list) or len(vectors) != len(queries) or encoded.get("role") != "query"
            or encoded.get("normalized") is not True
            or any(not isinstance(encoded.get(k), str) or not encoded[k] for k in ("model", "revision"))
            or any(not isinstance(v, list) or len(v) != 1024
                   or any(type(x) not in (int, float) or not math.isfinite(x) for x in v) for v in vectors)):
        raise ValueError("Invalid query embeddings")
    return encoded, vectors


class NewsService(rpc.NewsParserServicer):
    def __init__(self, dsn, token):
        if not token.isascii() or not token.isalnum() or len(token) < 32:
            raise ValueError("Set NEWS_PARSER_RPC_TOKEN to 32+ ASCII letters/digits")
        self.dsn = dsn
        self.auth = f"Bearer {token}".encode()

    def authorize(self, context):
        values = [value for key, value in context.invocation_metadata() if key == "authorization"]
        if len(values) != 1 or not hmac.compare_digest(values[0].encode(), self.auth):
            context.abort(grpc.StatusCode.PERMISSION_DENIED, "News Parser capability required")

    def Search(self, request, context):
        self.authorize(context)
        try:
            as_of = datetime.fromisoformat(request.as_of)
            if as_of.utcoffset() is None or as_of.year < 2 or not 1 <= len(request.queries) <= 16:
                raise ValueError
            if any(not q.strip() or len(q) > 4000 for q in request.queries):
                raise ValueError
            lexical = [list(query.terms) for query in request.lexical_queries]
            if lexical and (len(lexical) != len(request.queries) or any(
                len(terms) > 16 or any(not term.strip() or len(term) > 120 or '\x00' in term for term in terms)
                for terms in lexical
            )):
                raise ValueError
        except ValueError:
            context.abort(grpc.StatusCode.INVALID_ARGUMENT, "Expected 1–16 queries, aligned lexical terms and a timezone-aware date")
        try:
            batches = search(self.dsn, list(request.queries), as_of, lexical)
        except (psycopg.Error, OSError, ValueError, OverflowError):
            context.abort(grpc.StatusCode.UNAVAILABLE, "News index unavailable")
        return pb.SearchResponse(batches=[pb.Matches(publications=[pb.Publication(
            **{**row, "published_at": row["published_at"].isoformat()}) for row in batch]) for batch in batches])

    def SelectMarkets(self, request, context):
        self.authorize(context)
        try:
            markets = global_markets(self.dsn)
        except (psycopg.Error, OSError, ValueError, KeyError):
            context.abort(grpc.StatusCode.UNAVAILABLE, "Polymarket unavailable")
        return pb.SelectMarketsResponse(markets=[pb.Market(id=m["id"], question=m["question"][:4000]) for m in markets])


def create_server(dsn, token):
    server = grpc.server(ThreadPoolExecutor(max_workers=4), maximum_concurrent_rpcs=4)
    rpc.add_NewsParserServicer_to_server(NewsService(dsn, token), server)
    return server


def main():
    server = create_server(os.environ["DATABASE_URL"], os.environ["NEWS_PARSER_RPC_TOKEN"])
    server.add_insecure_port(os.getenv("NEWS_PARSER_RPC_LISTEN", "0.0.0.0:50055"))
    server.start()
    server.wait_for_termination()


if __name__ == "__main__":
    main()
