from collections.abc import Callable
from decimal import Decimal
from fractions import Fraction

import pytest
from hypothesis import given
from hypothesis import strategies as st

from order_fulfillment.domain.common import CurrencyMismatchError, Money, Rounding, sum_money


def eur(cents: int) -> Money:
    return Money(cents, "EUR")


def usd(cents: int) -> Money:
    return Money(cents, "USD")


cents = st.integers(min_value=-(10**12), max_value=10**12)


class TestConstruction:
    def test_money_keeps_cents_and_currency_when_created(self) -> None:
        amount = Money(1234, "EUR")

        assert amount.cents == 1234
        assert amount.currency == "EUR"

    @pytest.mark.parametrize("value", [12.5, Decimal("12"), True, "12"])
    def test_money_raises_type_error_when_cents_is_not_a_plain_int(self, value: object) -> None:
        with pytest.raises(TypeError):
            Money(value, "EUR")  # type: ignore[arg-type]

    @pytest.mark.parametrize("code", ["eur", "EU", "EURO", "", "E1R"])
    def test_money_raises_value_error_when_currency_is_not_three_uppercase_letters(self, code: str) -> None:
        with pytest.raises(ValueError, match="invalid currency code"):
            Money(100, code)

    def test_zero_returns_zero_cents_in_requested_currency(self) -> None:
        assert Money.zero("USD") == Money(0, "USD")

    def test_money_is_equal_only_when_cents_and_currency_match(self) -> None:
        assert eur(500) == eur(500)
        assert eur(500) != eur(501)
        assert eur(500) != usd(500)

    def test_is_zero_is_true_only_for_zero_cents(self) -> None:
        assert eur(0).is_zero()
        assert not eur(1).is_zero()
        assert not eur(-1).is_zero()

    def test_is_negative_is_true_only_below_zero(self) -> None:
        assert eur(-1).is_negative()
        assert not eur(0).is_negative()
        assert not eur(1).is_negative()


class TestArithmetic:
    def test_addition_returns_sum_of_cents_in_same_currency(self) -> None:
        assert eur(1250) + eur(399) == eur(1649)

    def test_subtraction_returns_difference_and_may_become_negative(self) -> None:
        assert eur(1250) - eur(399) == eur(851)
        assert eur(399) - eur(1250) == eur(-851)

    def test_negation_flips_sign_and_keeps_currency(self) -> None:
        assert -eur(735) == eur(-735)
        assert -eur(-735) == eur(735)

    @pytest.mark.parametrize(
        "operation",
        [
            lambda a, b: a + b,
            lambda a, b: a - b,
            lambda a, b: a < b,
            lambda a, b: a <= b,
            lambda a, b: a > b,
            lambda a, b: a >= b,
        ],
    )
    def test_binary_operation_raises_currency_mismatch_when_currencies_differ(
        self, operation: Callable[[Money, Money], object]
    ) -> None:
        with pytest.raises(CurrencyMismatchError) as error:
            operation(eur(100), usd(100))

        assert (error.value.left, error.value.right) == ("EUR", "USD")

    def test_comparisons_order_amounts_by_cents_including_equal_boundary(self) -> None:
        assert eur(99) < eur(100)
        assert not eur(100) < eur(100)
        assert eur(100) <= eur(100)
        assert not eur(101) <= eur(100)
        assert eur(101) > eur(100)
        assert not eur(100) > eur(100)
        assert eur(100) >= eur(100)
        assert not eur(99) >= eur(100)

    def test_times_multiplies_cents_exactly_by_quantity(self) -> None:
        assert eur(1999).times(3) == eur(5997)
        assert eur(1999).times(0) == eur(0)
        assert eur(1999).times(-2) == eur(-3998)

    @pytest.mark.parametrize("quantity", [1.5, Decimal(2), True])
    def test_times_raises_type_error_when_quantity_is_not_a_plain_int(self, quantity: object) -> None:
        with pytest.raises(TypeError):
            eur(100).times(quantity)  # type: ignore[arg-type]

    def test_sum_money_adds_all_amounts(self) -> None:
        assert sum_money([eur(150), eur(275), eur(-25)], "EUR") == eur(400)

    def test_sum_money_returns_zero_in_given_currency_when_sequence_is_empty(self) -> None:
        assert sum_money([], "CHF") == Money(0, "CHF")

    def test_sum_money_raises_currency_mismatch_when_an_amount_has_another_currency(self) -> None:
        with pytest.raises(CurrencyMismatchError):
            sum_money([eur(100), usd(100)], "EUR")


