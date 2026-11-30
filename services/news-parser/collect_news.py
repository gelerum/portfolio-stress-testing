"""PyCharm entry point for the full team parser."""
import os
import subprocess
import sys
import time
from polymarket import refresh_markets
from pathlib import Path


def update_snapshot():
    project = Path(__file__).resolve().parents[2] / "legacy/alpha/parser"
    python = project / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    if not python.is_file():
        raise ValueError(f'Для автообновления установите командный парсер: uv sync --project "{project}" --frozen')
    result = subprocess.run([str(python), str(Path(__file__).with_name("refresh_snapshot.py"))],
                            env={**os.environ, "PYTHONUTF8": "1"})
    if result.returncode:
        raise ValueError("Парсер не смог обновить локальные новости.")


if __name__ == "__main__":
    if "--local" in sys.argv:
        while True:
            try:
                refresh_markets()
            except (OSError, ValueError, KeyError) as error:
                print(f"Polymarket: {error}", file=sys.stderr, flush=True)
            try:
                update_snapshot()
            except (OSError, ValueError) as error:
                print(error, file=sys.stderr, flush=True)
                if "--watch" not in sys.argv:
                    raise SystemExit(1)
            if "--watch" not in sys.argv:
                break
            time.sleep(1800)
        raise SystemExit(0)
    project = Path(__file__).resolve().parents[2] / "legacy/alpha/parser"
    python = project / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    if not python.is_file():
        raise SystemExit(f'Подготовьте командный парсер: uv sync --project "{project}" --frozen')
    env = os.environ.copy()
    env.setdefault("PARSE_WINDOW_DAYS", "14")
    raise SystemExit(subprocess.call([str(python), str(project / "run_parser.py"), *sys.argv[1:]],
                                     cwd=project, env=env))
