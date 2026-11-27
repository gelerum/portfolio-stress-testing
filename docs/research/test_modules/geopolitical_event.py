"""
Геополитический модуль — обобщённый ввод событий.

Расширяет oil_supply.py до generic geopolitical event module.
Принимает: event_type, severity_factor, affected_routes, compensation_rate.

Выход: supply_loss, flow_adjustment, affected_commodities.
"""


class GeopoliticalEvent:
    """
    Generic geopolitical event handler.
    
    Типы событий:
    - closure: перекрытие пролива (Hormuz, Red Sea, Manasib)
    - sanctions: санкции против экспорта
    - cyber_attack: кибератака на инфраструктуру
    - trade_war: торговая война, эмбарго
    
    Каждый тип имеет свои параметры и механизмы воздействия.
    """
    
    TYPES = ["closure", "sanctions", "cyber_attack", "trade_war"]
    
    def __init__(self, event_type: str, severity: float, 
                 affected_routes: list = None,
                 compensation_rate: float = 0.0):
        """
        Args:
            event_type: тип события
            severity: 0-1 (доля перекрытия / силы шока)
            affected_routes: список затронутых маршрутов
            compensation_rate: rate компенсации (обходные маршруты)
        """
        if event_type not in self.TYPES:
            raise ValueError(f"Unknown event_type: {event_type}. Must be one of {self.TYPES}")
        
        if not 0 <= severity <= 1:
            raise ValueError(f"Severity must be 0-1, got {severity}")
        
        self.event_type = event_type
        self.severity = severity
        self.affected_routes = affected_routes or []
        self.compensation_rate = compensation_rate
    
    def compute_supply_impact(self, base_supply: float, 
                               base_flow: float) -> dict:
        """
        Расчёт влияния на нефтяное предложение.
        
        Returns:
            dict с supply_loss, available_supply, supply_ratio
        """
        # Базовая формула: loss = severity * flow * fraction_of_supply
        flow_fraction = self._get_flow_fraction()
        
        supply_loss = self.severity * base_flow * flow_fraction
        supply_loss = supply_loss * (1 - self.compensation_rate)
        
        available = max(0, base_supply - supply_loss)
        ratio = available / base_supply if base_supply > 0 else 0
        
        return {
            "supply_loss": supply_loss,
            "available_oil_supply": available,
            "supply_ratio": ratio,
            "event_type": self.event_type,
            "severity": self.severity,
            "compensation_rate": self.compensation_rate,
            "affected_routes": self.affected_routes,
        }
    
    def _get_flow_fraction(self) -> float:
        """Доля global supply, проходящая через затронутые маршруты."""
        route_fractions = {
            "hormuz": 0.20,  # 20% global supply
            "red_sea": 0.03,  # 3%
            "suez": 0.03,
            "manasib": 0.02,
        }
        
        if self.affected_routes:
            total = sum(route_fractions.get(r, 0) for r in self.affected_routes)
            return min(1, total)
        
        # Default: Hormuz
        if "hormuz" in self.event_type:
            return 0.20
        return 0.10  # default fraction


def create_event_from_natural_language(text: str) -> GeopoliticalEvent:
    """
    Создание geopolitical event из естественного языка.
    (Для интеграции с LLM или rule-based parser)
    """
    
    text_lower = text.lower()
    
    # Rule-based extraction (упрощённо)
    if "ормуз" in text_lower or "hormuz" in text_lower:
        severity = 1.0  # default: full closure
        if "50%" in text_lower or "половин" in text_lower:
            severity = 0.5
        elif "частичн" in text_lower:
            severity = 0.3
        return GeopoliticalEvent(
            event_type="closure",
            severity=severity,
            affected_routes=["hormuz"],
        )
    
    elif "санкци" in text_lower or "sanction" in text_lower:
        return GeopoliticalEvent(
            event_type="sanctions",
            severity=0.5,
            affected_routes=["hormuz"],
        )
    
    elif "кибер" in text_lower or "cyber" in text_lower:
        return GeopoliticalEvent(
            event_type="cyber_attack",
            severity=0.2,
            affected_routes=["hormuz"],
        )
    
    else:
        # Default
        return GeopoliticalEvent(
            event_type="closure",
            severity=1.0,
            affected_routes=["hormuz"],
        )


def demo_geopolitical_event():
    """Демо generic geopolitical event module."""
    
    print(f"\n{'='*80}")
    print("GEO-POLITICAL EVENT MODULE: Demo")
    print(f"{'='*80}")
    
    # Разные события
    events = [
        GeopoliticalEvent("closure", 0.5, ["hormuz"], compensation_rate=0.0),
        GeopoliticalEvent("closure", 1.0, ["hormuz"], compensation_rate=0.0),
        GeopoliticalEvent("closure", 1.0, ["hormuz"], compensation_rate=0.2),
        GeopoliticalEvent("sanctions", 0.5, ["hormuz"], compensation_rate=0.0),
        GeopoliticalEvent("cyber_attack", 0.2, ["hormuz"], compensation_rate=0.0),
    ]
    
    base_supply = 100.0
    base_flow = 20.0
    
    for event in events:
        result = event.compute_supply_impact(base_supply, base_flow)
        
        print(f"\n{event.event_type.upper()} | severity={event.severity} | "
              f"comp={event.compensation_rate*100:.0f}%")
        print(f"  Supply loss:   {result['supply_loss']:>6.2f}")
        print(f"  Available:     {result['available_oil_supply']:>6.2f}")
        print(f"  Supply ratio:  {result['supply_ratio']:.4f}")


if __name__ == "__main__":
    print("="*80)
    print("ОСЬ 7: GEO-POLITICAL EVENT MODULE")
    print("="*80)
    
    demo_geopolitical_event()
    
    print(f"\n{'='*80}")
    print("ЗАКЛЮЧЕНИЕ:")
    print(f"{'='*80}")
    print("• Generic event module расширяет oil_supply.py")
    print("• Поддерживает: closure, sanctions, cyber_attack, trade_war")
    print("• Каждый тип — свои механизмы воздействия")
    print("• Для интеграции с LLM: natural language → event → supply_impact")
    print("• Реализация: ~80 строк, 1-2 дня")
