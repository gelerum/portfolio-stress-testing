"""CPU vector search for a local parser snapshot."""
import hashlib
import sqlite3
from functools import lru_cache
from pathlib import Path

import numpy as np
from huggingface_hub import hf_hub_download
from huggingface_hub.errors import LocalEntryNotFoundError
from onnxruntime import InferenceSession, SessionOptions
from tokenizers import Tokenizer

from .factors import topics

MODEL = "intfloat/multilingual-e5-small"
REVISION = "614241f622f53c4eeff9890bdc4f31cfecc418b3"
WEIGHTS = "onnx/model_qint8_avx512_vnni.onnx"
CACHE = Path(__file__).resolve().parents[3] / "data/processed/e5-vectors.sqlite3"
QUERY_TEXT = {
    "oil": "Цена нефти Brent, добыча нефти странами ОПЕК, экспорт сырой нефти",
    "fuel_supply": "Поставки нефтепродуктов, импорт и экспорт топлива, бензина и дизеля",
    "gas": "Добыча и экспорт природного газа, поставки СПГ и запасы газа",
    "rates": "Ключевая ставка центрального банка, условия кредитования, ипотека и прибыль банков",
    "fx": "Изменение курса рубля к доллару и юаню, валютная выручка российских экспортёров",
    "metals": "Мировые цены на сталь и металлы, экспорт, спрос и объёмы производства",
    "digital_ads": "Расходы на интернет-рекламу и рекламная выручка технологических компаний",
}


def model_file(name):
    try:
        return hf_hub_download(MODEL, name, revision=REVISION, local_files_only=True)
    except LocalEntryNotFoundError:
        return hf_hub_download(MODEL, name, revision=REVISION)


@lru_cache(maxsize=1)
def encoder():
    tokenizer = Tokenizer.from_file(model_file("tokenizer.json"))
    tokenizer.enable_truncation(max_length=512)
    tokenizer.enable_padding(pad_id=tokenizer.token_to_id("<pad>"), pad_token="<pad>")
    options = SessionOptions()
    options.intra_op_num_threads = 4
    session = InferenceSession(model_file(WEIGHTS), sess_options=options, providers=["CPUExecutionProvider"])
    return tokenizer, session


def encode(texts):
    tokenizer, session = encoder()
    result = []
    for start in range(0, len(texts), 8):
        tokens = tokenizer.encode_batch(texts[start:start + 8])
        mask = np.asarray([t.attention_mask for t in tokens], dtype=np.int64)
        inputs = {"input_ids": np.asarray([t.ids for t in tokens], dtype=np.int64),
                  "attention_mask": mask, "token_type_ids": np.zeros_like(mask)}
        hidden = session.run(None, {i.name: inputs[i.name] for i in session.get_inputs()})[0]
        pooled = (hidden * mask[:, :, None]).sum(axis=1) / mask.sum(axis=1)[:, None]
        result.extend((pooled / np.linalg.norm(pooled, axis=1, keepdims=True)).astype("<f4"))
    return np.stack(result)


def document_vectors(articles):
    texts = ["passage: " + a["title"] + "\n" + a["text"] for a in articles]
    keys = [hashlib.sha256((REVISION + WEIGHTS + text).encode()).hexdigest() for text in texts]
    CACHE.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(CACHE, timeout=30)
    try:
        with db:
            db.execute("CREATE TABLE IF NOT EXISTS vectors (key TEXT PRIMARY KEY, value BLOB NOT NULL)")
            cached = {}
            missing = {}
            for key, text in zip(keys, texts):
                row = db.execute("SELECT value FROM vectors WHERE key=?", (key,)).fetchone()
                if row and len(row[0]) == 384 * 4:
                    cached[key] = np.frombuffer(row[0], dtype="<f4")
                else:
                    missing[key] = text
            if missing:
                for key, vec in zip(missing, encode(list(missing.values())), strict=True):
                    db.execute("INSERT OR REPLACE INTO vectors VALUES (?,?)", (key, vec.tobytes()))
                    cached[key] = vec
            return np.stack([cached[key] for key in keys])
    finally:
        db.close()


def local_ranked_news(context, articles):
    factors = context["factors"]
    if not factors or not articles:
        return []
    queries = ["query: " + QUERY_TEXT.get(f["id"], f["name"]) for f in factors]
    similarities = encode(queries) @ document_vectors(articles).T
    ranked = {}
    for factor, scores in zip(factors, similarities, strict=True):
        count = 0
        for index in np.argsort(-scores, kind="stable"):
            score = float(scores[index])
            headline_topics = topics(articles[index]["title"])
            if headline_topics and factor["id"] not in headline_topics:
                continue
            if not headline_topics and factor["id"] not in topics(articles[index]["text"][:1200]):
                if len(scores) >= 16 and score < np.median(scores) + 0.06:
                    continue
            # E5 similarities cluster tightly. On larger archives require a
            # candidate to stand out from the background for this query.
            if not headline_topics and len(scores) >= 16 and score < np.median(scores) + 0.03:
                continue
            item = ranked.setdefault(index, {**articles[index], "factor_ids": [], "relevance": 0.0})
            item["factor_ids"].append(factor["id"])
            item["relevance"] = max(item["relevance"], factor["weight"] * score)
            count += 1
            if count == 4:
                break
    return sorted(ranked.values(), key=lambda a: a["relevance"], reverse=True)[:8]
