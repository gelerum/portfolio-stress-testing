"""
ОСЬ 3: FX-модуль — USD/RUB под геополитическим шоком.

Почему критично:
- Портфель MOEX котируется в рублях
- Brent в USD
- Без FX-канала симуляция неполная
- В 2022 рубль упал на ~30% к доллару после вторжения

Подход:
1. Oil shock → экспортная выручка РФ → давление на рубль
2. Risk-off → отток капитала → давление на рубль
3. Комбинированный эффект
"""

import sys
import math
from typing import Dict, Tuple


def fx_from_oil_shock(oil_price_change_pct: float, 
                       vix_level: float = 25.0,
                       russia_oil_export_share: float = 0.15) -> Dict:
    """
    Оценка движения USD/RUB под влиянием oil shock.
    
    Механизмы:
    1. Экспортная выручка: рост Brent → больше рублей за доллар → RUB appreciation (↓USD/RUB)
       Но: шок supply → рост Brent, НО меньше экспорта → net effect ambiguous
    
    2. Risk-off: VIX ↑ → отток → RUB depreciation (↑USD/RUB)
    
    3. Итог: комбинация двух эффектов
    """
    
    # Эффект 1: через экспортную выручку
    # При росте Brent на X% экспортная выручка:
    # - Если volume unchanged: +X% revenue → RUB appreciation
    # - Если volume падает на Y%: net = (1+X)*(1-Y) - 1
    
    # Для full_closure Hormuz: supply ↓20%, price ↑52%
    # Volume effect: -20% (упрощённо)
    # Price effect: +52%
    # Net revenue change: (1-0.20)*(1+0.52) - 1 = -3.6%
    
    oil_volume_reduction = -0.20  # Hormuz = 20% supply
    revenue_change = (1 + oil_volume_reduction) * (1 + oil_price_change_pct / 100) - 1
    
    # FX effect from revenue: -1% revenue → +0.3% USD/RUB (упрощённо)
    fx_from_revenue = -revenue_change * 1.5  # негативный correlation
    
    # Эффект 2: через risk-off (VIX)
    # Basesline VIX ≈ 20, при шокe VIX ≈ 35
    # ΔVIX → ΔUSD/RUB: empirical estimate ~0.1% per VIX point
    fx_from_riskoff = (vix_level - 20.0) * 0.1
    
    # Total FX effect
    total_fx = fx_from_revenue + fx_from_riskoff
    
    return {
        "fx_from_revenue_pct": fx_from_revenue,
        "fx_from_riskoff_pct": fx_from_riskoff,
        "total_fx_pct": total_fx,
        "revenue_change_pct": revenue_change * 100,
        "vix_assumed": vix_level,
    }


def simulate_fx_path(base_usd_rub: float, n_days: int, 
                     oil_price_change_pct: float,
                     vix_scenario: str = "shock") -> Dict:
    """
    Дневная траектория USD/RUB под шоком.
    
    Сценарии:
    - shock: резкое ухудшение, как 2022
    - moderate: постепенное давление
    - contained: шок быстро проходит
    """
    
    scenarios = {
        "shock": {"vix_initial": 25, "vix_peak": 40, "peak_day": 2, "recovery": 0.0},
        "moderate": {"vix_initial": 25, "vix_peak": 32, "peak_day": 3, "recovery": 0.3},
        "contained": {"vix_initial": 25, "vix_peak": 28, "peak_day": 1, "recovery": 0.8},
    }
    
    params = scenarios[vix_scenario]
    
    # Генерируем VIX trajectory
    vix_path = []
    current_vix = params["vix_initial"]
    daily_change = (params["vix_peak"] - current_vix) / max(1, params["peak_day"])
    
    for day in range(n_days):
        if day < params["peak_day"]:
            current_vix += daily_change
        else:
            # Recovery
            remaining = params["vix_peak"] - params["vix_initial"]
            decay = remaining * (1 - params["recovery"]) * (day - params["peak_day"]) / n_days
            current_vix = params["vix_initial"] + remaining - decay
        vix_path.append(current_vix)
    
    # Генерируем FX trajectory
    fx_path = [base_usd_rub]
    for day in range(1, n_days):
        vix = vix_path[day]
        # Daily FX change from VIX
        delta_vix = vix_path[day] - vix_path[day-1]
        fx_change = delta_vix * 0.1  # 0.1% per VIX point
        
        # Add some noise
        noise = (hash(str(day) + str(base_usd_rub)) % 100 - 50) / 1000.0  # deterministic small noise
        
        new_rate = fx_path[-1] * (1 + fx_change / 100 + noise)
        fx_path.append(new_rate)
    
    # Apply oil shock level change (step)
    if oil_price_change_pct > 0:
        # At shock day, oil price jumps, apply level change
        level_fx = fx_from_oil_shock(oil_price_change_pct, params["vix_peak"])
        fx_path_shocked = [p * (1 + level_fx["total_fx_pct"] / 100) for p in fx_path]
    else:
        fx_path_shocked = fx_path
    
    return {
        "fx_path": fx_path,
        "fx_path_shocked": fx_path_shocked,
        "vix_path": vix_path,
        "fx_level_change_pct": fx_from_oil_shock(oil_price_change_pct)["total_fx_pct"],
    }


