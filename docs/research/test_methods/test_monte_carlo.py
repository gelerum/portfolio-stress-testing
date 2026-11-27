"""
ОСЬ 2: Monte Carlo симуляция — главный конкурентный advantage после 3 декабря.
Вдохновлено Soleimani (arXiv:2512.07867) — 2420 accepted scenarios.

Текущий MVP: точечная траектория (100% скрыта неопределённость).
Monte Carlo: 1000 paths → доверительные интервалы → P&L distribution.
"""

import sys
import math
import random
from dataclasses import dataclass, field
from typing import List, Tuple, Dict

random.seed(42)


@dataclass
class MonteCarloConfig:
    n_paths: int = 1000
    horizon_days: int = 10  # 28 фев — 10 мар
    closure_fraction: float = 1.0  # полное перекрытие
    elasticity: float = 0.5
    base_supply: float = 100.0
    base_brent: float = 80.0
    base_brent_flow: float = 20.0
    
    # Неопределённость параметров (prior distributions)
    beta_uncertainty_std: float = 0.02  # σ для β каждой бумаги
    alpha_uncertainty_std: float = 0.001  # σ для α
    elasticity_uncertainty_std: float = 0.1
    shock_uncertainty_std: float = 0.05  # ±5% к closure_fraction
    
    # Корреляции между бумагами (упрощённо)
    correlation_factor: float = 0.3  # общий рыночный фактор


@dataclass
class PaperParams:
    ticker: str
    alpha: float = 0.0
    beta_oil: float = 0.0
    quantity: int = 1
    starting_price: float = 100.0


def compute_brent_with_noise(closure_fraction: float, elasticity: float,
                              noise_scale: float = 0.05) -> Tuple[float, float]:
    """Базовая формула Brent + шум от неопределённости параметров."""
    supply_ratio = 1.0 - closure_fraction * 0.2  # Hormuz = 20% supply
    
    if supply_ratio <= 0 or elasticity <= 0:
        return float('nan'), float('nan')
    
    base_price = 80.0
    price = base_price * (supply_ratio ** (-1.0 / elasticity))
    
    # Добавляем шум от неопределённости эластичности
    noisy_elasticity = max(0.1, elasticity + random.gauss(0, 0.05))
    price_noisy = base_price * (supply_ratio ** (-1.0 / noisy_elasticity))
    
    return price, price_noisy


def simulate_single_path(papers: List[PaperParams], config: MonteCarloConfig) -> Dict:
    """Один path Monte Carlo."""
    
    prices = {p.ticker: p.starting_price for p in papers}
    values = []
    
    # Прогон по дням
    for day in range(config.horizon_days):
        # Шок: постоянное снижение supply после перекрытия
        noisy_cf = max(0, min(1, config.closure_fraction + 
                              random.gauss(0, config.shock_uncertainty_std)))
        
        base_brent, noisy_brent = compute_brent_with_noise(
            noisy_cf, config.elasticity
        )
        
        if math.isnan(base_brent):
            break
        
        oil_return = (base_brent / config.base_brent - 1)
        
        # Обновляем цены бумаг
        for paper in papers:
            # Неопределённость β и α
            noisy_beta = max(-1, min(1, paper.beta_oil + 
                                     random.gauss(0, config.beta_uncertainty_std)))
            noisy_alpha = paper.alpha + random.gauss(0, config.alpha_uncertainty_std)
            
            # Коррелированный шок (общий рыночный фактор)
            market_shock = random.gauss(0, 0.01)  # 1% volatility
            correlated_return = config.correlation_factor * market_shock
            
            # Total return
            daily_return = noisy_alpha + noisy_beta * oil_return + correlated_return
            prices[paper.ticker] *= (1 + daily_return)
        
        # Portfolio value
        total_value = sum(p.starting_price for p in papers)  # starting price для простоты
        for paper in papers:
            total_value += paper.quantity * (prices[paper.ticker] - paper.starting_price)
        
        values.append(total_value)
    
    return {"values": values, "final_value": values[-1] if values else 0}


