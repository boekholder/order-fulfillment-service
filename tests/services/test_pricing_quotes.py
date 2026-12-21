import sqlite3
from datetime import timedelta
from decimal import Decimal

import pytest

from order_fulfillment.domain.catalog import InvalidItemRequestError, ItemNotSellableError, UnknownItemError
from order_fulfillment.domain.common import FixedClock
from order_fulfillment.domain.pricing import (
    AppliedDiscount,
    CouponNotValidError,
    DiscountKind,
    DiscountScope,
    InvalidQuoteRequestError,
    MissingTaxRateError,
    Period,
    TaxSummary,
    UnknownCouponError,
)
from tests.conftest import START
from tests.services.catalog_support import BOX
from tests.services.inventory_support import outbox_types
from tests.services.pricing_support import LONG_AGO, discount, eur, priced_shop, usd


class TestQuote:
    def test_quote_prices_lines_and_taxes_them_with_rate_of_their_category(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        pricing = priced_shop(connection, clock).pricing

        quote = pricing.quote([("CHAIR-OAK-L", 3), ("LAMP-BRASS", 2)], "EUR")

        oak, lamp = quote.lines
        assert (oak.sku, oak.unit_price, oak.subtotal, oak.tax_rate_bp, oak.tax) == (
            "CHAIR-OAK-L",
            eur(4990),
            eur(14970),
            1900,
            eur(2844),
        )
        assert (lamp.sku, lamp.unit_price, lamp.subtotal, lamp.tax_rate_bp, lamp.tax) == (
            "LAMP-BRASS",
            eur(1290),
            eur(2580),
            700,
            eur(181),
        )
        assert (quote.net_total, quote.tax_total, quote.gross_total) == (eur(17550), eur(3025), eur(20575))
        assert (quote.currency, quote.priced_at, quote.coupon_code) == ("EUR", START, None)

    def test_quote_prices_bundle_from_components_and_taxes_it_by_bundle_category(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        shop = priced_shop(connection, clock)
        shop.pricing.set_tax_rate("CHAIRS", 1000)

        quote = shop.pricing.quote([("SET-PAIR", 2)], "EUR")

        (pair,) = quote.lines
        assert (pair.unit_price, pair.subtotal, pair.tax_rate_bp, pair.tax) == (eur(11270), eur(22540), 1000, eur(2254))

    def test_quote_applies_category_discount_to_items_and_bundles_below_that_category(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        pricing = priced_shop(connection, clock).pricing
        pricing.define_discount(discount("FURN", DiscountScope.CATEGORY, target="FURNITURE", percent_bp=1000))

        quote = pricing.quote([("CHAIR-OAK-L", 3), ("SET-PAIR", 1), ("LAMP-BRASS", 1)], "EUR")

        assert [line.line_discounts for line in quote.lines] == [
            (AppliedDiscount("FURN", eur(1497)),),
            (AppliedDiscount("FURN", eur(1127)),),
            (),
        ]
        assert quote.discount_total == eur(2624)

    def test_quote_splits_order_discount_across_lines_and_taxes_the_rest(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        pricing = priced_shop(connection, clock).pricing
        pricing.define_discount(discount("ALL", DiscountScope.ORDER, percent_bp=1000))

        quote = pricing.quote([("CHAIR-OAK-L", 1), ("LAMP-BRASS", 1)], "EUR")

        assert quote.order_discounts == (AppliedDiscount("ALL", eur(628)),)
        assert [(line.order_discount, line.net, line.tax) for line in quote.lines] == [
            (eur(499), eur(4491), eur(853)),
            (eur(129), eur(1161), eur(81)),
        ]
        assert quote.taxes() == [TaxSummary(700, eur(1161), eur(81)), TaxSummary(1900, eur(4491), eur(853))]

    def test_quote_converts_prices_and_applies_only_discounts_valid_in_that_currency(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        pricing = priced_shop(connection, clock).pricing
        pricing.set_exchange_rate("EUR", "USD", Decimal("1.0835"))
        pricing.define_discount(discount("FIVE", DiscountScope.ORDER, kind=DiscountKind.FIXED_AMOUNT, amount=eur(500)))
        pricing.define_discount(discount("TWO", DiscountScope.ITEM, target="CHAIR-OAK-L", percent_bp=200))

        quote = pricing.quote([("CHAIR-OAK-L", 2)], "USD")

        (oak,) = quote.lines
        assert (oak.unit_price, oak.subtotal) == (usd(5407), usd(10814))
        assert oak.line_discounts == (AppliedDiscount("TWO", usd(216)),)
        assert quote.order_discounts == ()
        assert (oak.net, oak.tax) == (usd(10598), usd(2014))

    def test_quote_writes_no_outbox_events(self, connection: sqlite3.Connection, clock: FixedClock) -> None:
        pricing = priced_shop(connection, clock).pricing
        before = outbox_types(connection)

        pricing.quote([("CHAIR-OAK-L", 1)], "EUR")

        assert outbox_types(connection) == before


class TestCoupons:
    def test_quote_applies_coupon_discount_when_coupon_is_given(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        pricing = priced_shop(connection, clock).pricing
        pricing.define_discount(discount("WELCOME", DiscountScope.ORDER, percent_bp=1500, coupon_code="HELLO-26"))

        with_coupon = pricing.quote([("CHAIR-OAK-L", 1)], "EUR", "HELLO-26")
        without = pricing.quote([("CHAIR-OAK-L", 1)], "EUR")

        assert with_coupon.order_discounts == (AppliedDiscount("WELCOME", eur(749)),)
        assert with_coupon.coupon_code == "HELLO-26"
        assert without.order_discounts == ()

    def test_quote_accepts_valid_coupon_whose_conditions_are_not_met_without_discount(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        pricing = priced_shop(connection, clock).pricing
        pricing.define_discount(
            discount("BIG", DiscountScope.ORDER, percent_bp=1500, coupon_code="BIG-26", min_subtotal=eur(10000))
        )

        quote = pricing.quote([("CHAIR-OAK-L", 1)], "EUR", "BIG-26")

        assert quote.order_discounts == ()
        assert quote.coupon_code == "BIG-26"

    def test_quote_raises_unknown_coupon_when_no_discount_has_the_coupon(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        pricing = priced_shop(connection, clock).pricing

        with pytest.raises(UnknownCouponError):
            pricing.quote([("CHAIR-OAK-L", 1)], "EUR", "HELLO-26")

    @pytest.mark.parametrize(
        "period",
        [Period(LONG_AGO, START), Period(START + timedelta(microseconds=1))],
    )
    def test_quote_raises_coupon_not_valid_when_coupon_has_ended_or_not_yet_started(
        self, connection: sqlite3.Connection, clock: FixedClock, period: Period
    ) -> None:
        pricing = priced_shop(connection, clock).pricing
        pricing.define_discount(
            discount("WELCOME", DiscountScope.ORDER, percent_bp=1500, coupon_code="HELLO-26", period=period)
        )

        with pytest.raises(CouponNotValidError):
            pricing.quote([("CHAIR-OAK-L", 1)], "EUR", "HELLO-26")

    def test_quote_accepts_coupon_at_first_instant_of_its_period(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        pricing = priced_shop(connection, clock).pricing
        pricing.define_discount(
            discount("WELCOME", DiscountScope.ORDER, percent_bp=1500, coupon_code="HELLO-26", period=Period(START))
        )

        assert pricing.quote([("CHAIR-OAK-L", 1)], "EUR", "HELLO-26").discount_total == eur(749)


class TestRejectedQuotes:
    @pytest.mark.parametrize(
        ("items", "error"),
        [
            ([], InvalidItemRequestError),
            ([("CHAIR-OAK-L", 1), ("CHAIR-OAK-L", 2)], InvalidItemRequestError),
            ([("CHAIR-OAK-L", 0)], InvalidItemRequestError),
            ([("CHAIR-NONE", 1)], UnknownItemError),
        ],
    )
    def test_quote_raises_catalog_error_when_items_are_invalid_or_unknown(
        self,
        connection: sqlite3.Connection,
        clock: FixedClock,
        items: list[tuple[str, int]],
        error: type[Exception],
    ) -> None:
        pricing = priced_shop(connection, clock).pricing

        with pytest.raises(error):
            pricing.quote(items, "EUR")

    def test_quote_raises_item_not_sellable_when_bundle_contains_discontinued_variant(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        shop = priced_shop(connection, clock)
        shop.catalog.discontinue("LAMP-BRASS")

        with pytest.raises(ItemNotSellableError) as raised:
            shop.pricing.quote([("CHAIR-OAK-L", 1), ("SET-PAIR", 1)], "EUR")

        assert raised.value.sku == "SET-PAIR"

    def test_quote_raises_invalid_quote_request_when_currency_is_invalid(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        pricing = priced_shop(connection, clock).pricing

        with pytest.raises(InvalidQuoteRequestError):
            pricing.quote([("CHAIR-OAK-L", 1)], "Euro")

    def test_quote_raises_missing_tax_rate_when_item_category_has_no_rate(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        shop = priced_shop(connection, clock)
        shop.catalog.add_category("GARDEN", "Garden")
        shop.catalog.add_product("BENCH", "Bench", "GARDEN")
        shop.catalog.add_variant("BENCH", "BENCH-TEAK", {}, 21000, BOX)
        shop.pricing.set_price("BASE", "BENCH-TEAK", eur(18900))

        with pytest.raises(MissingTaxRateError) as raised:
            shop.pricing.quote([("CHAIR-OAK-L", 1), ("BENCH-TEAK", 1)], "EUR")

        assert raised.value.category_code == "GARDEN"
