from fractions import Fraction

import pytest
from hypothesis import given
from hypothesis import strategies as st

from order_fulfillment.domain.common import Money
from order_fulfillment.domain.pricing import (
    BASIS_POINTS,
    InvalidTaxRateError,
    MissingTaxRateError,
    TaxRate,
    tax_on,
    tax_rate_for,
)

PATH = ("HOME", "FURNITURE", "CHAIRS")


def eur(cents: int) -> Money:
    return Money(cents, "EUR")


class TestTaxRate:
    @pytest.mark.parametrize("rate_bp", [0, 700, BASIS_POINTS])
    def test_tax_rate_accepts_rates_from_zero_to_one_hundred_percent(self, rate_bp: int) -> None:
        assert TaxRate("FOOD", rate_bp).rate_bp == rate_bp

    @pytest.mark.parametrize(
        ("category_code", "rate_bp"),
        [("FOOD", -1), ("FOOD", BASIS_POINTS + 1), ("FOOD", True), ("food", 700), ("", 700)],
    )
    def test_tax_rate_raises_invalid_tax_rate_when_rate_or_category_is_invalid(
        self, category_code: str, rate_bp: int
    ) -> None:
        with pytest.raises(InvalidTaxRateError):
            TaxRate(category_code, rate_bp)


class TestTaxRateFor:
    def test_tax_rate_for_uses_rate_of_items_own_category(self) -> None:
        assert tax_rate_for(PATH, {"CHAIRS": 700, "HOME": 1900}) == 700

    def test_tax_rate_for_inherits_rate_of_nearest_ancestor_when_own_category_has_none(self) -> None:
        assert tax_rate_for(PATH, {"FURNITURE": 1000, "HOME": 1900}) == 1000

    def test_tax_rate_for_inherits_root_rate_when_only_root_has_one(self) -> None:
        assert tax_rate_for(PATH, {"HOME": 1900, "LIGHT": 700}) == 1900

    def test_tax_rate_for_uses_zero_rate_of_own_category_instead_of_parent_rate(self) -> None:
        assert tax_rate_for(PATH, {"CHAIRS": 0, "HOME": 1900}) == 0

    def test_tax_rate_for_raises_missing_tax_rate_naming_own_category_when_no_ancestor_has_rate(self) -> None:
        with pytest.raises(MissingTaxRateError) as raised:
            tax_rate_for(PATH, {"LIGHT": 700})

        assert raised.value.category_code == "CHAIRS"

    def test_tax_rate_for_raises_value_error_when_path_is_empty(self) -> None:
        with pytest.raises(ValueError, match="category_path"):
            tax_rate_for((), {"HOME": 1900})


class TestTaxOn:
    @pytest.mark.parametrize(("net", "expected"), [(1949, 370), (1950, 371), (1953, 371)])
    def test_tax_on_rounds_half_up_to_whole_cents(self, net: int, expected: int) -> None:
        assert tax_on(eur(net), 1900) == eur(expected)

    def test_tax_on_returns_zero_when_rate_is_zero(self) -> None:
        assert tax_on(eur(4990), 0) == eur(0)

    def test_tax_on_keeps_currency_of_net_amount(self) -> None:
        assert tax_on(Money(10000, "CHF"), 810) == Money(810, "CHF")

    @given(net=st.integers(0, 10**10), rate_bp=st.integers(0, BASIS_POINTS))
    def test_tax_on_is_exact_value_rounded_half_up(self, net: int, rate_bp: int) -> None:
        exact = Fraction(net * rate_bp, BASIS_POINTS)

        tax = tax_on(eur(net), rate_bp).cents

        assert exact - Fraction(1, 2) < tax <= exact + Fraction(1, 2)
