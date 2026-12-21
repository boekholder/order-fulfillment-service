import sqlite3
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from order_fulfillment.domain.common import Money
from order_fulfillment.domain.pricing import (
    DiscountKind,
    DiscountRule,
    DiscountScope,
    ExchangeRate,
    ListPrice,
    Period,
    PriceList,
    TaxRate,
)
from order_fulfillment.persistence.pricing import (
    DiscountRuleRepository,
    ExchangeRateRepository,
    PriceListRepository,
    PriceRepository,
    TaxRateRepository,
)

START = datetime(2026, 3, 1, 8, 15, 30, 250000, tzinfo=UTC)
END = START + timedelta(days=31)


def add_lists(connection: sqlite3.Connection) -> PriceListRepository:
    lists = PriceListRepository(connection)
    lists.add(PriceList("BASE", "Standard", "EUR", 5, Period(START)))
    lists.add(PriceList("SPRING", "Spring sale", "EUR", 2, Period(START, END)))
    lists.add(PriceList("US", "United States", "USD", 1, Period(START)))
    return lists


class TestPriceListRepository:
    def test_get_restores_price_list_with_period_when_it_was_added(self, connection: sqlite3.Connection) -> None:
        lists = add_lists(connection)

        assert lists.get("SPRING") == PriceList("SPRING", "Spring sale", "EUR", 2, Period(START, END))
        assert lists.get("BASE") == PriceList("BASE", "Standard", "EUR", 5, Period(START))

    def test_get_returns_none_when_code_is_unknown(self, connection: sqlite3.Connection) -> None:
        assert PriceListRepository(connection).get("NOPE") is None

    def test_list_all_orders_by_currency_then_priority_then_code(self, connection: sqlite3.Connection) -> None:
        lists = add_lists(connection)
        lists.add(PriceList("ALPHA", "Alpha", "EUR", 5, Period(START)))

        assert [price_list.code for price_list in lists.list_all()] == ["SPRING", "ALPHA", "BASE", "US"]

    def test_add_raises_integrity_error_when_code_exists(self, connection: sqlite3.Connection) -> None:
        lists = add_lists(connection)

        with pytest.raises(sqlite3.IntegrityError):
            lists.add(PriceList("BASE", "Other", "EUR", 1, Period(START)))


class TestPriceRepository:
    def test_for_sku_returns_prices_of_all_lists_with_list_details_ordered_by_priority(
        self, connection: sqlite3.Connection
    ) -> None:
        add_lists(connection)
        prices = PriceRepository(connection)
        prices.set("BASE", "CHAIR-OAK-L", 4990)
        prices.set("US", "CHAIR-OAK-L", 5590)
        prices.set("SPRING", "CHAIR-OAK-L", 4490)
        prices.set("BASE", "LAMP-BRASS", 1290)

        assert prices.for_sku("CHAIR-OAK-L") == [
            ListPrice("US", 1, Period(START), Money(5590, "USD")),
            ListPrice("SPRING", 2, Period(START, END), Money(4490, "EUR")),
            ListPrice("BASE", 5, Period(START), Money(4990, "EUR")),
        ]

    def test_set_replaces_existing_price_of_item_in_same_list(self, connection: sqlite3.Connection) -> None:
        add_lists(connection)
        prices = PriceRepository(connection)
        prices.set("BASE", "CHAIR-OAK-L", 4990)

        prices.set("BASE", "CHAIR-OAK-L", 5190)

        assert prices.get_cents("BASE", "CHAIR-OAK-L") == 5190
        assert len(prices.for_sku("CHAIR-OAK-L")) == 1

    def test_get_cents_returns_none_when_list_has_no_price_for_item(self, connection: sqlite3.Connection) -> None:
        add_lists(connection)
        prices = PriceRepository(connection)
        prices.set("BASE", "CHAIR-OAK-L", 4990)

        assert prices.get_cents("SPRING", "CHAIR-OAK-L") is None
        assert prices.for_sku("LAMP-BRASS") == []

    def test_set_raises_integrity_error_when_list_does_not_exist(self, connection: sqlite3.Connection) -> None:
        with pytest.raises(sqlite3.IntegrityError):
            PriceRepository(connection).set("NOPE", "CHAIR-OAK-L", 4990)