def run_monte_carlo(papers: List[PaperParams], config: MonteCarloConfig) -> Dict:
    """Полный Monte Carlo."""
    
    paths = []
    for _ in range(config.n_paths):
        path = simulate_single_path(papers, config)
        paths.append(path)
    
    # Агрегация
    final_values = [p["final_value"] for p in paths if p["values"]]
    
    if not final_values:
        return {"error": "No valid paths"}
    
    mean_final = sum(final_values) / len(final_values)
    std_final = (sum((v - mean_final)**2 for v in final_values) / len(final_values))**0.5
    
    # Percentiles
    sorted_values = sorted(final_values)
    p5 = sorted_values[int(len(sorted_values) * 0.05)]
    p25 = sorted_values[int(len(sorted_values) * 0.25)]
    p50 = sorted_values[int(len(sorted_values) * 0.5)]
    p75 = sorted_values[int(len(sorted_values) * 0.75)]
    p95 = sorted_values[int(len(sorted_values) * 0.95)]
    
    # P&L statistics
    starting_value = sum(p.starting_price * p.quantity for p in papers)
    pnl_mean = mean_final - starting_value
    pnl_std = std_final
    
    # Probability of loss
    n_loss = sum(1 for v in final_values if v < starting_value)
    prob_loss = n_loss / len(final_values)
    
    # VaR 95%
    var_95 = starting_value - p5
    
    # CVaR 95% (Expected Shortfall)
    tail_values = sorted_values[:int(len(sorted_values) * 0.05)]
    cvar_95 = starting_value - sum(tail_values) / len(tail_values) if tail_values else 0
    
    return {
        "n_paths": config.n_paths,
        "starting_value": starting_value,
        "mean_final": mean_final,
        "std_final": std_final,
        "p5": p5,
        "p25": p25,
        "p50": p50,  # median
        "p75": p75,
        "p95": p95,
        "pnl_mean": pnl_mean,
        "pnl_std": pnl_std,
        "prob_loss": prob_loss,
        "var_95": var_95,
        "cvar_95": cvar_95,
    }


def test_monte_carlo_demo():
    """Демо-пробег Monte Carlo на портфеле проекта."""
    
    # Портфель как в main.py (13 позиций, примерные значения)
    papers = [
        PaperParams("LKOH", alpha=0.0, beta_oil=0.05, quantity=5, starting_price=7000),
        PaperParams("SBER", alpha=0.0, beta_oil=-0.02, quantity=200, starting_price=280),
        PaperParams("GAZP", alpha=0.0, beta_oil=-0.03, quantity=500, starting_price=150),
        PaperParams("YNDX", alpha=0.0, beta_oil=0.04, quantity=30, starting_price=3500),
        PaperParams("TRNFP", alpha=0.0, beta_oil=0.01, quantity=100, starting_price=130),
        PaperParams("AFLT", alpha=0.0, beta_oil=0.02, quantity=100, starting_price=220),
        PaperParams("GMKN", alpha=0.0, beta_oil=0.06, quantity=40, starting_price=16000),
        PaperParams("ROSN", alpha=0.0, beta_oil=-0.01, quantity=50, starting_price=620),
        PaperParams("TATN", alpha=0.0, beta_oil=0.01, quantity=200, starting_price=290),
        PaperParams("MTSS", alpha=0.0, beta_oil=-0.02, quantity=300, starting_price=250),
        PaperParams("VTBR", alpha=0.0, beta_oil=-0.01, quantity=500, starting_price=0.05),
        PaperParams("SNGS", alpha=0.0, beta_oil=0.03, quantity=100, starting_price=280),
        PaperParams("MAGN", alpha=0.0, beta_oil=0.02, quantity=40, starting_price=5200),
    ]
    
    # Два сценария: мир и эскалация
    for cf, name in [(0.5, "Мир"), (1.0, "Эскалация")]:
        print(f"\n{'='*80}")
        print(f"Monte Carlo: {name} (closure_fraction={cf})")
        print(f"{'='*80}")
        
        config = MonteCarloConfig(
            n_paths=1000,
            horizon_days=10,
            closure_fraction=cf,
            elasticity=0.5,
        )
        
        results = run_monte_carlo(papers, config)
        
        if "error" in results:
            print(f"Ошибка: {results['error']}")
            continue
        
        # Вывод
        starting = results["starting_value"]
        print(f"Начальная стоимость портфеля: {starting:,.0f} ₽")
        print(f"\nРаспределение финальной стоимости:")
        print(f"  Mean:  {results['mean_final']:>12,.0f} ₽  (Δ {results['pnl_mean']:>+10,.0f} ₽)")
        print(f"  Std:   {results['std_final']:>12,.0f} ₽")
        print(f"\nPercentiles:")
        print(f"  P5:   {results['p5']:>12,.0f} ₽")
        print(f"  P25:  {results['p25']:>12,.0f} ₽")
        print(f"  P50:  {results['p50']:>12,.0f} ₽  (median)")
        print(f"  P75:  {results['p75']:>12,.0f} ₽")
        print(f"  P95:  {results['p95']:>12,.0f} ₽")
        print(f"\nRisk Metrics:")
        print(f"  Вероятность убытка: {results['prob_loss']*100:.1f}%")
        print(f"  VaR 95%:            {results['var_95']:>10,.0f} ₽ ({results['var_95']/starting*100:.2f}%)")
        print(f"  CVaR 95% (ES):      {results['cvar_95']:>10,.0f} ₽ ({results['cvar_95']/starting*100:.2f}%)")
    
    print(f"\n{'='*80}")
    print("ИНСАЙТЫ:")
    print(f"{'='*80}")
    print("• Monte Carlo даёт доверительные интервалы вместо точечной оценки")
    print("• P&L distribution → P(loss) = X% — понятнее для инвестора")
    print("• VaR 95% — стандартный risk metric, знаком институционалам")
    print("• CVaR 95% — ожидаемый убыток В ХУДШЕМ 5% случаев")
    print("• Для защиты: показать 1000 paths на графике + percentile bands")


