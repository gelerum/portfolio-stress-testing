"""
ОСЬ 6: LLM-based Scenario Formalization.

Вдохновлено:
- Soleimani (arXiv:2512.07867): LLM → macro scenarios (GDP, inflation, rate)
- SimCorp AI-powered stress testing: natural language → suggested shocks

Ключевой вывод Soleimani:
"LLM scenario generators are best used for narrative and sector elicitation 
around a prescribed severity path, not as autonomous calibrators of stress magnitude."

Подход:
1. Пользователь описывает событие на естественном языке
2. LLM → structured JSON: event_type, affected_sectors, approximate magnitude
3. Rule-based calibrator → precise shocks
4. User approves → run simulation
"""

import json
from typing import Dict, List


def llm_scenario_prompt(user_input: str) -> str:
    """
    Prompt для LLM для генерации структурированного сценария.
    """
    return f"""Ты — финансовый аналитик, помогающий формализовать геополитический сценарий.

Пользователь описал событие: "{user_input}"

Верни JSON строго по этой схеме:
{{
  "event_type": "closure" | "sanctions" | "trade_war" | "cyber_attack" | "military_confrontation",
  "affected_commodities": ["oil", "gas", "wheat", "metals"],
  "affected_sectors": ["energy", "finance", "tech", "real_estate"],
  "supply_disruption_pct": 0.0,  # 0-1, доля перекрытия
  "demand_disruption_pct": 0.0,  # 0-1
  "oil_price_impact_pct": 0.0,  # +/-, ожидаемое изменение Brent
  "fx_impact_pct": 0.0,  # +/- USD/RUB
  "equity_impact_pct": 0.0,  # +/- MOEX Index
  "duration_days": 30,  # горизонт сценария
  "compensation_pct": 0.0,  # % компенсации (обходные маршруты)
  "narrative": "Одно-двухсловное описание сценария"
}}

Правила:
1. Supply disruption для Hormuz: 0.2 (20% global supply)
2. Oil price impact: рассчитай через эластичность 0.5
3. FX impact: RUB depreciation при росте geopolitical risk
4. Equity impact: зависит от секторов портфеля
5. Если не уверен — указывай range (min, max)
"""


def parse_llm_scenario(llm_output: str) -> Dict:
    """
    Парсинг и валидация output LLM.
    """
    try:
        scenario = json.loads(llm_output)
        
        # Валидация
        required_keys = [
            "event_type", "affected_commodities", "affected_sectors",
            "supply_disruption_pct", "oil_price_impact_pct",
            "fx_impact_pct", "duration_days"
        ]
        
        for key in required_keys:
            if key not in scenario:
                raise KeyError(f"Missing key: {key}")
        
        # Конвертация типов
        scenario["supply_disruption_pct"] = float(scenario["supply_disruption_pct"])
        scenario["demand_disruption_pct"] = float(scenario.get("demand_disruption_pct", 0))
        scenario["oil_price_impact_pct"] = float(scenario.get("oil_price_impact_pct", 0))
        scenario["fx_impact_pct"] = float(scenario.get("fx_impact_pct", 0))
        scenario["equity_impact_pct"] = float(scenario.get("equity_impact_pct", 0))
        scenario["duration_days"] = int(scenario.get("duration_days", 30))
        scenario["compensation_pct"] = float(scenario.get("compensation_pct", 0))
        
        return scenario
    
    except (json.JSONDecodeError, KeyError) as e:
        return {"error": str(e), "raw": llm_output}


def simulate_llm_scenario(scenario: Dict, base_portfolio_value: float = 14806.42) -> Dict:
    """
    Прогон симуляции на основе LLM-формализованного сценария.
    """
    
    if "error" in scenario:
        return scenario
    
    # Расчёт эффектов
    supply_ratio = 1 - scenario["supply_disruption_pct"] * 0.2  # Hormuz = 20% supply
    
    # Oil price (через эластичность)
    elasticity = 0.5
    base_brent = 80
    oil_price = base_brent * (supply_ratio ** (-1 / elasticity))
    oil_return = (oil_price / base_brent - 1)
    
    # FX impact
    fx_return = scenario["fx_impact_pct"] / 100
    
    # Equity impact (агрегированный)
    equity_return = scenario["equity_impact_pct"] / 100
    
    # P&L портфеля
    portfolio_pnl = base_portfolio_value * (oil_return * 0.03 + fx_return * 0.5 + equity_return)
    
    return {
        "scenario_name": scenario.get("narrative", "Custom Scenario"),
        "event_type": scenario["event_type"],
        "duration_days": scenario["duration_days"],
        "supply_ratio": supply_ratio,
        "oil_price_brent": oil_price,
        "oil_return_pct": oil_return * 100,
        "fx_return_pct": scenario["fx_impact_pct"],
        "equity_return_pct": scenario["equity_impact_pct"],
        "portfolio_pnl_rub": portfolio_pnl,
        "portfolio_pnl_pct": portfolio_pnl / base_portfolio_value * 100,
    }


