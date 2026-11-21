"""Calculate the Brent price that clears the normalized oil market."""


def equilibrium_price(base_price, supply_ratio, elasticity):
    if elasticity <= 0 or supply_ratio <= 0:
        raise ValueError("Эластичность и доля предложения должны быть положительными.")
    return base_price * supply_ratio ** (-1 / elasticity)