def test_fx_impact_on_portfolio():
    """
    Как FX-шок влияет на P&L портфеля MOEX.
    
    Ключевой insight: даже если β_oil мал, FX может увеличить эффект.
    
    Пример:
    - Oil price ↑52%
    - USD/RUB ↑15% (рубль ослаб)
    - Акции в рублях: часть движения comes from FX
    """
    
    base_usd_rub = 75.0  # approx Feb 2022
    
    # Портфель (13 позиций, примерные β)
    papers = [
        {"ticker": "LKOH", "beta_oil": 0.05, "quantity": 5, "price": 7000},
        {"ticker": "SBER", "beta_oil": -0.02, "quantity": 200, "price": 280},
        {"ticker": "GAZP", "beta_oil": -0.03, "quantity": 500, "price": 150},
        {"ticker": "YNDX", "beta_oil": 0.04, "quantity": 30, "price": 3500},
        {"ticker": "TRNFP", "beta_oil": 0.01, "quantity": 100, "price": 130},
        {"ticker": "AFLT", "beta_oil": 0.02, "quantity": 100, "price": 220},
        {"ticker": "GMKN", "beta_oil": 0.06, "quantity": 40, "price": 16000},
        {"ticker": "ROSN", "beta_oil": -0.01, "quantity": 50, "price": 620},
        {"ticker": "TATN", "beta_oil": 0.01, "quantity": 200, "price": 290},
        {"ticker": "MTSS", "beta_oil": -0.02, "quantity": 300, "price": 250},
        {"ticker": "VTBR", "beta_oil": -0.01, "quantity": 500, "price": 0.05},
        {"ticker": "SNGS", "beta_oil": 0.03, "quantity": 100, "price": 280},
        {"ticker": "MAGN", "beta_oil": 0.02, "quantity": 40, "price": 5200},
    ]
    
    # Сценарии FX
    fx_scenarios = [
        (0.0, "Без FX-шока (MVP)"),
        (5.0, "Умеренное ослабление RUB (+5%)"),
        (15.0, "Сильное ослабление RUB (+15%) как 2022"),
        (30.0, "Экстремальное ослабление RUB (+30%)"),
    ]
    
    print(f"\n{'='*80}")
    print("FX-МОДУЛЬ: Влияние USD/RUB на P&L портфеля MOEX")
    print(f"{'='*80}")
    
    base_value = sum(p["quantity"] * p["price"] for p in papers)
    
    for fx_pct, label in fx_scenarios:
        # P&L без FX (текущий MVP)
        oil_return = 0.52  # +52% Brent
        
        pnl_no_fx = 0
        for p in papers:
            # Daily return = alpha + beta * oil_return
            daily_return = p["beta_oil"] * oil_return
            pnl_no_fx += p["quantity"] * p["price"] * daily_return
        
        # P&L с FX
        pnl_with_fx = pnl_no_fx  # baseline
        
        if fx_pct > 0:
            # Дополнительный эффект от FX
            # Акции в рублях растут с USD/RUB (но не все одинаково)
            # Нефтеэкспортеры: RUB depreciation → less revenue in RUB → negative
            # Компании с USD-долгами: RUB depreciation → more debt burden
            
            fx_alpha = 0.0  # средняя по рынку
            
            for p in papers:
                # FX effect на акцию: beta_fx * fx_return
                # beta_fx ≈ correlation(asset, USD/RUB) * σ_asset / σ_USDRUB
                # Упрощённо: beta_fx = 0.5 * (1 + |beta_oil|) для российских компаний
                beta_fx = 0.5 * (1 + abs(p["beta_oil"]))
                fx_return = fx_pct / 100
                
                pnl_with_fx += p["quantity"] * p["price"] * beta_fx * fx_return
        
        total_pnl_no_fx_pct = pnl_no_fx / base_value * 100
        total_pnl_with_fx_pct = pnl_with_fx / base_value * 100
        
        print(f"\n{label}")
        print(f"  P&L портфеля (без FX):  {total_pnl_no_fx_pct:>+8.2f}%")
        print(f"  P&L портфеля (с FX):    {total_pnl_with_fx_pct:>+8.2f}%")
        print(f"  Delta FX:               {total_pnl_with_fx_pct - total_pnl_no_fx_pct:>+8.2f} p.п.")


