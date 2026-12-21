from datetime import UTC, datetime, timedelta, timezone
from decimal import Decimal

import pytest
from hypothesis import given
from hypothesis import strategies as st

from order_fulfillment.domain.common import CurrencyMismatchError, Money
from order_fulfillment.domain.pricing import (
    ExchangeRate,
    InvalidExchangeRateError,
    InvalidPeriodError,
    InvalidPriceError,
    InvalidPriceListError,
    ListPrice,
    Period,
    PriceList,
    is_valid_code,
    is_valid_currency,
)

START = datetime(2026, 3, 1, 0, 0, tzinfo=UTC)
END = datetime(2026, 4, 1, 0, 0, tzinfo=UTC)
TICK = timedelta(microseconds=1)


def eur(cents: int) -> Money:
    return Money(cents, "EUR")


class TestCodes:
    @pytest.mark.parametrize("value", ["SPRING-26", "B2B", "9-LIVES"])
    def test_is_valid_code_accepts_uppercase_letters_digits_and_dashes(self, value: str) -> None:
        assert is_valid_code(value)

    @pytest.mark.parametrize("value", ["", "-SALE", "sale", "SALE 10", "SALE_10"])
    def test_is_valid_code_rejects_value_when_it_is_empty_lowercase_or_starts_with_dash(self, value: str) -> None:
        assert not is_valid_code(value)

    def test_is_valid_currency_accepts_three_uppercase_letters_only(self) -> None:
        assert is_valid_currency("CHF")
        assert not is_valid_currency("chf")
        assert not is_valid_currency("CH")
        assert not is_valid_currency("CHFX")


class TestPeriod:
    def test_contains_includes_start_and_excludes_end(self) -> None:
        period = Period(START, END)

        assert period.contains(START)
        assert not period.contains(START - TICK)
        assert period.contains(END - TICK)
        assert not period.contains(END)

    def test_contains_is_true_for_any_later_instant_when_period_is_open_ended(self) -> None:
        period = Period(START)

        assert period.contains(START + timedelta(days=3650))
        assert not period.contains(START - TICK)

    def test_contains_compares_instants_across_time_zones(self) -> None:
        berlin_winter = timezone(timedelta(hours=1))
        period = Period(START, END)

        assert not period.contains(datetime(2026, 3, 1, 0, 30, tzinfo=berlin_winter))
        assert period.contains(datetime(2026, 3, 1, 1, 0, tzinfo=berlin_winter))

    @pytest.mark.parametrize(
        ("valid_from", "valid_until"),
        [
            (datetime(2026, 3, 1), None),
            (START, datetime(2026, 4, 1)),
            (START, START),
            (START, START - TICK),
        ],
    )
    def test_period_raises_invalid_period_when_naive_or_not_ending_after_start(
        self, valid_from: datetime, valid_until: datetime | None
    ) -> None:
        with pytest.raises(InvalidPeriodError):
            Period(valid_from, valid_until)

    def test_period_accepts_end_one_microsecond_after_start(self) -> None:
        assert Period(START, START + TICK).contains(START)


class TestPriceList:
    def test_price_list_keeps_all_fields_when_valid(self) -> None:
        price_list = PriceList("SPRING", "Spring sale", "EUR", 3, Period(START, END))

        assert (price_list.code, price_list.name, price_list.currency, price_list.priority) == (
            "SPRING",
            "Spring sale",
            "EUR",
            3,
        )
        assert price_list.period == Period(START, END)

    @pytest.mark.parametrize(
        ("code", "name", "currency", "priority"),
        [
            ("spring", "Spring", "EUR", 1),
            ("SPRING", "  ", "EUR", 1),
            ("SPRING", "Spring", "eur", 1),
            ("SPRING", "Spring", "EURO", 1),
            ("SPRING", "Spring", "EUR", -1),
            ("SPRING", "Spring", "EUR", True),
        ],
    )
    def test_price_list_raises_invalid_price_list_when_a_field_is_invalid(
        self, code: str, name: str, currency: str, priority: int
    ) -> None:
        with pytest.raises(InvalidPriceListError):
            PriceList(code, name, currency, priority, Period(START))

    def test_price_list_accepts_priority_zero(self) -> None:
        assert PriceList("BASE", "Base", "EUR", 0, Period(START)).priority == 0

    def test_price_returns_list_price_carrying_code_priority_and_period_of_list(self) -> None:
        price_list = PriceList("SPRING", "Spring sale", "EUR", 3, Period(START, END))

        assert price_list.price(eur(4590)) == ListPrice("SPRING", 3, Period(START, END), eur(4590))

    def test_price_raises_currency_mismatch_when_amount_is_in_other_currency(self) -> None:
        price_list = PriceList("SPRING", "Spring sale", "EUR", 3, Period(START))

        with pytest.raises(CurrencyMismatchError):
            price_list.price(Money(4590, "USD"))


class TestListPrice:
    def test_list_price_accepts_zero_unit_price(self) -> None:
        assert ListPrice("BASE", 0, Period(START), eur(0)).unit_price == eur(0)

    def test_list_price_raises_invalid_price_when_unit_price_is_negative(self) -> None:
        with pytest.raises(InvalidPriceError):
            ListPrice("BASE", 0, Period(START), eur(-1))


class TestExchangeRate:
    @pytest.mark.parametrize(
        ("source", "target", "rate"),
        [
            ("EUR", "EUR", Decimal("1")),
            ("eur", "USD", Decimal("1.08")),
            ("EUR", "US", Decimal("1.08")),
            ("EUR", "USD", Decimal("0")),
            ("EUR", "USD", Decimal("-1.08")),
            ("EUR", "USD", Decimal("NaN")),
            ("EUR", "USD", Decimal("Infinity")),
            ("EUR", "USD", 1.08),
            ("EUR", "USD", 2),
        ],
    )
    def test_exchange_rate_raises_invalid_exchange_rate_when_currencies_or_rate_are_invalid(
        self, source: str, target: str, rate: Decimal
    ) -> None:
        with pytest.raises(InvalidExchangeRateError):
            ExchangeRate(source, target, rate)

    def test_convert_multiplies_by_rate_into_target_currency(self) -> None:
        rate = ExchangeRate("EUR", "USD", Decimal("1.0835"))

        assert rate.convert(eur(1999)) == Money(2166, "USD")

    @pytest.mark.parametrize(("cents", "expected"), [(50, 52), (250, 262), (450, 472)])
    def test_convert_rounds_half_down_to_even_cent_when_upper_neighbour_is_odd(self, cents: int, expected: int) -> None:
        rate = ExchangeRate("EUR", "CHF", Decimal("1.05"))

        assert rate.convert(eur(cents)) == Money(expected, "CHF")

    def test_convert_rounds_half_to_even_when_lower_neighbour_is_odd(self) -> None:
        rate = ExchangeRate("EUR", "CHF", Decimal("1.07"))

        assert rate.convert(eur(150)) == Money(160, "CHF")

    def test_convert_raises_currency_mismatch_when_amount_is_not_in_source_currency(self) -> None:
        rate = ExchangeRate("EUR", "USD", Decimal("1.0835"))

        with pytest.raises(CurrencyMismatchError):
            rate.convert(Money(1000, "GBP"))

    @given(cents=st.integers(0, 10**9), rate=st.decimals(min_value="0.0001", max_value="1000", places=4))
    def test_convert_is_within_half_a_cent_of_exact_value(self, cents: int, rate: Decimal) -> None:
        converted = ExchangeRate("EUR", "USD", rate).convert(eur(cents))

        assert abs(Decimal(converted.cents) - Decimal(cents) * rate) <= Decimal("0.5")
