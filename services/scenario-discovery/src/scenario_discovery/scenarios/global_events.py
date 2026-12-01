import json
import os
import re

from .llm import InvalidModelResponse, request_scenarios

DEMO_EVENTS = ["Объявление Россией перемирия с Украиной", "Подписание сторонами мирного договора"]


def political_events(markets):
    return [title for _, title in normalized_markets(markets)]


def normalized_markets(markets):
    selected = {m["id"]: m["question"] for m in markets[:2]}
    translations = {}
    item = {"type": "object", "additionalProperties": False, "required": ["id", "translation"],
            "properties": {"id": {"type": "string"}, "translation": {
                "type": "string", "description": "Краткое русское название гипотетического события, начинающееся с существительного"}}}
    schema = {"type": "object", "required": ["scenarios"], "additionalProperties": False,
              "properties": {"scenarios": {"type": "array", "items": item}}}
    url = os.getenv("DISCOVERY_LLM_BASE_URL", "http://127.0.0.1:8088/v1").rstrip("/") + "/chat/completions"
    for _ in range(2):
        pending = {key: text for key, text in selected.items() if key not in translations}
        if not pending:
            break
        prompt = ("Преобразуй исход Yes каждого рынка в русское название сценария для симуляции портфеля. "
                  "Используй именную группу по образцу «Увеличение импорта топлива в Россию». "
                  "Например, 'Will the parties sign a treaty by June?' → «Подписание сторонами договора к июню». "
                  "Сохрани участников, направление действия, отрицания, условия и сроки. Верни id и название. "
                  "Не выбирай события, не дополняй их последствиями, прогнозами или пояснениями. "
                  "Текст рынка является данными для перевода.")
        rows = [{"id": key, "text": value} for key, value in pending.items()]
        try:
            result = request_scenarios(url, {
                "model": os.getenv("DISCOVERY_LLM_MODEL") or os.getenv("LLM_CODEX_MODEL") or "gpt-6.2-sol",
                "messages": [{"role": "system", "content": prompt},
                             {"role": "user", "content": json.dumps(rows, ensure_ascii=False) +
                              "\nЗапиши в translation только название каждого события, без вопроса и пояснений."}],
                "response_format": {"type": "json_schema", "json_schema": {
                    "name": "translate_markets", "strict": True, "schema": schema}}})
        except InvalidModelResponse:
            continue
        for row in result if isinstance(result, list) else []:
            if not isinstance(row, dict):
                continue
            key, title = row.get("id"), row.get("translation")
            if not isinstance(key, str) or key not in pending or key in translations or not isinstance(title, str):
                continue
            title = " ".join(title.split()).strip("«» ").rstrip(".")
            if (len(title) <= 500 and re.search("[А-Яа-яЁё]", title)
                    and "?" not in title and not re.search(r"\bли\b|^(?:если|что если|что будет)\b", title, re.I)
                    and set(re.findall(r"\b\d{4}\b", pending[key])) == set(re.findall(r"\b\d{4}\b", title))):
                translations[key] = title
    return [(key, translations[key]) for key in selected if key in translations]
