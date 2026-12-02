"""Start the local Discovery stack; ingestion and indexing continue in background."""
import os
import re
import shutil
import subprocess
from pathlib import Path


def start_stack():
    docker = shutil.which("docker")
    if not docker:
        raise ValueError("Для --full-stack требуется Docker Compose.")
    root = Path(__file__).resolve().parents[4]
    env_file = root / ".env"
    if not env_file.is_file():
        raise ValueError("Создайте корневой .env по шаблону .env.example для Compose.")
    # These two values are restricted to URL-safe ASCII; accept Compose's quoted or bare forms.
    pattern = re.compile(r"""^\s*(?:export\s+)?(NEWS_PARSER_RPC_TOKEN|NEWS_DB_PASSWORD)\s*=\s*(?:(['"])([A-Za-z0-9_-]+)\2|([A-Za-z0-9_-]+))(?:\s+#.*)?\s*$""")
    settings = {match[1]: match[3] or match[4] for line in env_file.read_text().splitlines()
                if (match := pattern.fullmatch(line))}
    token = os.environ.get("NEWS_PARSER_RPC_TOKEN", settings.get("NEWS_PARSER_RPC_TOKEN", ""))
    password = os.environ.get("NEWS_DB_PASSWORD", settings.get("NEWS_DB_PASSWORD", ""))
    if not re.fullmatch(r"[A-Za-z0-9_-]{16,}", password) or not re.fullmatch(r"[A-Za-z0-9]{32,}", token):
        raise ValueError("Задайте NEWS_DB_PASSWORD и NEWS_PARSER_RPC_TOKEN в корневом .env.")
    cmd = [docker, "compose", "--env-file", str(env_file), "--profile", "llm", "--profile", "discovery"]
    services = ["news-rpc", "news-ranker", "news-parser", "polymarket-parser", "llm-gateway"]
    if subprocess.run([*cmd, "up", "--detach", "--build", "--wait", *services], cwd=root).returncode:
        raise ValueError("Docker Compose не смог запустить сервисы Scenario Discovery.")
    os.environ.setdefault("NEWS_PARSER_RPC_TOKEN", token)
