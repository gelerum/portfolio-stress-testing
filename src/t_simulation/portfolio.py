"""Value a fixed portfolio at a set of ruble prices."""


def value(positions, prices):
    return sum(position["quantity"] * prices[position["ticker"]] for position in positions)