class TestTaxRateRepository:
    def test_all_returns_rates_by_category_and_set_replaces_existing_rate(self, connection: sqlite3.Connection) -> None:
        connection.execute("INSERT INTO categories (code, name) VALUES ('HOME', 'Home'), ('FOOD', 'Food')")
        rates = TaxRateRepository(connection)
        rates.set(TaxRate("HOME", 1900))
        rates.set(TaxRate("FOOD", 1900))

        rates.set(TaxRate("FOOD", 700))

        assert rates.all() == {"FOOD": 700, "HOME": 1900}

    def test_set_raises_integrity_error_when_category_does_not_exist(self, connection: sqlite3.Connection) -> None:
        with pytest.raises(sqlite3.IntegrityError):
            TaxRateRepository(connection).set(TaxRate("NOPE", 1900))


class TestExchangeRateRepository:
    def test_get_restores_rate_exactly_and_set_replaces_it(self, connection: sqlite3.Connection) -> None:
        rates = ExchangeRateRepository(connection)
        rates.set(ExchangeRate("EUR", "USD", Decimal("1.0835")))
        rates.set(ExchangeRate("EUR", "CHF", Decimal("0.9412")))

        rates.set(ExchangeRate("EUR", "USD", Decimal("1.09125")))

        assert rates.get("EUR", "USD") == ExchangeRate("EUR", "USD", Decimal("1.09125"))
        assert rates.get("EUR", "CHF") == ExchangeRate("EUR", "CHF", Decimal("0.9412"))

    def test_get_does_not_return_inverse_direction(self, connection: sqlite3.Connection) -> None:
        rates = ExchangeRateRepository(connection)
        rates.set(ExchangeRate("EUR", "USD", Decimal("1.0835")))

        assert rates.get("USD", "EUR") is None


def full_rule() -> DiscountRule:
    return DiscountRule(
        code="BIG-SPRING",
        name="Big spring",
        scope=DiscountScope.ORDER,
        kind=DiscountKind.FIXED_AMOUNT,
        period=Period(START, END),
        amount=Money(1500, "EUR"),
        priority=4,
        exclusive=True,
        min_subtotal=Money(20000, "EUR"),
        coupon_code="SPRING-26",
    )


class TestDiscountRuleRepository:
    def test_get_restores_every_field_of_fixed_amount_order_rule(self, connection: sqlite3.Connection) -> None:
        rules = DiscountRuleRepository(connection)
        rules.add(full_rule())

        assert rules.get("BIG-SPRING") == full_rule()

    def test_get_restores_every_field_of_percentage_item_rule(self, connection: sqlite3.Connection) -> None:
        rule = DiscountRule(
            code="OAK",
            name="Oak chairs",
            scope=DiscountScope.ITEM,
            kind=DiscountKind.PERCENTAGE,
            period=Period(START),
            target="CHAIR-OAK-L",
            percent_bp=1250,
            priority=2,
            min_quantity=3,
        )
        rules = DiscountRuleRepository(connection)
        rules.add(rule)

        assert rules.get("OAK") == rule

    def test_by_coupon_finds_rule_with_coupon_and_returns_none_for_unknown_coupon(
        self, connection: sqlite3.Connection
    ) -> None:
        rules = DiscountRuleRepository(connection)
        rules.add(full_rule())

        assert rules.by_coupon("SPRING-26") == full_rule()
        assert rules.by_coupon("WINTER-26") is None
        assert rules.get("NOPE") is None

    def test_list_all_orders_by_priority_then_code(self, connection: sqlite3.Connection) -> None:
        rules = DiscountRuleRepository(connection)
        for code, priority in (("ZED", 1), ("MID", 3), ("ALPHA", 3), ("FIRST", 0)):
            rules.add(
                DiscountRule(
                    code=code,
                    name=code.title(),
                    scope=DiscountScope.ORDER,
                    kind=DiscountKind.PERCENTAGE,
                    period=Period(START),
                    percent_bp=500,
                    priority=priority,
                )
            )

        assert [rule.code for rule in rules.list_all()] == ["FIRST", "ZED", "ALPHA", "MID"]

    def test_add_raises_integrity_error_when_coupon_is_already_used(self, connection: sqlite3.Connection) -> None:
        rules = DiscountRuleRepository(connection)
        rules.add(full_rule())
        other = DiscountRule(
            code="OTHER",
            name="Other",
            scope=DiscountScope.ORDER,
            kind=DiscountKind.PERCENTAGE,
            period=Period(START),
            percent_bp=500,
            coupon_code="SPRING-26",
        )

        with pytest.raises(sqlite3.IntegrityError):
            rules.add(other)
