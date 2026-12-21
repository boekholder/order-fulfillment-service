import sqlite3
from datetime import timedelta
from decimal import Decimal

import pytest

from order_fulfillment.domain.catalog import UnknownCategoryError, UnknownItemError
from order_fulfillment.domain.common import CurrencyMismatchError, FixedClock, Money
from order_fulfillment.domain.pricing import (
    DiscountScope,
    DuplicateCouponError,
    DuplicateDiscountError,
    DuplicatePriceListError,
    ExchangeRate,
    InvalidExchangeRateError,
    InvalidPeriodError,
    InvalidPriceError,
    InvalidPriceListError,
    InvalidQuoteRequestError,
    InvalidTaxRateError,
    ListPrice,
    MissingExchangeRateError,
    MissingPriceError,
    MissingTaxRateError,
    Period,
    PriceList,
    TaxRate,
    UnknownDiscountError,
    UnknownPriceListError,
)
from order_fulfillment.services.pricing import PricingService
from tests.conftest import START
from tests.services.catalog_support import BOX, catalog_service
from tests.services.inventory_support import outbox_events, outbox_types
from tests.services.pricing_support import LONG_AGO, discount, eur, priced_shop, usd


class TestSetup:
    def test_service_uses_euro_as_base_currency_by_default(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        service = PricingService(connection, clock, catalog_service(connection, clock))

        assert service.base_currency == "EUR"

    def test_service_raises_value_error_when_base_currency_is_invalid(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        with pytest.raises(ValueError, match="base currency"):
            PricingService(connection, clock, catalog_service(connection, clock), base_currency="euro")


class TestPriceLists:
    def test_create_price_list_persists_list_and_lists_it(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        pricing = priced_shop(connection, clock).pricing
        end = START + timedelta(days=14)

        created = pricing.create_price_list("SPRING", "Spring sale", "EUR", 2, START, end)

        assert created == PriceList("SPRING", "Spring sale", "EUR", 2, Period(START, end))
        assert pricing.list_price_lists() == [created, PriceList("BASE", "Standard", "EUR", 5, Period(LONG_AGO))]

    def test_create_price_list_raises_duplicate_and_keeps_original_when_code_exists(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        pricing = priced_shop(connection, clock).pricing

        with pytest.raises(DuplicatePriceListError):
            pricing.create_price_list("BASE", "Other", "USD", 1, START)

        assert pricing.list_price_lists() == [PriceList("BASE", "Standard", "EUR", 5, Period(LONG_AGO))]

    @pytest.mark.parametrize(
        ("currency", "valid_until", "error"),
        [("eur", None, InvalidPriceListError), ("EUR", START, InvalidPeriodError)],
    )
    def test_create_price_list_raises_and_persists_nothing_when_input_is_invalid(
        self,
        connection: sqlite3.Connection,
        clock: FixedClock,
        currency: str,
        valid_until: object,
        error: type[Exception],
    ) -> None:
        pricing = priced_shop(connection, clock).pricing

        with pytest.raises(error):
            pricing.create_price_list("SPRING", "Spring", currency, 2, START, valid_until)  # type: ignore[arg-type]

        assert [price_list.code for price_list in pricing.list_price_lists()] == ["BASE"]


class TestSetPrice:
    def test_set_price_returns_list_price_and_writes_event_without_previous_price(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        pricing = priced_shop(connection, clock).pricing
        pricing.create_price_list("SPRING", "Spring sale", "EUR", 2, LONG_AGO)

        listed = pricing.set_price("SPRING", "CHAIR-ASH-M", eur(3290))

        assert listed == ListPrice("SPRING", 2, Period(LONG_AGO), eur(3290))
        event = outbox_events(connection)[-1]
        assert event.event_type == "pricing.price_changed"
        assert event.aggregate_id == "SPRING/CHAIR-ASH-M"
        assert event.occurred_at == START
        assert event.payload["unit_price_cents"] == 3290
        assert event.payload["previous_unit_price_cents"] is None

    def test_set_price_replaces_price_and_reports_previous_price_in_event(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        pricing = priced_shop(connection, clock).pricing

        pricing.set_price("BASE", "CHAIR-OAK-L", eur(5190))

        assert pricing.price_of("CHAIR-OAK-L", "EUR") == eur(5190)
        payload = outbox_events(connection)[-1].payload
        assert (payload["unit_price_cents"], payload["previous_unit_price_cents"]) == (5190, 4990)

    @pytest.mark.parametrize(
        ("list_code", "sku", "price", "error"),
        [
            ("NOPE", "CHAIR-OAK-L", eur(5190), UnknownPriceListError),
            ("BASE", "CHAIR-NONE", eur(5190), UnknownItemError),
            ("BASE", "CHAIR-OAK-L", usd(5190), CurrencyMismatchError),
            ("BASE", "CHAIR-OAK-L", eur(-5190), InvalidPriceError),
        ],
    )
    def test_set_price_raises_and_changes_nothing_when_list_item_or_amount_is_invalid(
        self,
        connection: sqlite3.Connection,
        clock: FixedClock,
        list_code: str,
        sku: str,
        price: Money,
        error: type[Exception],
    ) -> None:
        pricing = priced_shop(connection, clock).pricing
        events_before = outbox_types(connection)

        with pytest.raises(error):
            pricing.set_price(list_code, sku, price)

        assert pricing.price_of("CHAIR-OAK-L", "EUR") == eur(4990)
        assert outbox_types(connection) == events_before

    def test_set_price_accepts_bundle_sku(self, connection: sqlite3.Connection, clock: FixedClock) -> None:
        pricing = priced_shop(connection, clock).pricing

        pricing.set_price("BASE", "SET-PAIR", eur(9900))

        assert pricing.price_of("SET-PAIR", "EUR") == eur(9900)


class TestPriceOf:
    def test_price_of_uses_preferred_list_while_it_is_in_force_and_base_list_afterwards(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        pricing = priced_shop(connection, clock).pricing
        pricing.create_price_list("SPRING", "Spring sale", "EUR", 2, START, START + timedelta(days=7))
        pricing.set_price("SPRING", "CHAIR-OAK-L", eur(4490))

        during = pricing.price_of("CHAIR-OAK-L", "EUR")
        clock.advance(timedelta(days=7))
        after = pricing.price_of("CHAIR-OAK-L", "EUR")

        assert (during, after) == (eur(4490), eur(4990))

    def test_price_of_ignores_list_that_starts_in_the_future(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        pricing = priced_shop(connection, clock).pricing
        pricing.create_price_list("SUMMER", "Summer sale", "EUR", 1, START + timedelta(seconds=1))
        pricing.set_price("SUMMER", "CHAIR-OAK-L", eur(3990))

        assert pricing.price_of("CHAIR-OAK-L", "EUR") == eur(4990)

    def test_price_of_converts_base_price_with_stored_exchange_rate(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        pricing = priced_shop(connection, clock).pricing
        pricing.set_exchange_rate("EUR", "USD", Decimal("1.0835"))

        assert pricing.price_of("CHAIR-OAK-L", "USD") == usd(5407)

    def test_price_of_raises_missing_exchange_rate_when_no_rate_is_stored(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        pricing = priced_shop(connection, clock).pricing

        with pytest.raises(MissingExchangeRateError):
            pricing.price_of("CHAIR-OAK-L", "USD")

    def test_price_of_sums_components_for_bundle_without_own_price(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        pricing = priced_shop(connection, clock).pricing

        assert pricing.price_of("SET-PAIR", "EUR") == eur(11270)
        assert pricing.price_of("SET-ROOM", "EUR") == eur(3 * 11270 + 4 * 3725)

    def test_price_of_raises_missing_price_when_variant_has_no_price(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        shop = priced_shop(connection, clock)
        shop.catalog.add_variant("CHAIR", "CHAIR-OAK-M", {"color": "oak", "size": "M"}, 7100, BOX)

        with pytest.raises(MissingPriceError):
            shop.pricing.price_of("CHAIR-OAK-M", "EUR")

    def test_price_of_raises_for_unknown_item_and_invalid_currency(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        pricing = priced_shop(connection, clock).pricing

        with pytest.raises(UnknownItemError):
            pricing.price_of("CHAIR-NONE", "EUR")
        with pytest.raises(InvalidQuoteRequestError):
            pricing.price_of("CHAIR-OAK-L", "eur")


class TestTaxRates:
    def test_tax_rate_of_returns_own_rate_or_rate_inherited_from_nearest_parent(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        pricing = priced_shop(connection, clock).pricing
        pricing.set_tax_rate("FURNITURE", 1000)

        assert pricing.tax_rate_of("CHAIRS") == 1000
        assert pricing.tax_rate_of("LIGHT") == 700
        assert pricing.tax_rate_of("HOME") == 1900

    def test_set_tax_rate_replaces_existing_rate(self, connection: sqlite3.Connection, clock: FixedClock) -> None:
        pricing = priced_shop(connection, clock).pricing

        assert pricing.set_tax_rate("LIGHT", 1900) == TaxRate("LIGHT", 1900)
        assert pricing.tax_rate_of("LIGHT") == 1900

    def test_set_tax_rate_raises_for_unknown_category_or_invalid_rate_and_keeps_rates(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        pricing = priced_shop(connection, clock).pricing

        with pytest.raises(UnknownCategoryError):
            pricing.set_tax_rate("GARDEN", 700)
        with pytest.raises(InvalidTaxRateError):
            pricing.set_tax_rate("LIGHT", 10_001)

        assert pricing.tax_rate_of("LIGHT") == 700

    def test_tax_rate_of_raises_missing_tax_rate_when_no_category_on_path_has_one(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        shop = priced_shop(connection, clock)
        shop.catalog.add_category("GARDEN", "Garden")

        with pytest.raises(MissingTaxRateError):
            shop.pricing.tax_rate_of("GARDEN")


class TestExchangeRates:
    def test_set_exchange_rate_returns_rate_and_replaces_previous_one(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        pricing = priced_shop(connection, clock).pricing
        pricing.set_exchange_rate("EUR", "USD", Decimal("1.0835"))

        replaced = pricing.set_exchange_rate("EUR", "USD", Decimal("1.1"))

        assert replaced == ExchangeRate("EUR", "USD", Decimal("1.1"))
        assert pricing.price_of("CHAIR-OAK-L", "USD") == usd(5489)

    def test_set_exchange_rate_raises_invalid_exchange_rate_when_rate_is_not_positive(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        pricing = priced_shop(connection, clock).pricing

        with pytest.raises(InvalidExchangeRateError):
            pricing.set_exchange_rate("EUR", "USD", Decimal("0"))


class TestDiscounts:
    def test_define_discount_persists_rule_and_get_discount_returns_it(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        pricing = priced_shop(connection, clock).pricing
        rule = discount("CHAIRS", DiscountScope.CATEGORY, target="CHAIRS", percent_bp=1200, coupon_code="SIT-26")

        assert pricing.define_discount(rule) == rule
        assert pricing.get_discount("CHAIRS") == rule

    def test_define_discount_raises_duplicate_discount_when_code_exists(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        pricing = priced_shop(connection, clock).pricing
        original = discount("TEN", DiscountScope.ORDER, percent_bp=1000)
        pricing.define_discount(original)

        with pytest.raises(DuplicateDiscountError):
            pricing.define_discount(discount("TEN", DiscountScope.ORDER, percent_bp=2000))

        assert pricing.get_discount("TEN") == original

    def test_define_discount_raises_duplicate_coupon_when_coupon_is_used_by_another_rule(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        pricing = priced_shop(connection, clock).pricing
        pricing.define_discount(discount("TEN", DiscountScope.ORDER, percent_bp=1000, coupon_code="HELLO-26"))

        with pytest.raises(DuplicateCouponError):
            pricing.define_discount(discount("TWENTY", DiscountScope.ORDER, percent_bp=2000, coupon_code="HELLO-26"))

        with pytest.raises(UnknownDiscountError):
            pricing.get_discount("TWENTY")

    @pytest.mark.parametrize(
        ("scope", "target", "error"),
        [
            (DiscountScope.ITEM, "CHAIR-NONE", UnknownItemError),
            (DiscountScope.CATEGORY, "GARDEN", UnknownCategoryError),
        ],
    )
    def test_define_discount_raises_and_persists_nothing_when_target_does_not_exist(
        self,
        connection: sqlite3.Connection,
        clock: FixedClock,
        scope: DiscountScope,
        target: str,
        error: type[Exception],
    ) -> None:
        pricing = priced_shop(connection, clock).pricing

        with pytest.raises(error):
            pricing.define_discount(discount("GONE", scope, target=target, percent_bp=1000))

        with pytest.raises(UnknownDiscountError):
            pricing.get_discount("GONE")
