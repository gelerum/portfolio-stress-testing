"""Bound the first physical-factor intake; do not infer insurance exposure from prose."""

import re
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal

# One vetted pilot, not a generic economic interpretation for any mention of Hormuz.
HORMUZ_INSURANCE = (
    "Ормузский пролив открыт, но крупные страховщики на месяц перестают покрывать проход танкеров. "
    "Другие суда продолжают ходить по прежнему расписанию."
)
PARAMETER_LABEL = "Условные параметры Ормуза:"
UNIT = "million_bbl/day"
FLOW = "baseline_tanker_oil_flow"
AFFECTED = "affected_insurance_volume_share"
CANCELLED = "unreplaced_cancelled_volume_share"
RESULT = "retained_tanker_oil_flow"
MODULE_ID = "insured_tanker_transit"
MODULE_VERSION = 1
MODULE_SHA256 = "828d8830dc30bbfcb828ce31cb55ddefb758295ff4b869cb56741bb448b230ff"

_NUM = r"\d{1,4}(?:[.,]\d{1,6})?"
_PARAMETER_LINE = re.compile(
    rf"{PARAMETER_LABEL}\s*месяц\s+(?P<month>\d{{4}}-\d{{2}});\s*"
    rf"танкерный поток\s+(?P<flow>{_NUM})\s+млн барр\./сутки;\s*"
    rf"затронуто\s+(?P<affected>{_NUM})\s*%\s+базового объёма;\s*"
    rf"после замещения отменено\s+(?P<cancelled>{_NUM})\s*%\s+затронутого объёма\.?"
)
PARAMETER_EXAMPLE = (f"{PARAMETER_LABEL} месяц 2027-01; танкерный поток 12 млн барр./сутки; "
                     "затронуто 50% базового объёма; после замещения отменено 25% затронутого объёма.")


class TankerParametersRequired(ValueError):
    """The known pilot needs explicit compatible volume assumptions."""


@dataclass(frozen=True)
class TankerParameters:
    original_description: str
    start: date
    baseline_mbd: Decimal
    affected_share: Decimal
    cancelled_share_of_affected: Decimal

    def to_explicit_assumptions(self):
        return {
            "assumption_basis": "explicit_hypothetical",
            "assumption_note": self.original_description.split("\n", 1)[1],
            "start": self.start.isoformat(), "scope": volume_scope(),
            FLOW: float(self.baseline_mbd), AFFECTED: float(self.affected_share),
            CANCELLED: float(self.cancelled_share_of_affected),
        }


def build_tanker_entry(parameters, portfolio):
    start = parameters.start
    next_month = date(start.year + (start.month == 12), start.month % 12 + 1, 1)
    end = next_month - timedelta(days=1)
    values = parameters.to_explicit_assumptions()
    flow = {"kind": "number", "unit": UNIT, "minimum": 0, "maximum": 10_000}
    share = {"kind": "number", "unit": "1", "minimum": 0, "maximum": 1}
    return {
        "portfolio_snapshot_id": portfolio[0], "portfolio_sha256": portfolio[1], "bindings": {},
        "history_start": (start - timedelta(days=1)).isoformat(),
        "modules": [{"id": MODULE_ID, "version": MODULE_VERSION, "sha256": MODULE_SHA256}],
        "base": {"schema_version": "1", "timeline": {"start": start.isoformat(), "end": end.isoformat()},
                 "fields": {FLOW: flow, AFFECTED: share, CANCELLED: share, RESULT: flow},
                 "drivers": {FLOW: {"default": values[FLOW]}, AFFECTED: {"default": values[AFFECTED]},
                             CANCELLED: {"default": 0}}},
        "stress_drivers": {CANCELLED: {"default": values[CANCELLED]}},
        "tanker_flow": {"start_date": start.isoformat(), "baseline_mbd": values[FLOW],
                        "affected_share": values[AFFECTED], "cancelled_share_of_affected": values[CANCELLED]},
        "assumptions": [f"Явные условные параметры пользователя: {values['assumption_note']}",
                        "Пролив остаётся открытым. Прочие суда, Brent и стоимость портфеля не моделируются.",
                        ("Доли считаются по объёму нефти и нефтепродуктов, не по числу судов. "
                         "Это условный расчёт, не оценка фактического эффекта отказа в страховке.")],
    }


def volume_scope():
    """The inputs declare one common route, product definition and calendar month."""
    return {"route": "hormuz", "cargo": "tanker_oil_and_oil_products", "period": "start_calendar_month",
            "flow_unit": UNIT, "affected_share_denominator": "baseline_tanker_volume",
            "cancelled_share_denominator": "affected_insurance_volume_before_replacement",
            "cancelled_share_numerator": "cancelled_volume_after_replacement"}


def parse_tanker_intake(description: str) -> TankerParameters | None:
    """Accept only the intact vetted hypothesis, optionally followed by explicit assumptions.

    Return None for other hypotheses; recognition never triggers execution by itself.
    No facts or numeric parameters are taken from the LLM or the rest of the text.
    """
    original, _, parameters = description.partition("\n")
    if original.strip() != HORMUZ_INSURANCE:
        return None
    if not parameters:
        raise TankerParametersRequired(
            "Пролив остаётся открытым, другие суда не затронуты. Для условного расчёта нужны "
            "календарный месяц, базовый танкерный объём, доля объёма у затронутых страховщиков и "
            "доля отменённого объёма внутри этой группы после замещения. "
            f"Пример формата (числа условные): {PARAMETER_EXAMPLE}"
        )
    fields = _PARAMETER_LINE.fullmatch(parameters.strip())
    if not fields:
        raise TankerParametersRequired(f"Укажите параметры без изменения исходного условия. Пример: {PARAMETER_EXAMPLE}")
    try:
        start = date.fromisoformat(fields["month"] + "-01")
    except ValueError as exc:
        raise TankerParametersRequired("Месяц условного расчёта должен быть задан в формате ГГГГ-ММ.") from exc
    flow, affected, cancelled = [Decimal(fields[name].replace(",", "."))
                                  for name in ("flow", "affected", "cancelled")]
    if start.year < 2022 or start.year > 9998 or not (0 <= affected <= 100 and 0 <= cancelled <= 100):
        raise TankerParametersRequired("Нужен допустимый календарный месяц и обе доли в диапазоне от 0 до 100%.")
    return TankerParameters(description, start, flow, affected / 100, cancelled / 100)