def test_monte_carlo_sensitivity():
    """Чувствительность Monte Carlo к параметрам."""
    
    papers = [
        PaperParams("LKOH", beta_oil=0.05, quantity=5, starting_price=7000),
        PaperParams("GMKN", beta_oil=0.06, quantity=40, starting_price=16000),
        PaperParams("SBER", beta_oil=-0.02, quantity=200, starting_price=280),
    ]
    
    print(f"\n{'='*80}")
    print("ЧУВСТВИТЕЛЬНОСТЬ Monte Carlo к β-uncertainty и correlation")
    print(f"{'='*80}")
    
    configs = [
        (0.005, 0.0, "Низкая неопределённость"),
        (0.02, 0.0, "Базовая неопределённость"),
        (0.05, 0.0, "Высокая неопределённость"),
        (0.02, 0.3, "Базовая + correlation 0.3"),
        (0.02, 0.7, "Базовая + correlation 0.7"),
    ]
    
    for beta_std, corr, label in configs:
        config = MonteCarloConfig(
            n_paths=1000,
            horizon_days=10,
            closure_fraction=1.0,
            elasticity=0.5,
            beta_uncertainty_std=beta_std,
            correlation_factor=corr,
        )
        
        results = run_monte_carlo(papers, config)
        starting = results["starting_value"]
        
        print(f"{label:<35} | P(loss)={results['prob_loss']*100:5.1f}% | "
              f"VaR95%={results['var_95']/starting*100:5.2f}% | "
              f"Std={results['std_final']:>8,.0f}₽")
    
    print(f"\n• Больше β-uncertainty → больше хвосты распределения")
    print(f"• Больше correlation → более синхронные движения → выше риск")


if __name__ == "__main__":
    print("="*80)
    print("ОСЬ 2: MONTE CARLO — КОНКУРЕНТНЫЙ ADVANTAGE")
    print("="*80)
    
    test_monte_carlo_demo()
    test_monte_carlo_sensitivity()
    
    print(f"\n{'='*80}")
    print("ЗАКЛЮЧЕНИЕ:")
    print(f"{'='*80}")
    print("• Monte Carlo — ключевое отличие от точечной модели MVP")
    print("• Реализация: 150-200 строк Python, без ML")
    print("• Выход: 1000 paths + percentiles + VaR/CVaR")
    print("• Для защиты: показать distribution + P(loss) — производим эффект")
    print("• Сложность: ⭐⭐⭐ | Время: 1-2 недели (roadmap)")
