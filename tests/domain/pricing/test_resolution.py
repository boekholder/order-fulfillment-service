from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from order_fulfillment.domain.catalog import BundleComponent
from order_fulfillment.domain.common import Money
from order_fulfillment.domain.pricing import (
    ExchangeRate,
    ListPrice,
    MissingExchangeRateError,
    MissingPriceError,
    Period,
    PriceResolver,
    select_list_price,
)

NOW = datetime(2026, 3, 2, 9, 30, tzinfo=UTC)
ALWAYS = Period(datetime(2026, 1, 1, tzinfo=UTC))


def eur(cents: int) -> Money:
    return Money(cents, "EUR")


def usd(cents: int) -> Money:
    return Money(cents, "USD")


def listed(code: str, priority: int, unit_price: Money, period: Period = ALWAYS) -> ListPrice:
    return ListPrice(code, priority, period, unit_price)


class FakeSource:
    def __init__(
        self,
        prices: dict[str, list[ListPrice]],
        components: dict[str, list[BundleComponent]] | None = None,
        rates: Sequence[ExchangeRate] = (),
    ) -> None:
        self._prices = prices
        self._components = components or {}
        self._rates = {(rate.source, rate.target): rate for rate in rates}

    def list_prices(self, sku: str) -> Sequence[ListPrice]:
        return self._prices.get(sku, [])

    def components(self, sku: str) -> Sequence[BundleComponent] | None:
        return self._components.get(sku)

    def exchange_rate(self, source: str, target: str) -> ExchangeRate | None:
        return self._rates.get((source, target))


EUR_USD = ExchangeRate("EUR", "USD", Decimal("1.0835"))

CHAIRS = {
    "CHAIR-OAK-L": [listed("BASE", 5, eur(4990))],
    "CHAIR-ASH-M": [listed("BASE", 5, eur(3725))],
    "LAMP-BRASS": [listed("BASE", 5, eur(1290))],
}
BUNDLES = {
    "SET-PAIR": [BundleComponent("CHAIR-OAK-L", 2), BundleComponent("LAMP-BRASS", 1)],
    "SET-ROOM": [BundleComponent("SET-PAIR", 3), BundleComponent("CHAIR-ASH-M", 4)],
}


class TestSelectListPrice:
    def test_select_list_price_prefers_lower_priority_value(self) -> None:
        candidates = [listed("BASE", 5, eur(4990)), listed("SALE", 2, eur(4490)), listed("VIP", 3, eur(3990))]

        assert select_list_price(candidates, "EUR", NOW) == listed("SALE", 2, eur(4490))

    def test_select_list_price_prefers_lower_code_when_priorities_are_equal(self) -> None:
        candidates = [listed("WINTER", 2, eur(4490)), listed("SPRING", 2, eur(4690))]

        assert select_list_price(candidates, "EUR", NOW) == listed("SPRING", 2, eur(4690))

    def test_select_list_price_ignores_lists_in_other_currencies(self) -> None:
        candidates = [listed("US", 1, usd(5290)), listed("BASE", 5, eur(4990))]

        assert select_list_price(candidates, "EUR", NOW) == listed("BASE", 5, eur(4990))

    def test_select_list_price_ignores_lists_not_in_force_at_instant(self) -> None:
        ended = Period(NOW - timedelta(days=7), NOW)
        upcoming = Period(NOW + timedelta(microseconds=1))
        current = Period(NOW, NOW + timedelta(microseconds=1))
        candidates = [
            listed("ENDED", 1, eur(3990), ended),
            listed("UPCOMING", 1, eur(3890), upcoming),
            listed("CURRENT", 2, eur(4290), current),
        ]

        assert select_list_price(candidates, "EUR", NOW) == listed("CURRENT", 2, eur(4290), current)

    def test_select_list_price_returns_none_when_no_list_matches(self) -> None:
        assert select_list_price([listed("US", 1, usd(5290))], "EUR", NOW) is None
        assert select_list_price([], "EUR", NOW) is None


