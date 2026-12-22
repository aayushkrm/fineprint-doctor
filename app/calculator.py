"""Deterministic money math. No LLM arithmetic anywhere in this project."""
from decimal import Decimal, ROUND_HALF_UP

CENT = Decimal("0.01")


def _d(value):
    return Decimal(str(value))


def _q(value):
    return _d(value).quantize(CENT, rounding=ROUND_HALF_UP)


def emi(principal, annual_rate_percent, tenure_months):
    principal = _d(principal)
    months = int(tenure_months)
    if months <= 0:
        raise ValueError("tenure_months must be positive")
    if principal < 0:
        raise ValueError("principal must not be negative")
    r = _d(annual_rate_percent) / Decimal(1200)
    if r == 0:
        return _q(principal / months)
    f = (1 + r) ** months
    return _q(principal * r * f / (f - 1))


def total_interest(principal, annual_rate_percent, tenure_months):
    months = int(tenure_months)
    return _q(emi(principal, annual_rate_percent, months) * months - _d(principal))


def extra_cost_of_rate(principal, rate_a, rate_b, tenure_months):
    return _q(
        total_interest(principal, rate_b, tenure_months)
        - total_interest(principal, rate_a, tenure_months)
    )


def grown_amount(amount, annual_rate_percent, years):
    """amount grown by annual_rate_percent for fractional years (for rent escalation)."""
    base = Decimal(1) + _d(annual_rate_percent) / Decimal(100)
    try:
        factor = base ** _d(str(years))
    except Exception:
        factor = Decimal(str(float(base) ** float(years)))
    return _q(_d(amount) * factor)
