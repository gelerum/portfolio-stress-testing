"""Расчёт потерь портфеля по траекториям симуляции."""

from collections.abc import Iterable
from math import isfinite


def calculate_risk(
    starting_portfolio_rub: float,
    portfolio_values_rub: Iterable[float],
) -> float:
    """Возвращает максимальную потерю от старта в долях."""
    if not isfinite(starting_portfolio_rub) or starting_portfolio_rub <= 0:
        raise ValueError("Стартовая стоимость должна быть положительной и конечной.")

    values = list(portfolio_values_rub)
    if not values or not all(map(isfinite, values)):
        raise ValueError("Нужна непустая траектория с конечными оценками портфеля.")

    worst_value = min(starting_portfolio_rub, min(values))
    loss = (starting_portfolio_rub - worst_value) / starting_portfolio_rub
    if not isfinite(loss):
        raise ValueError("Результат расчёта потерь должен быть конечным.")
    return loss


def calculate_var(losses: Iterable[float], confidence: float = 0.95) -> float:
    """Возвращает квантиль потерь в долях.

    На входе одна максимальная потеря на прогон одного события и горизонта.
    Все прогоны имеют одинаковый вес.
    """
    if not 0 < confidence < 1:
        raise ValueError("Уровень доверия должен быть строго между 0 и 1.")

    ordered_losses = sorted(losses)
    if not ordered_losses or any(not isfinite(loss) or loss < 0 for loss in ordered_losses):
        raise ValueError("Нужна непустая выборка конечных неотрицательных потерь.")

    count = len(ordered_losses)
    return next(loss for rank, loss in enumerate(ordered_losses, start=1) if rank / count >= confidence)
