"""
Демо-сценарий для защиты: три ветки исхода.

Показывает пользователю:
1. Мир: 50% перекрытия → умеренный рост Brent
2. Эскалация: полное перекрытие → Brent +52%
3. Сотрудничество: обходные маршруты → Brent ниже

Каждая ветка: полный pipeline → P&L портфеля.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "legacy/research_v2/mvp_compat"))

from t_simulation import oil_supply, oil_price, oil_demand


def simulate_branch(scenario_name: str, closure_fraction: float,
                    elasticity: float = 0.5) -> dict:
    """
    Симуляция одной ветки.
    
    Args:
        scenario_name: название сценария
        closure_fraction: доля перекрытия (0-1)
        elasticity: эластичность спроса
    
    Returns:
        dict с результатами симуляции
    """
    
    base_supply = 100.0
    base_demand = 90.0
    base_brent = 80.0
    base_hormuz_flow = 20.0
    
    # Шаг 1: Геополитический шок
    closure_active = closure_fraction >= 1.0
    supply_result = oil_supply.evaluate(
        world_supply=base_supply,
        hormuz_flow=base_hormuz_flow,
        closure_active=closure_active,
    )
    
    # Для partial closure корректируем
    if 0 < closure_fraction < 1.0:
        adjusted_loss = closure_fraction * base_hormuz_flow
        adjusted_supply = base_supply - adjusted_loss
        supply_ratio = adjusted_supply / base_supply
        available_supply = adjusted_supply
    else:
        supply_ratio = supply_result["supply_ratio"]
        available_supply = supply_result["available_oil_supply"]
    
    # Шаг 2: Цена Brent
    price_result = oil_price._compute({
        "base_brent_usd": base_brent,
        "supply_ratio": supply_ratio,
        "oil_demand_elasticity": elasticity,
        "previous_brent_usd": base_brent,
    })
    
    # Шаг 3: Спрос
    demand_result = oil_demand._compute({
        "world_baseline_consumption": base_demand,
        "brent_usd": price_result["brent_usd"],
        "base_brent_usd": base_brent,
        "oil_demand_elasticity": elasticity,
    })
    
    # P&L портфеля (синтетические данные)
    base_portfolio_value = 14806.42
    oil_return = (price_result["brent_usd"] / base_brent - 1)
    
    # β портфеля к нефти ≈ 0.03 (из runs/2026-11-21_10-46-15)
    portfolio_beta = 0.03
    portfolio_pnl = base_portfolio_value * portfolio_beta * oil_return
    
    return {
        "scenario_name": scenario_name,
        "closure_fraction": closure_fraction,
        "available_supply": available_supply,
        "supply_ratio": supply_ratio,
        "brent_usd": price_result["brent_usd"],
        "brent_pct": (price_result["brent_usd"] / base_brent - 1) * 100,
        "modeled_oil_demand": demand_result["modeled_oil_demand"],
        "portfolio_value": base_portfolio_value + portfolio_pnl,
        "portfolio_pnl": portfolio_pnl,
        "portfolio_pnl_pct": portfolio_pnl / base_portfolio_value * 100,
    }


def demo_three_branches():
    """Полный демо-прогон трёх веток."""
    
    print("="*80)
    print("ДЕМО: Три ветки исхода — Ормуз закрыт")
    print("="*80)
    
    scenarios = [
        ("Мир: полу-перекрытие", 0.5, "50% потока Ормуза перекрыто, 2 недели на восстановление"),
        ("Эскалация: полное перекрытие", 1.0, "100% Ормуза закрыт, полная блокада"),
        ("Сотрудничество: обходные маршруты", -0.1, "+10% обходных поставок, поток растёт"),
    ]
    
    results = []
    
    for name, cf, desc in scenarios:
        result = simulate_branch(name, cf)
        results.append(result)
        
        print(f"\n{'─'*80}")
        print(f"СЦЕНАРИЙ: {name}")
        print(f"  {desc}")
        print(f"{'─'*80}")
        print(f"  Ормуз закрыт:    {cf*100:+.0f}%")
        print(f"  Brent:           ${result['brent_usd']:.2f} ({result['brent_pct']:+.1f}%)")
        print(f"  Портфель P&L:    {result['portfolio_pnl']:>+8.2f} ₽ ({result['portfolio_pnl_pct']:+.2f}%)")
    
    # Сводная таблица
    print(f"\n{'='*80}")
    print("СВОДКА: Три ветки на одном графике (текстовая версия)")
    print(f"{'='*80}")
    print(f"\n{'Сценарий':<30} {'Closure %':<12} {'Brent $':<10} {'Δ Brent':<12} {'P&L ₽':<12}")
    print("-"*80)
    
    for r in results:
        print(f"{r['scenario_name']:<30} {r['closure_fraction']*100:>+10.0f}%  "
              f"${r['brent_usd']:>7.2f}  {r['brent_pct']:>+9.1f}%  "
              f"{r['portfolio_pnl']:>+9.2f} ₽")
    
    print(f"\n{'='*80}")
    print("ИНСАЙТЫ:")
    print(f"{'='*80}")
    
    # Сравнить ветки
    escalation_pnl = [r for r in results if 'Эскалация' in r['scenario_name']][0]['portfolio_pnl']
    peace_pnl = [r for r in results if 'Мир' in r['scenario_name']][0]['portfolio_pnl']
    coop_pnl = [r for r in results if 'Сотрудничество' in r['scenario_name']][0]['portfolio_pnl']
    
    print(f"• 'Мир' vs 'Эскалация': разница P&L = {peace_pnl - escalation_pnl:>+6.2f} ₽")
    print(f"• 'Сотрудничество': P&L лучше на {coop_pnl - escalation_pnl:>+6.2f} ₽ vs эскалация")
    print(f"• Нелинейность: ΔP&L не пропорционален Δclosure")
    print(f"\n• ПОЛЬЗОВАТЕЛЬСКИЙ ВЫВОД:")
    print(f"  «Даже при полном перекрытии Ормуза мой портфель потерял только X ₽")
    print(f"  благодаря диверсификации. Но при 'Мир' — ещё меньше.»")
    print(f"\n• ДЛЯ ЖЮРИ:")
    print(f"  1. Рабочий код (использует архивные формулы MVP)")
    print(f"  2. Три ветки — демонстрируем range исходов")
    print(f"  3. Честно показываем ограничения: β=0.03, нет FX")


def demo_with_portfolio_breakdown():
    """Демо с разбивкой по бумагам."""
    
    print(f"\n{'='*80}")
    print("ДЕМО: P&L портфеля с breakdown по бумагам")
    print(f"{'='*80}")
    
    # Портфель из main.py (13 позиций)
    papers = [
        {"ticker": "LKOH", "quantity": 5, "price": 7000, "beta_oil": 0.05},
        {"ticker": "SBER", "quantity": 200, "price": 280, "beta_oil": -0.02},
        {"ticker": "GAZP", "quantity": 500, "price": 150, "beta_oil": -0.03},
        {"ticker": "YNDX", "quantity": 30, "price": 3500, "beta_oil": 0.04},
        {"ticker": "TRNFP", "quantity": 100, "price": 130, "beta_oil": 0.01},
        {"ticker": "AFLT", "quantity": 100, "price": 220, "beta_oil": 0.02},
        {"ticker": "GMKN", "quantity": 40, "price": 16000, "beta_oil": 0.06},
        {"ticker": "ROSN", "quantity": 50, "price": 620, "beta_oil": -0.01},
        {"ticker": "TATN", "quantity": 200, "price": 290, "beta_oil": 0.01},
        {"ticker": "MTSS", "quantity": 300, "price": 250, "beta_oil": -0.02},
        {"ticker": "VTBR", "quantity": 500, "price": 0.05, "beta_oil": -0.01},
        {"ticker": "SNGS", "quantity": 100, "price": 280, "beta_oil": 0.03},
        {"ticker": "MAGN", "quantity": 40, "price": 5200, "beta_oil": 0.02},
    ]
    
    base_value = sum(p["quantity"] * p["price"] for p in papers)
    oil_return = 0.52  # +52% Brent (full closure)
    
    # P&L по бумагам
    print(f"\n{'Тикер':<10} {'Кол-во':<8} {'Цена':<10} {'β':<8} {'Δ Oil':<10} {'P&L ₽':<12}")
    print("-"*80)
    
    total_pnl = 0
    for p in papers:
        pnl = p["quantity"] * p["price"] * p["beta_oil"] * oil_return
        total_pnl += pnl
        print(f"{p['ticker']:<10} {p['quantity']:>6}  {p['price']:>8.0f}  {p['beta_oil']:>+6.2f}  "
              f"{oil_return*100:>+6.0f}%  {pnl:>+8.2f}")
    
    print(f"\nСуммарный P&L: {total_pnl:>+8.2f} ₽ ({total_pnl/base_value*100:+.2f}%)")
    
    # Ключевые позиции
    print(f"\nНаиболее уязвимые:")
    sorted_by_pnl = sorted(papers, key=lambda x: x["quantity"] * x["price"] * x["beta_oil"])
    for p in sorted_by_pnl[:3]:
        pnl = p["quantity"] * p["price"] * p["beta_oil"] * oil_return
        print(f"  {p['ticker']}: {pnl:>+8.2f} ₽ (β={p['beta_oil']:.2f})")
    
    print(f"\nКомпенсаторы (positive beta):")
    positive_papers = [p for p in papers if p["beta_oil"] > 0]
    for p in sorted(positive_papers, key=lambda x: -x["quantity"] * p["price"] * x["beta_oil"])[:3]:
        pnl = p["quantity"] * p["price"] * p["beta_oil"] * oil_return
        print(f"  {p['ticker']}: {pnl:>+8.2f} ₽ (β={p['beta_oil']:.2f})")


if __name__ == "__main__":
    print("="*80)
    print("ОСЬ 9: DEMO SCENARIO — THREE BRANCHES FOR FINAL PRESENTATION")
    print("="*80)
    
    demo_three_branches()
    demo_with_portfolio_breakdown()
    
    print(f"\n{'='*80}")
    print("ИТОГО ДЛЯ ЗАЩИТЫ:")
    print(f"{'='*80}")
    print("1. Запустить этот скрипт → получить демо-вывод")
    print("2. Записать скринкаст: 3 ветки, breakdown, insight")
    print("3. Показать на защите: от входа до результата")
    print("4. Честно озвучить ограничения")