class TestPriceResolver:
    def test_unit_price_returns_list_price_in_requested_currency(self) -> None:
        resolver = PriceResolver(FakeSource(CHAIRS), "EUR")

        assert resolver.unit_price("CHAIR-OAK-L", "EUR", NOW) == eur(4990)

    def test_unit_price_converts_base_currency_price_when_no_list_in_requested_currency(self) -> None:
        resolver = PriceResolver(FakeSource(CHAIRS, rates=[EUR_USD]), "EUR")

        assert resolver.unit_price("CHAIR-OAK-L", "USD", NOW) == usd(5407)

    def test_unit_price_prefers_own_currency_list_over_converted_base_price(self) -> None:
        prices = {"CHAIR-OAK-L": [listed("BASE", 1, eur(4990)), listed("US", 9, usd(5590))]}
        resolver = PriceResolver(FakeSource(prices, rates=[EUR_USD]), "EUR")

        assert resolver.unit_price("CHAIR-OAK-L", "USD", NOW) == usd(5590)

    def test_unit_price_uses_base_price_in_force_at_instant_for_conversion(self) -> None:
        prices = {
            "CHAIR-OAK-L": [
                listed("SALE", 1, eur(3990), Period(NOW - timedelta(days=2), NOW)),
                listed("BASE", 5, eur(4990)),
            ]
        }
        resolver = PriceResolver(FakeSource(prices, rates=[EUR_USD]), "EUR")

        assert resolver.unit_price("CHAIR-OAK-L", "USD", NOW) == usd(5407)

    def test_unit_price_raises_missing_exchange_rate_when_base_price_cannot_be_converted(self) -> None:
        resolver = PriceResolver(FakeSource(CHAIRS, rates=[ExchangeRate("USD", "EUR", Decimal("0.92"))]), "EUR")

        with pytest.raises(MissingExchangeRateError) as raised:
            resolver.unit_price("CHAIR-OAK-L", "USD", NOW)

        assert (raised.value.source, raised.value.target) == ("EUR", "USD")

    def test_unit_price_raises_missing_price_when_variant_has_no_price_in_any_usable_list(self) -> None:
        prices = {"CHAIR-OAK-L": [listed("US", 1, usd(5590))]}
        resolver = PriceResolver(FakeSource(prices), "EUR")

        with pytest.raises(MissingPriceError) as raised:
            resolver.unit_price("CHAIR-OAK-L", "EUR", NOW)

        assert (raised.value.sku, raised.value.currency) == ("CHAIR-OAK-L", "EUR")

    def test_unit_price_does_not_convert_from_non_base_currency(self) -> None:
        prices = {"CHAIR-OAK-L": [listed("UK", 1, Money(4390, "GBP"))]}
        rates = [ExchangeRate("GBP", "USD", Decimal("1.27"))]
        resolver = PriceResolver(FakeSource(prices, rates=rates), "EUR")

        with pytest.raises(MissingPriceError):
            resolver.unit_price("CHAIR-OAK-L", "USD", NOW)

    def test_unit_price_sums_component_prices_times_quantities_through_nested_bundles(self) -> None:
        resolver = PriceResolver(FakeSource(CHAIRS, BUNDLES), "EUR")

        assert resolver.unit_price("SET-PAIR", "EUR", NOW) == eur(2 * 4990 + 1290)
        assert resolver.unit_price("SET-ROOM", "EUR", NOW) == eur(3 * 11270 + 4 * 3725)

    def test_unit_price_prefers_bundle_list_price_over_sum_of_components(self) -> None:
        prices = {**CHAIRS, "SET-PAIR": [listed("BASE", 5, eur(9900))]}
        resolver = PriceResolver(FakeSource(prices, BUNDLES), "EUR")

        assert resolver.unit_price("SET-PAIR", "EUR", NOW) == eur(9900)
        assert resolver.unit_price("SET-ROOM", "EUR", NOW) == eur(3 * 9900 + 4 * 3725)

    def test_unit_price_converts_each_component_before_summing_when_bundle_has_no_price(self) -> None:
        resolver = PriceResolver(FakeSource(CHAIRS, BUNDLES, [EUR_USD]), "EUR")

        assert resolver.unit_price("SET-PAIR", "USD", NOW) == usd(2 * 5407 + 1398)

    def test_unit_price_converts_bundle_base_price_before_falling_back_to_components(self) -> None:
        prices = {**CHAIRS, "SET-PAIR": [listed("BASE", 5, eur(9900))]}
        resolver = PriceResolver(FakeSource(prices, BUNDLES, [EUR_USD]), "EUR")

        assert resolver.unit_price("SET-PAIR", "USD", NOW) == usd(10727)

    def test_unit_price_raises_missing_price_naming_component_when_a_component_has_no_price(self) -> None:
        prices = {"CHAIR-OAK-L": CHAIRS["CHAIR-OAK-L"]}
        resolver = PriceResolver(FakeSource(prices, BUNDLES), "EUR")

        with pytest.raises(MissingPriceError) as raised:
            resolver.unit_price("SET-ROOM", "EUR", NOW)

        assert raised.value.sku == "LAMP-BRASS"
