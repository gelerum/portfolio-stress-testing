"""
ОСЬ 1: Прототип трёх веток сценариев (мир / эскалация / сотрудничество)
Демонстрация для защиты — показывает пользователю три исхода на одном портфеле.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "legacy/research_v2/mvp_compat"))

from t_simulation import oil_supply, oil_price, oil_demand


def run_full_pipeline(closure_fraction: float, elasticity: float = 0.5) -> dict:
    """
    Полный pipeline для одной ветки:
    oil_supply -> oil_price -> oil_demand
    
    Args:
        closure_fraction: 0-1 (0 = нет перекрытия, 1 = полное)
        elasticity: эластичность спроса
    """
    
    base_supply = 100.0
    base_demand = 90.0
    base_brent = 80.0
    
    # Шаг 1: Геополитический шок
    closure_active = closure_fraction >= 1.0
    result_supply = oil_supply.evaluate(
        world_supply=base_supply,
        hormuz_flow=20.0,
        closure_active=closure_active,
    )
    
    # Для partial closure корректируем supply_ratio
    if 0 < closure_fraction < 1.0:
        adjusted_loss = closure_fraction * 20.0
        adjusted_supply = base_supply - adjusted_loss
        supply_ratio = adjusted_supply / base_supply
        available_supply = adjusted_supply
    else:
        supply_ratio = result_supply["supply_ratio"]
        available_supply = result_supply["available_oil_supply"]
    
    # Шаг 2: Цена равновесия
    result_price = oil_price._compute({
        "base_brent_usd": base_brent,
        "supply_ratio": supply_ratio,
        "oil_demand_elasticity": elasticity,
        "previous_brent_usd": base_brent,
    })
    
    # Шаг 3: Спрос
    result_demand = oil_demand._compute({
        "world_baseline_consumption": base_demand,
        "brent_usd": result_price["brent_usd"],
        "base_brent_usd": base_brent,
        "oil_demand_elasticity": elasticity,
    })
    
    return {
        "closure_fraction": closure_fraction,
        "available_supply": available_supply,
        "supply_ratio": supply_ratio,
        "brent_usd": result_price["brent_usd"],
        "modeled_oil_demand": result_demand["modeled_oil_demand"],
    }


def test_three_scenarios():
    """
    Прототип трёх веток:
    - Мир: 50% перекрытия (closure_fraction=0.5)
    - Эскалация: полное перекрытие (closure_fraction=1.0) — текущий MVP
    - Сотрудничество: +10% обходных поставок (closure_fraction=-0.1)
    """
    
    scenarios = {
        "Мир": {"closure_fraction": 0.5, "description": "Полу-перекрытие Ормуза"},
        "Эскалация": {"closure_fraction": 1.0, "description": "Полное перекрытие"},
        "Сотрудничество": {"closure_fraction": -0.1, "description": "Обходные маршруты"},
    }
    
    results = []
    
    for name, params in scenarios.items():
        closure = params["closure_fraction"]
        
        result = run_full_pipeline(closure)
        brent = result["brent_usd"]
        price_change_pct = (brent / 80 - 1) * 100
        
        results.append({
            "scenario": name,
            "closure_fraction": closure,
            "available_supply": result["available_supply"],
            "supply_ratio": result["supply_ratio"],
            "brent_usd": brent,
            "price_change_pct": price_change_pct,
            "modeled_oil_demand": result["modeled_oil_demand"],
            "demand_ratio": result["modeled_oil_demand"] / 90,
        })
        
        print(f"\n{'='*60}")
        print(f"СЦЕНАРИЙ: {name} — {params['description']}")
        print(f"{'='*60}")
        print(f"  Закрыто Ормуза:    {closure*100:+.0f}%")
        print(f"  Доступное предложение: {result['available_supply']:.2f} млн/сут")
        print(f"  supply_ratio:        {result['supply_ratio']:.4f}")
        print(f"  Brent:               ${brent:.2f} ({price_change_pct:+.1f}%)")
        print(f"  Спрос:               {result['modeled_oil_demand']:.2f} млн/сут "
              f"({(result['modeled_oil_demand']/90-1)*100:+.1f}%)")
    
    # Сводная таблица
    print(f"\n{'='*80}")
    print("СВОДКА: Три ветки исхода")
    print(f"{'='*80}")
    header = f"{'Сценарий':<12} {'Закрытие %':<12} {'Brent $':<10} {'Δ Brent':<12} {'Доступно':<10}"
    print(header)
    print("-"*80)
    for r in results:
        cf = r['closure_fraction'] * 100
        brent = r['brent_usd']
        pct = r['price_change_pct']
        avail = r['available_supply']
        row = f"{r['scenario']:<12} {cf:>+10.0f}%  ${brent:>7.2f}  {pct:>+9.1f}%  {avail:>7.2f}"
        print(row)
    
    # Инсайты
    print(f"\n{'='*80}")
    print("ИНСАЙТЫ:")
    print(f"{'='*80}")
    
    escalation_brent = [r for r in results if r['scenario'] == 'Эскалация'][0]['brent_usd']
    peace_brent = [r for r in results if r['scenario'] == 'Мир'][0]['brent_usd']
    coop_brent = [r for r in results if r['scenario'] == 'Сотрудничество'][0]['brent_usd']
    
    print(f"• Разница Brent между 'Мир' и 'Эскалация': ${peace_brent - escalation_brent:.2f} "
          f"({(peace_brent/escalation_brent-1)*100:.1f}%)")
    print(f"• При 'Сотрудничестве' Brent ниже на ${escalation_brent - coop_brent:.2f} от полного перекрытия")
    print(f"• Нелинейность: ΔBrent не пропорционален Δclosure")
    
    return results


def test_scenario_sensitivity():
    """
    Чувствительность результата к эластичности и closure_fraction.
    """
    
    base_supply = 100.0
    base_brent = 80.0
    closure_fractions = [0.0, 0.25, 0.5, 0.75, 1.0]
    elasticities = [0.25, 0.5, 1.0]
    
    print(f"\n{'='*80}")
    print("ЧУВСТВИТЕЛЬНОСТЬ: Brent при разных эластичностях и closure_fraction")
    print(f"{'='*80}")
    
    for elast in elasticities:
        for cf in closure_fractions:
            # Adjust supply for partial closure
            if cf >= 1.0:
                loss = 20.0
            else:
                loss = cf * 20.0
            supply_ratio = (base_supply - loss) / base_supply
            
            result_price = oil_price._compute({
                "base_brent_usd": base_brent,
                "supply_ratio": supply_ratio,
                "oil_demand_elasticity": elast,
                "previous_brent_usd": base_brent,
            })
            brent = result_price["brent_usd"]
            pct = (brent / base_brent - 1) * 100
            
            if elast == 0.5 and cf == 1.0:
                marker = " <- MVP"
            else:
                marker = ""
            
            pct_str = f"{pct:>+6.1f}%"
            print(f"  closure={cf*100:4.0f}% | epsilon={elast:.2f} | Brent=${brent:>7.2f} ({pct_str}){marker}")
    
    print(f"\n• При epsilon=0.25: Brent скачет сильнее (более эластичный спрос)")
    print(f"• При epsilon=1.0: Brent растёт слабее (спрос быстро падает)")
    print(f"• При epsilon=0.5 (MVP): промежуточное поведение")


if __name__ == "__main__":
    print("="*80)
    print("ОСЬ 1: ТРИ ВЕТКИ СЦЕНАРИЕВ ДЛЯ ДЕМОНСТРАЦИИ")
    print("="*80)
    
    results = test_three_scenarios()
    test_scenario_sensitivity()
    
    print(f"\n{'='*80}")
    print("ЗАКЛЮЧЕНИЕ:")
    print(f"{'='*80}")
    print("• 3 ветки добавляются в 3-5 строк кода (closure_fraction)")
    print("• Показывать на одном графике: три траектории портфеля")
    esc_idx = [i for i, r in enumerate(results) if r['scenario'] == 'Эскалация'][0]
    print(f"• Самый впечатляющий сценарий: 'Эскалация' (Brent -> ${results[esc_idx]['brent_usd']:.1f})")
    print(f"• 'Мир' показывает: частичный шок -> умеренный рост Brent")
    print(f"• 'Сотрудничество': +обходные маршруты -> Brent даже ниже базы")
    print(f"\n• ДЛЯ ДЕМОНСТРАЦИИ: показать все 3 сценария последовательно")
    print(f"  или на одном графике -> это произведет эффект на жюри")