def demo_llm_scenario_flow():
    """
    Демонстрация полного flow: natural language → simulation.
    """
    
    print(f"\n{'='*80}")
    print("LLM-SCENARIO: Полный flow (демо)")
    print(f"{'='*80}")
    
    # Сценарии для демо
    scenarios = [
        "Первое перекрытие Ормуза в марте 2022, без компенсации",
        "Частичное перекрытие — 50% потока, 2 недели на восстановление",
        "Санкции против нефтяного сектора РФ, но Ормуз открыт",
    ]
    
    for user_input in scenarios:
        print(f"\n{'─'*80}")
        print(f"ПОЛЬЗОВАТЕЛЬ: '{user_input}'")
        print(f"{'─'*80}")
        
        # Шаг 1: LLM generates JSON (для демо — hardcoded, потом можно заменить на real API)
        llm_output = generate_mock_llm_output(user_input)
        
        print(f"LLM output (JSON):")
        print(f"  {llm_output[:200]}...")
        
        # Шаг 2: Parse and validate
        scenario = parse_llm_scenario(llm_output)
        
        if "error" in scenario:
            print(f"  ❌ Error: {scenario['error']}")
            continue
        
        print(f"  ✅ Validated: {scenario['event_type']}, "
              f"supply disruption: {scenario['supply_disruption_pct']*100:.0f}%")
        
        # Шаг 3: Simulate
        result = simulate_llm_scenario(scenario)
        
        print(f"  📊 Результат:")
        print(f"     Сценарий: {result['scenario_name']}")
        print(f"     Brent: ${result['oil_price_brent']:.1f} ({result['oil_return_pct']:+.1f}%)")
        print(f"     FX USD/RUB: {result['fx_return_pct']:+.1f}%")
        print(f"     P&L портфеля: {result['portfolio_pnl_rub']:>+,.0f} ₽ "
              f"({result['portfolio_pnl_pct']:+.2f}%)")


def generate_mock_llm_output(user_input: str) -> str:
    """
    Mock LLM output (для демо, можно заменить на real API).
    """
    
    if "санкции" in user_input.lower():
        return json.dumps({
            "event_type": "sanctions",
            "affected_commodities": ["oil"],
            "affected_sectors": ["energy", "finance"],
            "supply_disruption_pct": 0.0,
            "demand_disruption_pct": 0.1,
            "oil_price_impact_pct": -15,
            "fx_impact_pct": 20,
            "equity_impact_pct": -10,
            "duration_days": 30,
            "compensation_pct": 0.0,
            "narrative": "Санкции против нефти",
        })
    
    elif "50%" in user_input or "частичн" in user_input.lower():
        return json.dumps({
            "event_type": "closure",
            "affected_commodities": ["oil"],
            "affected_sectors": ["energy"],
            "supply_disruption_pct": 0.1,  # 50% of Hormuz = 10% global supply
            "demand_disruption_pct": 0.05,
            "oil_price_impact_pct": 25,
            "fx_impact_pct": 8,
            "equity_impact_pct": -3,
            "duration_days": 14,
            "compensation_pct": 0.0,
            "narrative": "Частичное перекрытие",
        })
    
    else:  # default: full Hormuz closure
        return json.dumps({
            "event_type": "closure",
            "affected_commodities": ["oil"],
            "affected_sectors": ["energy", "finance", "tech"],
            "supply_disruption_pct": 0.2,
            "demand_disruption_pct": 0.05,
            "oil_price_impact_pct": 52,
            "fx_impact_pct": 15,
            "equity_impact_pct": -5,
            "duration_days": 10,
            "compensation_pct": 0.0,
            "narrative": "Полное перекрытие Ормуза",
        })


def demo_llm_integration_with_mvp():
    """
    Как LLM-сценарии интегрируются с текущим MVP.
    """
    
    print(f"\n{'='*80}")
    print("LLM-ИНТЕГРАЦИЯ: Архитектура")
    print(f"{'='*80}")
    
    print("""
┌─────────────────────────────────────────────────────────┐
│  ТЕКУЩИЙ MVP                                             │
│  main.py → simulation_request → simulate()               │
│  Вход: structured JSON (13 тикеров, даты, параметры)     │
└─────────────────────────────────────────────────────────┘
                            ↓
┌─────────────────────────────────────────────────────────┐
│  НОВЫЙ LLM-ОСЛОЙ                                         │
│  1. User: natural language                               │
│  2. LLM: structured JSON + narrative                     │
│  3. Rule-based calibrator: refine parameters             │
│  4. User review: approve / edit                          │
│  5. Pass to simulate()                                   │
└─────────────────────────────────────────────────────────┘
                            ↓
┌─────────────────────────────────────────────────────────┐
│  RESULT                                                  │
│  P&L + narrative: "Полное перекрытие Ормуза — портфель  │
│  потерял 12.6 ₽ (-0.08%). Ключевое допущение:           │
│  эластичность=0.5, compensation=0"                       │
└─────────────────────────────────────────────────────────┘

    """)
    
    print(f"{'='*80}")
    print("ИНТЕГРАЦИЯ С ТЕКУЩИМ КОДОМ:")
    print(f"{'='*80}")
    print("1. Добавить file: research/test_modules/llm_scenario.py")
    print("2. Вызывать из main.py ДО simulate()")
    print("3. Парсить output → populate simulation_request")
    print("4. Показывать пользователю: JSON + narrative + approve button")
    print("5. Если user edits — update JSON и re-validate")
    print("\n• ~100 строк кода")
    print("• Без ML: используем existing LLM API (GPT-4, Claude, YandexGPT)")
    print("• Для защиты: demo natural language → result flow")


if __name__ == "__main__":
    print("="*80)
    print("ОСЬ 6: LLM-BASED SCENARIO FORMALIZATION")
    print("="*80)
    
    demo_llm_scenario_flow()
    demo_llm_integration_with_mvp()
    
    print(f"\n{'='*80}")
    print("ЗАКЛЮЧЕНИЕ:")
    print(f"{'='*80}")
    print("• LLM — best for narrative + sector elicitation, not calibrator")
    print("• Rule-based calibrator refines LLM output")
    print("• User reviews и approve — human-in-the-loop")
    print("• Интеграция: 100 строк, 2-3 дня")
    print("• Для защиты: demo natural language → scenario → P&L")
