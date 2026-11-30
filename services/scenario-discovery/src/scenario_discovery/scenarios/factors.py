"""Demo company mappings and portfolio factor weights."""

from decimal import Decimal
import re

# Demo editorial mappings, not calibrated financial sensitivities.
FACTORS = {
    "oil": {"name": "Нефть", "pattern": r"\b(?:нефт\w*|brent|опек)\b",
            "event": "Что будет с портфелем, если добыча нефти сократится на три месяца?"},
    "fuel_supply": {"name": "Поставки нефтепродуктов",
                    "pattern": r"\b(?:топлив\w*|бензин\w*|дизтоплив\w*|нефтепродукт\w*|нпз)\b",
                    "event": "Что будет с портфелем, если Россия увеличит импорт топлива?"},
    "gas": {"name": "Газ", "pattern": r"\b(?:газ(?:а|у|ом|е)?|газов\w*|газоснабж\w*|газохранилищ\w*|спг)\b",
            "event": "Что будет с портфелем, если поставки газа сократятся?"},
    "rates": {"name": "Ставки и банковское кредитование",
              "pattern": r"\b(?:(?:ключев\w*|процентн\w*)\s+ставк\w*|ипотек\w*|ипотечн\w*|кредитован\w*|банковскийсектор)\b",
              "event": "Что будет с портфелем, если ключевая ставка останется высокой ещё квартал?"},
    "bond_rates": {"name": "Рыночные ставки и доходность облигаций",
                   "pattern": r"\b(?:облигаци\w*|офз|купон\w*|(?:ключев\w*|процентн\w*)\s+ставк\w*)\b",
                   "event": "Что будет с портфелем, если рыночная доходность облигаций вырастет?"},
    "fx": {"name": "Курс валют",
           "pattern": r"\b(?:курс\w*\s+(?:рубл|доллар|юан|валют)|валютн\w*\s+курс|девальвац|(?:укреп\w*|ослаб\w*)\s+рубл|рубль\s+(?:укреп|ослаб|подешев|подорож))",
           "event": "Что будет с портфелем, если рубль ослабнет к доллару?"},
    "metals": {"name": "Металлы", "pattern": r"\b(?:металл\w*|сталь|выплавк\w*\s+стали|золот[оау])\b",
               "event": "Что будет с портфелем, если спрос на металлы снизится?"},
    "digital_ads": {"name": "Интернет-реклама", "pattern": r"\b(?:интернет[- ]реклам|цифров\w*\s+реклам|онлайн[- ]реклам|рекламн\w*\s+(?:бюджет|выручк))",
                    "event": "Что будет с портфелем, если рекламодатели сократят расходы на интернет-рекламу?"},
}
COMPANIES = {
    "LKOH": ["oil", "fuel_supply", "fx"], "SIBN": ["oil", "fuel_supply", "fx"], "TATN": ["oil", "fuel_supply", "fx"],
    "SNGS": ["oil", "fx"], "GAZP": ["gas", "fx"], "NVTK": ["gas", "fx"],
    "SBER": ["rates"], "T": ["rates"], "NLMK": ["metals", "fx"],
    "YDEX": ["digital_ads"], "VKCO": ["digital_ads"],
}


def topics(text):
    text = text.casefold().replace("ё", "е")
    return {key for key, factor in FACTORS.items() if re.search(factor["pattern"], text)}


def context_for(snapshot):
    positions = snapshot["positions"]
    assigned = []
    for position in positions:
        kind = position["instrument_type"]
        ids = COMPANIES.get(position["ticker"].upper(), []) if kind == "share" else []
        if kind == "bond":
            ids = ["bond_rates"]
        assigned.append((position, ids))
    factors = []
    for factor_id, config in FACTORS.items():
        affected = [p for p, ids in assigned if factor_id in ids]
        weight = sum((Decimal(p["weight"]) for p in affected), Decimal(0))
        if weight:
            factors.append({"id": factor_id, "name": config["name"], "weight": float(weight),
                            "tickers": [p["ticker"] for p in affected]})
    factors.sort(key=lambda f: (-f["weight"], f["id"]))
    return {"factors": factors,
            "coverage": float(sum((Decimal(p["weight"]) for p, ids in assigned if ids), Decimal(0))),
            "unmapped": [p["ticker"] for p, ids in assigned if not ids],
            "mapping_notice": "Связи компаний и факторов заданы вручную для демонстрации; они не являются измеренной чувствительностью акций."}
