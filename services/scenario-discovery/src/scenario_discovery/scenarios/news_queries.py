"""Bounded entity, industry and cross-portfolio queries; no generated aliases."""

from dataclasses import dataclass
from itertools import zip_longest

MAX_QUERIES = 16
SECTORS = {
    "oil_gas": ("Нефтегазовая отрасль", ("экспорт нефти", "нефтепродукты", "поставки газа", "СПГ"),
                {"oil", "gas", "fuel_supply"}),
    "banks": ("Банковский сектор", ("банковский сектор", "кредитование", "ипотека"), {"rates"}),
    "metals": ("Металлургия", ("металлургия", "выплавка стали", "экспорт стали"), {"metals"}),
    "digital": ("Рынок интернет-рекламы", ("интернет-реклама", "рекламные бюджеты"), {"digital_ads"}),
}
SECTOR_BY_TICKER = {
    **dict.fromkeys(("LKOH", "SIBN", "TATN", "SNGS", "GAZP", "NVTK"), "oil_gas"),
    "SBER": "banks", "T": "banks", "NLMK": "metals", "YDEX": "digital", "VKCO": "digital",
}
ISSUER_ALIASES = {
    "LKOH": ("Лукойл",), "SIBN": ("Газпром нефть",), "TATN": ("Татнефть",),
    "SNGS": ("Сургутнефтегаз",), "GAZP": ("Газпром",), "NVTK": ("Новатэк",),
    "SBER": ("Сбербанк", "Сбер"), "T": ("Т-Банк", "Т-Технологии"), "NLMK": ("НЛМК",),
    "YDEX": ("Яндекс",), "VKCO": ("ВК", "VK"),
}
FACTOR_TERMS = {
    "oil": ("нефть", "Brent", "ОПЕК"), "gas": ("поставки газа", "СПГ"),
    "fuel_supply": ("нефтепродукты", "НПЗ", "бензин", "дизельное топливо"),
    "rates": ("ключевая ставка", "ставки по кредитам", "ипотека"),
    "bond_rates": ("доходность облигаций", "ОФЗ", "ключевая ставка"),
    "issuer_credit": ("дефолт", "просрочка купона", "реструктуризация долга"),
    "fx": ("курс рубля", "девальвация", "курс доллара", "курс юаня"),
    "metals": ("сталь", "спрос на металлы"), "digital_ads": ("цифровая реклама", "интернет-реклама"),
}


@dataclass(frozen=True)
class NewsQuery:
    text: str
    terms: tuple[str, ...]
    factor_ids: tuple[str, ...]
    weight: float
    scope: tuple[str, ...] = ()  # empty: entire factor, not a sector/issuer subset


def _terms(values):
    return tuple({v.strip().casefold(): v.strip() for v in values
                  if isinstance(v, str) and 1 < len(v.strip()) <= 120 and '\x00' not in v}.values())[:16]


def news_queries(context, *, equity_close_search=False):
    factors = context["factors"]
    queries = []
    for f in factors:
        terms = FACTOR_TERMS.get(f.get("id"), (f["name"],))
        query = (f'{f["name"]}. События, влияющие на компании {", ".join(f["tickers"])}. '
                 f'{f.get("profile_context", "")}').strip()[:4000]
        queries.append(NewsQuery(query, terms, (f.get("id", ""),), f.get("weight", 0)))
    if equity_close_search and (sber := next((f for f in factors if "SBER" in f["tickers"]), None)):
        queries.append(NewsQuery(
            "Акции Сбербанка SBER на Московской бирже: изменение цены и итоговые котировки "
            "на закрытии пятничной торговой сессии, в рублях и процентах. Не прогноз.",
            ("акции Сбербанка", "закрытие торгов", "SBER"), (sber["id"],), sber["weight"]))

    issuers, sectors = [], {}
    for item in context.get("news_instruments", []):
        ticker, ids, weight = item["ticker"], set(item["factor_ids"]), item["weight"]
        terms = _terms((*ISSUER_ALIASES.get(ticker, ()), *item["aliases"], ticker))
        if terms:
            issuers.append(NewsQuery(f'События именно по эмитенту или выпуску: {", ".join(terms)}.',
                                     terms, tuple(sorted(ids)), weight, (ticker,)))
        if item["kind"] == "share" and (sector := SECTOR_BY_TICKER.get(ticker)):
            relevant = ids & SECTORS[sector][2]
            if relevant:
                current_ids, current_weight, tickers = sectors.get(sector, (set(), 0.0, set()))
                sectors[sector] = (current_ids | relevant, current_weight + weight, tickers | {ticker})
    industry = []
    for sector, (ids, weight, tickers) in sectors.items():
        name, terms, _ = SECTORS[sector]
        industry.append(NewsQuery(f'Отраслевые события: {name}. {"; ".join(terms)}.',
                                  terms, tuple(sorted(ids)), weight, tuple(sorted(tickers))))
    for pair in zip_longest(sorted(industry, key=lambda q: -q.weight), sorted(issuers, key=lambda q: -q.weight)):
        queries.extend(query for query in pair if query is not None)
    return queries[:MAX_QUERIES]
