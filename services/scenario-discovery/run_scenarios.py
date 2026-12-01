"""Run the Scenario Discovery prototype in the PyCharm Run console."""

import argparse
import os
import shutil
import sys
from datetime import UTC, datetime
from pathlib import Path

SERVICE_DIR = Path(__file__).resolve().parent

# Support running this file directly from PyCharm before installing the package.
sys.path.insert(0, str(SERVICE_DIR / "src"))
sys.path.append(str(SERVICE_DIR.parents[1] / "proto"))
sys.path.insert(0, str(SERVICE_DIR.parent / "news-parser"))

from collect_news import update_snapshot
from scenario_discovery.stack import start_stack
from scenario_discovery.scenarios.global_events import DEMO_EVENTS, political_events
from scenario_discovery.scenarios.retrieval import RetrievalUnavailable, select_markets
from scenario_discovery.input_files.news_client import DEFAULT_NEWS, load_news
from scenario_discovery.input_files.portfolio_file import load_portfolio
from scenario_discovery.input_files.validation import timestamp
from scenario_discovery.scenarios.discovery import discover, user_scenario
from scenario_discovery.scenarios.llm import GenerationDeclined


def load_global_markets():
    """Use the same database as indexed news, without blocking a local news fallback."""
    try:
        return select_markets()
    except RetrievalUnavailable as error:
        print(f"Polymarket недоступен: {error}", file=sys.stderr)
        return []


def main() -> int:
    parser = argparse.ArgumentParser(description="Подбор тестовых сценариев для портфеля")
    parser.add_argument("--portfolio", type=Path, action="append", help="Путь к Excel или JSON, можно указать несколько раз")
    parser.add_argument("--news", type=Path, help="Явный JSON для автономного прогона вместо векторного индекса")
    parser.add_argument("--as-of", help="Дата оценки новостей в ISO 8601 с часовым поясом")
    parser.add_argument("--custom", help="Вернуть пользовательский сценарий дословно")
    stack = parser.add_mutually_exclusive_group()
    stack.add_argument("--full-stack", action="store_true", help="Требовать полный стек Docker Compose")
    stack.add_argument("--local", action="store_true", help="Использовать локальный парсер и E5 без Docker")
    parser.add_argument("--mode", choices=("demo", "llm"), default="llm", help="Режим подготовки сценария")
    args = parser.parse_args()

    examples = SERVICE_DIR / "examples/portfolios"
    portfolios = args.portfolio or [examples / "oil_portfolio.xlsx", examples / "banking_portfolio.xlsx"]
    try:
        if args.custom is not None:
            print(user_scenario(args.custom))
            return 0
        live = args.mode == "llm"
        global_titles = DEMO_EVENTS
        status = 0
        full_stack = False
        if live:
            configured_services = any(os.getenv(k) for k in ("NEWS_PARSER_RPC_TARGET", "DISCOVERY_RANKER_URL"))
            full_stack = args.full_stack or (not args.local and not args.news and not args.as_of
                                             and not configured_services and bool(shutil.which("docker")))
            if full_stack:
                if args.news:
                    raise ValueError("--full-stack использует PostgreSQL и несовместим с --news")
                start_stack()
            try:
                global_titles = political_events(load_global_markets())
            except (OSError, ValueError, KeyError) as error:
                print(f"Глобальные события недоступны: {error}", file=sys.stderr)
                global_titles = []
                status = 1
        news_file = args.news or (None if live else DEFAULT_NEWS)
        assessment = timestamp(args.as_of) if args.as_of else (datetime.now(UTC) if live else None)
        news_by_date = {}
        local_vector_search = live and news_file is not None
        for path in portfolios:
            snapshot = load_portfolio(path)
            if not isinstance(snapshot, dict):
                raise ValueError("Снимок портфеля должен быть объектом")
            as_of = assessment or timestamp(snapshot.get("as_of"))
            if news_file and as_of not in news_by_date:
                news_by_date[as_of] = load_news(news_file, as_of)
                print(f"Новости: {news_file.name}, к {as_of:%Y-%m-%d %H:%M %z}, "
                      f"публикаций за 14 дней: {len(news_by_date[as_of]['articles'])}", flush=True)
            try:
                request = {
                    "portfolio": snapshot,
                    "as_of": as_of.isoformat(),
                    **({"news_pack": news_by_date[as_of]} if news_file else {}),
                    "mode": args.mode,
                    "local_vector_search": local_vector_search,
                }
                try:
                    if args.local and live and not news_file:
                        raise RetrievalUnavailable("Выбран локальный режим")
                    result = discover(request)
                except RetrievalUnavailable:
                    if full_stack:
                        raise
                    archive = SERVICE_DIR.parent / "news-parser/data/latest.json"
                    if not args.as_of:
                        print("Проверка обновлений новостного парсера…", flush=True)
                        try:
                            update_snapshot()
                        except (ValueError, OSError) as error:
                            if not archive.exists():
                                raise
                            print(f"{error} Используется предыдущий снимок.", file=sys.stderr)
                        assessment = as_of = datetime.now(UTC)
                        request["as_of"] = as_of.isoformat()
                    if not archive.is_file():
                        raise ValueError("Поиск недоступен и локальный архив отсутствует. Запустите сервисы из корневого compose.yaml или укажите --news.")
                    pack = load_news(archive, as_of)
                    if not pack["articles"]:
                        raise ValueError("Поиск недоступен, в локальном архиве нет публикаций за выбранные 14 дней.")
                    print(f"Локальный векторный поиск E5 на CPU: {len(pack['articles'])} публикаций из latest.json.", flush=True)
                    local_vector_search = True
                    news_file = archive
                    news_by_date[as_of] = pack
                    result = discover({**request, "news_pack": pack, "local_vector_search": True})
            except (GenerationDeclined, ValueError, OSError) as error:
                print(f"{path.name}: подбор по портфелю недоступен: {error}", flush=True)
                status = 1
            else:
                print_result(path.name, result)
            print("\nГлобальная политика" + (" (учебные примеры)" if not live else " · гипотезы Polymarket"))
            for number, title in enumerate(global_titles, 1):
                print(f"{number}. {title}")
            if len(global_titles) < 2:
                print(f"Подобрано глобальных сценариев: {len(global_titles)} из 2.")
    except (ValueError, OSError) as error:
        print(f"Ошибка: {error}", file=sys.stderr)
        return 1

    return status


