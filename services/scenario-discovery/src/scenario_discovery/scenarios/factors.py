"""Demo company mappings and portfolio factor weights."""

import re
from decimal import Decimal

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
    "issuer_credit": {"name": "Кредитный риск эмитента облигаций",
                      "pattern": r"\b(?:дефолт\w*|просроч\w*|реструктуризац\w*|рефинансировани\w*|кредитн\w*\s+спред\w*)\b",
                      "event": "Что будет с портфелем, если эмитенту станет сложнее обслуживать долг?"},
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


def context_for(snapshot, profiles=None):
    profiles = profiles or {}
    positions = snapshot["positions"]
    issuer_groups = {}
    issuer_by_uid = {}
    for position in positions:
        uid = position["instrument_uid"]
        profile = profiles.get(uid, {})
        metadata = profile.get("market_metadata", {})
        issuer_id = metadata.get("moex_emitter_id")
        if (issuer_id and position["instrument_type"] in {"share", "bond"}
                and metadata.get("security_type") != "ofz_bond"):
            issuer_groups.setdefault(issuer_id, []).append(position)
            issuer_by_uid[uid] = issuer_id
    credit_groups = {key: items for key, items in issuer_groups.items()
                     if any(p["instrument_type"] == "bond" for p in items)}
    assigned = []
    for position in positions:
        kind = position["instrument_type"]
        profile = profiles.get(position["instrument_uid"])
        if kind == "share" and profile and profile["factors"]:
            ids = profile["factors"]
            if not set(ids) <= FACTORS.keys():
                raise ValueError("unsupported factor in issuer profile")
        else:
            ids = COMPANIES.get(position["ticker"].upper(), []) if kind == "share" else []
        if kind == "bond":
            ids = ["bond_rates"]
        if issuer_by_uid.get(position["instrument_uid"]) in credit_groups and "issuer_credit" not in ids:
            ids = [*ids, "issuer_credit"]
        assigned.append((position, ids))
    factors = []
    for factor_id, config in FACTORS.items():
        affected = [p for p, ids in assigned if factor_id in ids]
        weight = sum((Decimal(p["weight"]) for p in affected), Decimal(0))
        if weight:
            factor = {"id": factor_id, "name": config["name"], "weight": float(weight),
                      "tickers": [p["ticker"] for p in affected]}
            context = [profiles[p["instrument_uid"]]["factors"][factor_id]
                       for p in sorted(affected, key=lambda p: -Decimal(p["weight"]))
                       if p["instrument_uid"] in profiles and factor_id in profiles[p["instrument_uid"]]["factors"]]
            if factor_id == "issuer_credit":
                factor["issuer_groups"] = [
                    {"moex_emitter_id": key,
                     "shares": sorted({p["ticker"] for p in items if p["instrument_type"] == "share"}),
                     "bonds": sorted({p["ticker"] for p in items if p["instrument_type"] == "bond"})}
                    for key, items in sorted(credit_groups.items())]
            if context:
                factor["profile_context"] = " ".join(dict.fromkeys(context[:3]))
            factors.append(factor)
    factors.sort(key=lambda f: (-f["weight"], f["id"]))
    news_instruments = []
    for position, ids in assigned:
        if not ids or not Decimal(position["weight"]):
            continue
        metadata = profiles.get(position["instrument_uid"], {}).get("market_metadata", {})
        news_instruments.append({"ticker": position["ticker"].upper(), "kind": position["instrument_type"],
                                 "weight": float(position["weight"]), "factor_ids": sorted(set(ids)),
                                 "aliases": [metadata[key] for key in ("name", "isin") if key in metadata]})
    return {"factors": factors, "news_instruments": news_instruments,
            "coverage": float(sum((Decimal(p["weight"]) for p, ids in assigned if ids), Decimal(0))),
            "unmapped": [p["ticker"] for p, ids in assigned if not ids],
            "mapping_notice": "Использованы профили эмитентов и/или статический справочник. Это не измеренные чувствительности инструментов."}
