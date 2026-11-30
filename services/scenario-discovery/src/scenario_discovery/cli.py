"""Local portfolio import."""

import argparse
import json
import sys
from pathlib import Path

from .input_files.files import write_json
from .input_files.portfolio import process_portfolio
from .input_files.portfolio_file import load_portfolio


def main() -> int:
    parser = argparse.ArgumentParser(description="Приём портфеля")
    commands = parser.add_subparsers(dest="command", required=True)
    portfolio = commands.add_parser("portfolio", help="Проверить портфель из Excel или JSON")
    portfolio.add_argument("input", type=Path)
    portfolio.add_argument("--output", type=Path, default=Path("data/processed/portfolio.json"))
    args = parser.parse_args()
    try:
        if args.input.resolve() == args.output.resolve():
            raise ValueError("Входной и выходной файл должны различаться")
        write_json(args.output, process_portfolio(load_portfolio(args.input)))
    except (ValueError, OSError) as error:
        print(f"Ошибка: {error}", file=sys.stderr)
        return 1
    print(json.dumps({"output": str(args.output), "status": "ok"}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