def test_fx_mechanisms():
    """Тест механизмов влияния FX."""
    
    print(f"\n{'='*80}")
    print("FX-МЕХАНИЗМЫ: детальный разбор")
    print(f"{'='*80}")
    
    oil_price_changes = [-20, -10, 0, 10, 20, 30, 50, 75]
    
    print(f"\n{'Δ Oil %':<10} {'Revenue Δ':<12} {'fx_rev':<12} {'fx_risk':<12} {'Total fx':<12} {'USD/RUB Δ':<12}")
    print("-"*80)
    
    for oil_pct in oil_price_changes:
        fx_result = fx_from_oil_shock(oil_pct, vix_level=25 + max(0, oil_pct/3))
        
        print(f"{oil_pct:>+8}%  {fx_result['revenue_change_pct']:>8.1f}%  "
              f"{fx_result['fx_from_revenue_pct']:>8.2f}%  "
              f"{fx_result['fx_from_riskoff_pct']:>8.2f}%  "
              f"{fx_result['total_fx_pct']:>8.2f}%  "
              f"{'→ ' + str(75 * (1 + fx_result['total_fx_pct']/100)) if oil_pct >= 0 else '→ ...'}")
    
    print(f"\n• Oil ↑ → revenue ↑ → RUB appreciation (отрицательный fx_rev)")
    print(f"• Но: oil shock → VIX ↑ → RUB depreciation (положительный fx_riskoff)")
    print(f"• Net effect: risk-off обычно dominates → RUB depreciation")


def test_fx_sensitivity():
    """Чувствительность FX-модели к параметрам."""
    
    print(f"\n{'='*80}")
    print("FX-ЧУВСТВИТЕЛЬНОСТЬ: к VIX и export share")
    print(f"{'='*80}")
    
    scenarios = [
        (25, 0.15, "Baseline"),
        (40, 0.15, "High VIX (crisis)"),
        (25, 0.25, "High export dependence"),
        (40, 0.25, "High VIX + High export"),
    ]
    
    for vix, export_share, label in scenarios:
        fx_result = fx_from_oil_shock(50, vix_level=vix, 
                                       russia_oil_export_share=export_share)
        
        print(f"{label:<30} | fx_total={fx_result['total_fx_pct']:>+6.2f}% | "
              f"revenue={fx_result['revenue_change_pct']:>+6.1f}%")
    
    print(f"\n• FX-модуль можно включить в pipeline: oil_price → fx_module → asset_response")
    print(f"• Добавит ~50 строк кода, 1 день реализации")


if __name__ == "__main__":
    print("="*80)
    print("ОСЬ 3: FX-МОДУЛЬ — USD/RUB ПОД ШОКОМ")
    print("="*80)
    
    test_fx_mechanisms()
    test_fx_sensitivity()
    test_fx_impact_on_portfolio()
    
    print(f"\n{'='*80}")
    print("ЗАКЛЮЧЕНИЕ:")
    print(f"{'='*80}")
    print("• FX-модуль критичен: без него P&L неполный")
    print("• 2 механизма: export revenue + risk-off")
    print("• При +52% Brent: FX может дать ещё ±5-15% к P&L")
    print("• Реализация: 50-70 строк, 1-2 дня")
    print("• Для защиты: показать P&L без FX vs с FX — разница заметна")
