"""Constant-elasticity demand normalized to baseline consumption."""


def quantity(base_consumption, price_ratio, elasticity):
    return base_consumption * price_ratio ** (-elasticity)
