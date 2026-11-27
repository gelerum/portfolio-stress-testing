"""
Макро-модуль: FX + Инфляция + Ставки.

После геополитического шока:
1. FX: USD/RUB движение (уже в test_fx_module.py)
2. Инфляция: рост цен на импорт → инфляция
3. Ставки: ЦБ повышает ставку для борьбы с инфляцией
4. Эти факторы влияют на equity returns

Модуль: macro_to_equity.py — передача макро-шоков на акции.
"""

from typing import Dict, List


def macro_to_equity_shocks(oil_shock_pct: float,
                           fx_shock_pct: float,
                           rates_change_bps: float,
                           inflation_change_pct: float) -> Dict:
    """
    Передача макро-шоков на equity returns.
    
    Механизмы:
    1. FX shock: RUB depreciation → import inflation → margin compression
    2. Rates change: higher rates → discount rate ↑ → equity ↓
    3. Inflation: higher costs → margin compression → equity ↓
    
    Returns: dict {ticker: macro_shock_pct}
    """
    
    # Базовая чувствительность к макро-факторам
    # Для каждой бумаги: how much does it react to FX, rates, inflation?
    factor_sensitivities = {
        # Ticker: {fx: rate_sensitivity, inflation_sensitivity}
        "LKOH": {"fx": -0.3, "rates": -0.2, "inflation": -0.1},  # exporter: FX up → revenue down
        "SBER": {"fx": 0.2, "rates": 0.3, "inflation": 0.1},      # bank: rates up → NII up
        "GAZP": {"fx": -0.4, "rates": -0.3, "inflation": -0.2},   # gas: sanctions risk, FX sensitive
        "YNDX": {"fx": -0.1, "rates": -0.1, "inflation": -0.2},   # tech: domestic, inflation sensitive
        "TRNFP": {"fx": -0.05, "rates": -0.1, "inflation": -0.3}, # logistics: inflation sensitive
        "AFLT": {"fx": -0.1, "rates": -0.2, "inflation": -0.1},   # real estate: rates sensitive
        "GMKN": {"fx": -0.2, "rates": -0.1, "inflation": -0.1},   # metals: FX sensitive
        "ROSN": {"fx": -0.3, "rates": -0.2, "inflation": -0.1},   # oil: exporter
        "TATN": {"fx": -0.1, "rates": -0.1, "inflation": -0.1},   # oil: internal
        "MTSS": {"fx": -0.15, "rates": -0.2, "inflation": -0.1},  # telecom: inflation sensitive
        "VTBR": {"fx": 0.15, "rates": 0.35, "inflation": 0.1},    # bank
        "SNGS": {"fx": -0.2, "rates": -0.2, "inflation": -0.2},   # steel: FX + inflation sensitive
        "MAGN": {"fx": -0.2, "rates": -0.1, "inflation": -0.1},   # nickel: FX sensitive
    }
    
    macro_shocks = {}
    for ticker, sens in factor_sensitivities.items():
        # FX effect
        fx_effect = sens["fx"] * fx_shock_pct
        
        # Rates effect (convert bps to pct)
        rates_effect = sens["rates"] * (rates_change_bps / 100)
        
        # Inflation effect
        inflation_effect = sens["inflation"] * inflation_change_pct
        
        # Total macro effect
        total = fx_effect + rates_effect + inflation_effect
        
        macro_shocks[ticker] = {
            "fx_effect": fx_effect,
            "rates_effect": rates_effect,
            "inflation_effect": inflation_effect,
            "total_macro": total,
        }
    
    return macro_shocks


