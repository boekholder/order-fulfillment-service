from __future__ import annotations

import sqlite3
from decimal import Decimal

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
from order_fulfillment.persistence.database import format_timestamp, parse_timestamp

_DISCOUNT_COLUMNS = (
    "code, name, scope, kind, target, percent_bp, amount_cents, currency, priority, exclusive, min_quantity, "
    "min_subtotal_cents, coupon_code, valid_from, valid_until"
)


class PriceListRepository:
    def __init__(self, connection: sqlite3.Connection) -> None:
        self._connection = connection

    def add(self, price_list: PriceList) -> None:
        self._connection.execute(
            "INSERT INTO price_lists (code, name, currency, priority, valid_from, valid_until) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (
                price_list.code,
                price_list.name,
                price_list.currency,
                price_list.priority,
                *_period_columns(price_list.period),
            ),
        )

    def get(self, code: str) -> PriceList | None:
        row = self._connection.execute(
            "SELECT code, name, currency, priority, valid_from, valid_until FROM price_lists WHERE code = ?", (code,)
        ).fetchone()
        return None if row is None else _to_price_list(row)

    def list_all(self) -> list[PriceList]:
        rows = self._connection.execute(
            "SELECT code, name, currency, priority, valid_from, valid_until FROM price_lists "
            "ORDER BY currency, priority, code"
        )
        return [_to_price_list(row) for row in rows]


class PriceRepository:
    def __init__(self, connection: sqlite3.Connection) -> None:
        self._connection = connection

    def set(self, price_list_code: str, sku: str, unit_price_cents: int) -> None:
        self._connection.execute(
            "INSERT INTO prices (price_list_code, sku, unit_price_cents) VALUES (?, ?, ?) "
            "ON CONFLICT (price_list_code, sku) DO UPDATE SET unit_price_cents = excluded.unit_price_cents",
            (price_list_code, sku, unit_price_cents),
        )

    def get_cents(self, price_list_code: str, sku: str) -> int | None:
        row = self._connection.execute(
            "SELECT unit_price_cents FROM prices WHERE price_list_code = ? AND sku = ?", (price_list_code, sku)
        ).fetchone()
        return None if row is None else int(row["unit_price_cents"])

    def for_sku(self, sku: str) -> list[ListPrice]:
        """The item's prices in all lists, in any currency and period, ordered by list priority and code."""
        rows = self._connection.execute(
            "SELECT l.code, l.currency, l.priority, l.valid_from, l.valid_until, p.unit_price_cents "
            "FROM prices p JOIN price_lists l ON l.code = p.price_list_code "
            "WHERE p.sku = ? ORDER BY l.priority, l.code",
            (sku,),
        )
        return [
            ListPrice(
                price_list_code=row["code"],
                priority=row["priority"],
                period=_to_period(row),
                unit_price=Money(row["unit_price_cents"], row["currency"]),
            )
            for row in rows
        ]


class TaxRateRepository:
    def __init__(self, connection: sqlite3.Connection) -> None:
        self._connection = connection

    def set(self, tax_rate: TaxRate) -> None:
        self._connection.execute(
            "INSERT INTO tax_rates (category_code, rate_bp) VALUES (?, ?) "
            "ON CONFLICT (category_code) DO UPDATE SET rate_bp = excluded.rate_bp",
            (tax_rate.category_code, tax_rate.rate_bp),
        )

    def all(self) -> dict[str, int]:
        """Rates in basis points by category code."""
        rows = self._connection.execute("SELECT category_code, rate_bp FROM tax_rates ORDER BY category_code")
        return {row["category_code"]: row["rate_bp"] for row in rows}


class ExchangeRateRepository:
    def __init__(self, connection: sqlite3.Connection) -> None:
        self._connection = connection

    def set(self, rate: ExchangeRate) -> None:
        self._connection.execute(
            "INSERT INTO exchange_rates (source_currency, target_currency, rate) VALUES (?, ?, ?) "
            "ON CONFLICT (source_currency, target_currency) DO UPDATE SET rate = excluded.rate",
            (rate.source, rate.target, str(rate.rate)),
        )

    def get(self, source: str, target: str) -> ExchangeRate | None:
        row = self._connection.execute(
            "SELECT rate FROM exchange_rates WHERE source_currency = ? AND target_currency = ?", (source, target)
        ).fetchone()
        return None if row is None else ExchangeRate(source, target, Decimal(row["rate"]))


class DiscountRuleRepository:
    def __init__(self, connection: sqlite3.Connection) -> None:
        self._connection = connection

    def add(self, rule: DiscountRule) -> None:
        self._connection.execute(
            f"INSERT INTO discount_rules ({_DISCOUNT_COLUMNS}) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                rule.code,
                rule.name,
                rule.scope.value,
                rule.kind.value,
                rule.target,
                rule.percent_bp,
                None if rule.amount is None else rule.amount.cents,
                rule.currency,
                rule.priority,
                int(rule.exclusive),
                rule.min_quantity,
                None if rule.min_subtotal is None else rule.min_subtotal.cents,
                rule.coupon_code,
                *_period_columns(rule.period),
            ),
        )

    def get(self, code: str) -> DiscountRule | None:
        row = self._connection.execute(
            f"SELECT {_DISCOUNT_COLUMNS} FROM discount_rules WHERE code = ?", (code,)
        ).fetchone()
        return None if row is None else _to_rule(row)

    def by_coupon(self, coupon_code: str) -> DiscountRule | None:
        row = self._connection.execute(
            f"SELECT {_DISCOUNT_COLUMNS} FROM discount_rules WHERE coupon_code = ?", (coupon_code,)
        ).fetchone()
        return None if row is None else _to_rule(row)

    def list_all(self) -> list[DiscountRule]:
        rows = self._connection.execute(f"SELECT {_DISCOUNT_COLUMNS} FROM discount_rules ORDER BY priority, code")
        return [_to_rule(row) for row in rows]


def _period_columns(period: Period) -> tuple[str, str | None]:
    until = None if period.valid_until is None else format_timestamp(period.valid_until)
    return format_timestamp(period.valid_from), until


def _to_period(row: sqlite3.Row) -> Period:
    until = row["valid_until"]
    return Period(parse_timestamp(row["valid_from"]), None if until is None else parse_timestamp(until))


def _to_price_list(row: sqlite3.Row) -> PriceList:
    return PriceList(row["code"], row["name"], row["currency"], row["priority"], _to_period(row))


def _to_rule(row: sqlite3.Row) -> DiscountRule:
    currency = row["currency"]
    amount = None if row["amount_cents"] is None else Money(row["amount_cents"], currency)
    min_subtotal = None if row["min_subtotal_cents"] is None else Money(row["min_subtotal_cents"], currency)
    return DiscountRule(
        code=row["code"],
        name=row["name"],
        scope=DiscountScope(row["scope"]),
        kind=DiscountKind(row["kind"]),
        period=_to_period(row),
        target=row["target"],
        percent_bp=row["percent_bp"],
        amount=amount,
        priority=row["priority"],
        exclusive=bool(row["exclusive"]),
        min_quantity=row["min_quantity"],
        min_subtotal=min_subtotal,
        coupon_code=row["coupon_code"],
    )
