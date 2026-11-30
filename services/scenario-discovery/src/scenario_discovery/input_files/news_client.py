"""Read explicitly supplied JSON for offline runs."""
import json
from datetime import datetime, timedelta
from pathlib import Path

from .news_file import MAX_INPUT_BYTES, prepare_news


DEFAULT_NEWS = Path(__file__).resolve().parents[3] / "examples/news.json"


def load_news(path: Path, as_of: datetime) -> dict:
    with path.open("rb") as stream:
        data = stream.read(MAX_INPUT_BYTES + 1)
    if len(data) > MAX_INPUT_BYTES:
        raise ValueError("Слишком большой файл новостей")
    return prepare_news(json.loads(data), as_of=as_of, since=as_of - timedelta(days=14), limit=100)