def demo_macro_to_equity():
    """Демо передачи макро-шоков на equity."""
    
    print(f"\n{'='*80}")
    print("MACRO → EQUITY: передача шоков")
    print(f"{'='*80}")
    
    # Сценарий: +52% Brent, +15% USD/RUB, +300 bps rates, +2% inflation
    oil_shock = 52.0
    fx_shock = 15.0
    rates_change = 300.0  # 300 bps
    inflation_change = 2.0
    
    shocks = macro_to_equity_shocks(oil_shock, fx_shock, rates_change, inflation_change)
    
    print(f"\nМакро-входы: Brent +{oil_shock}%, FX +{fx_shock}%, Rates +{rates_change}bps, Inflation +{inflation_change}%")
    print(f"\n{'Тикер':<10} {'FX':<10} {'Rates':<10} {'Inflation':<10} {'Total':<10}")
    print("-"*60)
    
    total_effect = 0
    for ticker, s in shocks.items():
        print(f"{ticker:<10} {s['fx_effect']:>+7.2f}%  {s['rates_effect']:>+7.2f}%  "
              f"{s['inflation_effect']:>+7.2f}%  {s['total_macro']:>+7.2f}%")
        total_effect += s["total_macro"]
    
    avg_effect = total_effect / len(shocks)
    print(f"\nСредний макро-шок: {avg_effect:>+7.2f}%")
    
    print(f"\n• FX depreciation: negative для экспортеров, positive для банков")
    print("• Rates hike: negative для всех (discount rate ↑)")
    print("• Inflation: negative для всех (margin compression)")
    print("• Net effect: комбинация зависит от сектора")


def demo_macro_pipeline():
    """
    Полный pipeline: oil → fx → rates → inflation → equity.
    """
    
    print(f"\n{'='*80}")
    print("MACRO PIPELINE: полный расчёт")
    print(f"{'='*80}")
    
    print("""
┌─────────────────────────────────────────────────────────┐
│  MACRO PIPELINE                                          │
│                                                          │
│  1. Geopolitical shock                                   │
│     ↓                                                    │
│  2. Oil supply disruption → Brent ↑                      │
│     ↓                                                    │
│  3. FX: USD/RUB depreciation (VIX effect)                │
│     ↓                                                    │
│  4. Central Bank: rates +300 bps                         │
│     ↓                                                    │
│  5. Inflation: +2% (imported via FX)                     │
│     ↓                                                    │
│  6. Macro-to-equity: each ticker reacts to FX+rates+inf  │
│     ↓                                                    │
│  7. Total equity impact: oil β + macro shocks            │
│                                                          │
│  ИТОГО: P&L = f(oil β, FX, rates, inflation)             │
└─────────────────────────────────────────────────────────┘
    """)
    
    # Прогон демо
    oil_brent_pct = 52.0
    fx_pct = 15.0
    rates_bps = 300.0
    inflation_pct = 2.0
    
    macro = macro_to_equity_shocks(oil_brent_pct, fx_pct, rates_bps, inflation_pct)
    
    print(f"Пример для LKOH:")
    lkoh = macro["LKOH"]
    print(f"  FX effect:   {lkoh['fx_effect']:>+6.2f}%")
    print(f"  Rates effect:{lkoh['rates_effect']:>+6.2f}%")
    print(f"  Inflation:   {lkoh['inflation_effect']:>+6.2f}%")
    print(f"  Total macro: {lkoh['total_macro']:>+6.2f}%")
    print(f"  + oil β:     {0.05 * oil_brent_pct:>+6.2f}%")
    print(f"  ─────────────────────────────────")
    print(f"  Total:       {0.05 * oil_brent_pct + lkoh['total_macro']:>+6.2f}%")
    
    print(f"\n• Для защиты: показать полный pipeline — производим эффект")
    print(f"• Интеграция: добавить macro pipeline в simulation.py")
    print(f"• ~50 строк, 1 день реализации")


if __name__ == "__main__":
    print("="*80)
    print("ОСЬ 8: MACRO → EQUITY PIPELINE")
    print("="*80)
    
    demo_macro_to_equity()
    demo_macro_pipeline()
    
    print(f"\n{'='*80}")
    print("ЗАКЛЮЧЕНИЕ:")
    print(f"{'='*80}")
    print("• Macro pipeline связывает FX/rates/inflation с equity returns")
    print("• Каждая бумага имеет чувствительность к каждому макро-фактору")
    print("• Полная модель: oil β + macro shocks = total impact")
    print("• Реализация: ~100 строк, 1-2 дня")