def print_result(filename: str, result: dict) -> None:
    portfolio = result["portfolio"]
    context = result["context"]
    mode = "демонстрационные шаблоны" if result["mode"] == "demo" else "генерация через LLM"
    print(f"\n=== {filename} · {mode} ===")
    print(f"Портфель {portfolio['portfolio_snapshot_id']}: "
          f"{portfolio['total_positions_value']} {portfolio['valuation_currency']}")
    print(f"Покрытие справочником: {context['coverage']:.1%}")
    for warning in portfolio["warnings"]:
        print(warning)
    if context["unmapped"]:
        print("Позиции без разметки: " + ", ".join(context["unmapped"]))

    print("\nФакторы портфеля")
    if not context["factors"]:
        print("Для этого портфеля факторов в справочнике нет.")
    for factor in context["factors"]:
        tickers = ", ".join(factor["tickers"])
        print(f"  {factor['name']}: {factor['weight']:.1%} ({tickers})")

    print(f"\nНайдено подходящих публикаций для подбора: {len(result['articles'])}")
    if result["mode"] == "llm":
        for article in result["articles"]:
            print(f"  {article['title']}")
    if not result["scenarios"]:
        print("Подходящих сценариев нет. Попробуйте другой набор новостей или свою гипотезу.")
    elif result["mode"] == "llm" and len(result["scenarios"]) == 1:
        print("По отобранным новостям удалось подтвердить один отдельный сценарий.")
    print("\nСценарии по портфелю")
    for number, scenario in enumerate(result["scenarios"], start=1):
        print(f"\n{number}. {scenario['title']}")


if __name__ == "__main__":
    # PyCharm captures output through a pipe, where Windows can default to a legacy encoding.
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    raise SystemExit(main())
