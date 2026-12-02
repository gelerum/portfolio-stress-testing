"""Offer a repeat of an observed move only when ranked news and MOEX agree."""

import re
from datetime import timedelta, timezone
from decimal import ROUND_HALF_UP, Decimal

from ..input_files.validation import timestamp

# Initially scoped to the enabled SBER direct-price recipe. Match the observed
# close, not causal commentary, intraday quotes, estimates or target prices.
_REPORT = re.compile(r"Акции Сбербанка в пятницу (выросли|снизились|упали) на ([0-9]{1,2},[0-9]{1,2})%"
                     r" и закрылись на ([0-9]{1,6}(?:,[0-9]{1,2})?)\s*₽\.", re.IGNORECASE)
_MOSCOW = timezone(timedelta(hours=3))


def close_move_scenario(snapshot, articles, read_close_move):
    if not read_close_move or snapshot.get("synthetic_holdings") is not True:
        return None
    if not any(row["ticker"] == "SBER" for row in snapshot["positions"]):
        return None
    cutoff = timestamp(snapshot["as_of"]).date()
    for article in articles:
        published = timestamp(article["published_at"]).astimezone(_MOSCOW).date()
        match = _REPORT.search(article["text"])
        if published.weekday() != 0 or not match:
            continue
        session = published - timedelta(days=3)
        if not 0 <= (cutoff - session).days <= 7:
            continue
        move = read_close_move("SBER", session, cutoff)
        if not move:
            continue
        close = Decimal(str(move.close))
        previous = Decimal(str(move.previous_close))
        if not close.is_finite() or not previous.is_finite() or close <= 0 or previous <= 0:
            continue
        percent = ((close / previous - 1) * 100).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        direction, pct_text, close_text = match.groups()
        reported = Decimal(pct_text.replace(",", ".")) * (1 if direction.casefold() == "выросли" else -1)
        if close != Decimal(close_text.replace(",", ".")) or not 0 < abs(percent) <= 50 or percent != reported:
            continue
        day = session.isoformat()
        return {"title": f"Повтор движения SBER {day}",
                "description": f"Повтор закрытий MOEX для SBER на {day}: {percent:+.2f}% к предыдущему закрытию. "
                               "Однократная переоценка; остальные цены неизменны. Не прогноз.",
                "factor_ids": article["factor_ids"], "source_ids": [article["article_id"]], "assumptions": []}
    return None
