"""Start the discovery Compose services and wait for the initial news index."""
import os
import shutil
import subprocess
import time
from pathlib import Path

import psycopg

from .scenarios.retrieval import CONFIG_KEY, DEFAULT_DSN


def start_stack():
    docker = shutil.which("docker")
    if not docker:
        raise ValueError("Для --full-stack требуется запущенный Docker с Compose. Для локального сбора и поиска запустите без этого параметра.")
    root = Path(__file__).resolve().parents[4]
    cmd = [docker, "compose", "-f", "compose.yaml", "-f", "compose.discovery.yaml"]
    services = ["news-db", "news-embeddings", "news-ranker", "news-parser", "polymarket-parser"]
    if os.getenv("DISCOVERY_PROVIDER") != "gigachat":
        cmd.extend(["--profile", "llm"])
        services.append("llm-gateway")
    if subprocess.run([*cmd, "up", "--detach", "--build", "--wait", *services], cwd=root).returncode:
        raise ValueError("Docker Compose не смог запустить сервисы Scenario Discovery.")
    print("Ожидание первых проиндексированных новостей парсера…", flush=True)
    deadline = time.monotonic() + 3600
    while time.monotonic() < deadline:
        with psycopg.connect(os.getenv("DISCOVERY_NEWS_DSN", DEFAULT_DSN), connect_timeout=8) as db:
            ready = db.execute("""
                SELECT 1 FROM news_embeddings e JOIN embedding_configs c USING (embedding_config_id)
                JOIN news n USING (article_id,content_version)
                WHERE c.config_key=%s AND n.duplicate_of_id IS NULL
                  AND n.published_at BETWEEN now() - interval '14 days' AND now() LIMIT 1
            """, (os.getenv("EMBEDDING_CONFIG_KEY", CONFIG_KEY),)).fetchone()
        if ready:
            return
        time.sleep(5)
    raise ValueError("За час парсер не подготовил векторы свежих новостей. Проверьте журналы news-parser и news-embeddings.")
