"""Read bounded UTF-8 inputs without modifying the original files."""

import json
from pathlib import Path

MAX_FILE_BYTES = 5_000_000


def read_bytes(path: Path) -> bytes:
    with path.open("rb") as stream:
        content = stream.read(MAX_FILE_BYTES + 1)
    if len(content) > MAX_FILE_BYTES:
        raise ValueError(f"Файл превышает {MAX_FILE_BYTES} байт: {path}")
    return content


def read_text(path: Path) -> str:
    return read_bytes(path).decode("utf-8-sig")


def read_json(path: Path):
    return json.loads(read_text(path))


def write_json(path: Path, value) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
