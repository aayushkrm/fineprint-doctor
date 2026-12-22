from decimal import Decimal

from app.calculator import emi, extra_cost_of_rate, total_interest


def test_emi_hand_computed_fixtures():
    # Expected values computed independently from the standard EMI formula.
    assert emi(500000, "11.5", 60) == Decimal("10996.30")
    assert emi(500000, "14", 60) == Decimal("11634.13")
    assert emi(550000, "11.5", 60) == Decimal("12095.93")
    assert emi(500000, "11.5", 72) == Decimal("9645.58")


def test_total_interest_and_extra_cost():
    assert total_interest(500000, "11.5", 60) == Decimal("159778.00")
    assert total_interest(500000, "14", 60) == Decimal("198047.80")
    assert extra_cost_of_rate(500000, "11.5", "14", 60) == Decimal("38269.80")


def test_zero_interest_rate():
    assert emi(120000, 0, 12) == Decimal("10000.00")
    assert total_interest(120000, 0, 12) == Decimal("0.00")