class TestMultiply:
    @pytest.mark.parametrize(
        ("amount", "factor", "half_up", "half_even"),
        [
            # 1050 * 0.19 = 199.5: a tie with an odd floor rounds up in both modes
            (1050, Decimal("0.19"), 200, 200),
            # 1150 * 0.19 = 218.5: a tie with an even floor separates both modes
            (1150, Decimal("0.19"), 219, 218),
            # just below and just above a tie round identically in both modes
            (1049, Decimal("0.19"), 199, 199),
            (1051, Decimal("0.19"), 200, 200),
            # negative ties: HALF_UP rounds away from zero
            (-1150, Decimal("0.19"), -219, -218),
            (-1050, Decimal("0.19"), -200, -200),
            # the smallest ties: half a cent either way
            (1, Decimal("0.5"), 1, 0),
            (-1, Decimal("0.5"), -1, 0),
            # exact results are not rounded at all
            (2000, Decimal("0.19"), 380, 380),
        ],
    )
    def test_multiply_rounds_fractional_cents_according_to_rounding_mode(
        self, amount: int, factor: Decimal, half_up: int, half_even: int
    ) -> None:
        assert eur(amount).multiply(factor, Rounding.HALF_UP) == eur(half_up)
        assert eur(amount).multiply(factor, Rounding.HALF_EVEN) == eur(half_even)

    def test_multiply_accepts_fraction_without_intermediate_precision_loss(self) -> None:
        # 1000 / 3 = 333.33...
        assert eur(1000).multiply(Fraction(1, 3), Rounding.HALF_UP) == eur(333)
        # 2000 / 3 = 666.66...
        assert eur(2000).multiply(Fraction(1, 3), Rounding.HALF_UP) == eur(667)

    def test_multiply_by_int_factor_scales_exactly(self) -> None:
        assert eur(333).multiply(4, Rounding.HALF_EVEN) == eur(1332)

    def test_multiply_keeps_currency(self) -> None:
        assert usd(1000).multiply(Decimal("1.5"), Rounding.HALF_UP).currency == "USD"

    def test_multiply_raises_type_error_when_factor_is_float(self) -> None:
        with pytest.raises(TypeError, match="factor must be"):
            eur(1000).multiply(0.19, Rounding.HALF_UP)  # type: ignore[arg-type]

    @given(amount=cents, numerator=st.integers(-1000, 1000), denominator=st.integers(1, 1000))
    def test_multiply_result_is_within_half_a_cent_of_exact_value(
        self, amount: int, numerator: int, denominator: int
    ) -> None:
        factor = Fraction(numerator, denominator)
        exact = amount * factor
        for rounding in Rounding:
            result = eur(amount).multiply(factor, rounding).cents
            assert abs(result - exact) <= Fraction(1, 2)

    @given(amount=cents, numerator=st.integers(-1000, 1000), denominator=st.integers(1, 1000))
    def test_multiply_modes_differ_by_at_most_one_cent_and_only_on_ties(
        self, amount: int, numerator: int, denominator: int
    ) -> None:
        factor = Fraction(numerator, denominator)
        half_up = eur(amount).multiply(factor, Rounding.HALF_UP).cents
        half_even = eur(amount).multiply(factor, Rounding.HALF_EVEN).cents
        is_tie = (amount * factor - Fraction(1, 2)).denominator == 1
        if is_tie:
            assert half_even % 2 == 0
            assert abs(half_up) >= abs(half_even)
        else:
            assert half_up == half_even


class TestAllocate:
    def test_allocate_splits_evenly_divisible_amount_exactly(self) -> None:
        assert eur(900).allocate([1, 1, 1]) == [eur(300), eur(300), eur(300)]

    def test_allocate_gives_leftover_cent_to_earliest_part_on_equal_remainders(self) -> None:
        assert eur(100).allocate([1, 1, 1]) == [eur(34), eur(33), eur(33)]
        assert eur(101).allocate([1, 1, 1]) == [eur(34), eur(34), eur(33)]

    def test_allocate_gives_leftover_cents_to_largest_remainders_not_to_first_parts(self) -> None:
        # exact shares: 1000 * 3/7 = 428.57, 1000 * 1/7 = 142.86, 1000 * 3/7 = 428.57
        assert eur(1000).allocate([3, 1, 3]) == [eur(429), eur(143), eur(428)]
        # exact shares: 10 * 1/6 = 1.67, 10 * 2/6 = 3.33, 10 * 3/6 = 5
        assert eur(10).allocate([1, 2, 3]) == [eur(2), eur(3), eur(5)]

    def test_allocate_respects_ratio_weights(self) -> None:
        assert eur(1000).allocate([70, 20, 10]) == [eur(700), eur(200), eur(100)]

    def test_allocate_gives_nothing_to_zero_ratio(self) -> None:
        assert eur(500).allocate([0, 1, 1]) == [eur(0), eur(250), eur(250)]

    def test_allocate_splits_negative_amount_like_its_absolute_value(self) -> None:
        assert eur(-100).allocate([1, 1, 1]) == [eur(-34), eur(-33), eur(-33)]

    def test_allocate_keeps_currency_on_every_part(self) -> None:
        assert {part.currency for part in usd(1001).allocate([1, 2, 3])} == {"USD"}

    @pytest.mark.parametrize(
        ("ratios", "message"),
        [
            ([], "must not be empty"),
            ([0, 0], "must not all be zero"),
            ([1, -1, 2], "non-negative integers"),
        ],
    )
    def test_allocate_raises_value_error_when_ratios_are_invalid(self, ratios: list[int], message: str) -> None:
        with pytest.raises(ValueError, match=message):
            eur(100).allocate(ratios)

    @given(amount=cents, ratios=st.lists(st.integers(0, 1000), min_size=1, max_size=12).filter(any))
    def test_allocate_parts_always_sum_to_original_amount(self, amount: int, ratios: list[int]) -> None:
        parts = eur(amount).allocate(ratios)

        assert len(parts) == len(ratios)
        assert sum(part.cents for part in parts) == amount

    @given(amount=cents, ratios=st.lists(st.integers(0, 1000), min_size=1, max_size=12).filter(any))
    def test_allocate_each_part_is_less_than_one_cent_away_from_exact_share(
        self, amount: int, ratios: list[int]
    ) -> None:
        total = sum(ratios)
        for part, ratio in zip(eur(amount).allocate(ratios), ratios, strict=True):
            assert abs(part.cents - Fraction(amount * ratio, total)) < 1
