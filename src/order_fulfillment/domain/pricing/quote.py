"""Pricing a list of items: line discounts, order discounts, tax and totals."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime

from order_fulfillment.domain.common.errors import CurrencyMismatchError
from order_fulfillment.domain.common.money import Money, sum_money
from order_fulfillment.domain.pricing.discounts import (
    AppliedDiscount,
    DiscountRule,
    LineContext,
    line_discounts,
    order_discounts,
)
from order_fulfillment.domain.pricing.tax import tax_on


@dataclass(frozen=True, slots=True)
class QuoteLineInput:
    sku: str
    quantity: int
    unit_price: Money
    category_path: tuple[str, ...]
    tax_rate_bp: int


@dataclass(frozen=True, slots=True)
class QuoteLine:
    """A priced line. ``order_discount`` is the line's share of the order discounts; tax is charged on ``net``."""

    sku: str
    quantity: int
    unit_price: Money
    line_discounts: tuple[AppliedDiscount, ...]
    order_discount: Money
    tax_rate_bp: int
    tax: Money

    @property
    def subtotal(self) -> Money:
        return self.unit_price.times(self.quantity)

    @property
    def line_discount(self) -> Money:
        return sum_money([discount.amount for discount in self.line_discounts], self.unit_price.currency)

    @property
    def discount(self) -> Money:
        return self.line_discount + self.order_discount

    @property
    def net(self) -> Money:
        return self.subtotal - self.discount

    @property
    def gross(self) -> Money:
        return self.net + self.tax


@dataclass(frozen=True, slots=True)
class TaxSummary:
    rate_bp: int
    net: Money
    tax: Money


@dataclass(frozen=True, slots=True)
class Quote:
    currency: str
    priced_at: datetime
    coupon_code: str | None
    lines: tuple[QuoteLine, ...]
    order_discounts: tuple[AppliedDiscount, ...]

    @property
    def subtotal(self) -> Money:
        return self._sum(line.subtotal for line in self.lines)

    @property
    def discount_total(self) -> Money:
        return self._sum(line.discount for line in self.lines)

    @property
    def net_total(self) -> Money:
        return self._sum(line.net for line in self.lines)

    @property
    def tax_total(self) -> Money:
        return self._sum(line.tax for line in self.lines)

    @property
    def gross_total(self) -> Money:
        return self._sum(line.gross for line in self.lines)

    def taxes(self) -> list[TaxSummary]:
        """Net amounts and tax per rate, ordered by rate."""
        by_rate: dict[int, tuple[Money, Money]] = {}
        zero = Money.zero(self.currency)
        for line in self.lines:
            net, tax = by_rate.get(line.tax_rate_bp, (zero, zero))
            by_rate[line.tax_rate_bp] = (net + line.net, tax + line.tax)
        return [TaxSummary(rate, net, tax) for rate, (net, tax) in sorted(by_rate.items())]

    def _sum(self, amounts: Iterable[Money]) -> Money:
        return sum_money(list(amounts), self.currency)


def build_quote(
    inputs: Sequence[QuoteLineInput],
    rules: Sequence[DiscountRule],
    at: datetime,
    currency: str,
    coupon_code: str | None = None,
) -> Quote:
    """Prices the lines in their given order.

    Line discounts come first. Order discounts are then computed on the sum of the discounted lines and split across
    the lines in proportion to their discounted amounts, so that the shares add up to the order discount exactly.
    Tax is computed per line on what remains.
    """
    if not inputs:
        raise ValueError("a quote needs at least one line")
    for line_input in inputs:
        if line_input.unit_price.currency != currency:
            raise CurrencyMismatchError(line_input.unit_price.currency, currency)

    discounted: list[tuple[QuoteLineInput, list[AppliedDiscount], Money]] = []
    for line_input in inputs:
        subtotal = line_input.unit_price.times(line_input.quantity)
        context = LineContext(line_input.sku, line_input.quantity, line_input.category_path, subtotal)
        applied = line_discounts(rules, context, at, coupon_code)
        remaining = subtotal - sum_money([discount.amount for discount in applied], currency)
        discounted.append((line_input, applied, remaining))

    order_base = sum_money([remaining for _, _, remaining in discounted], currency)
    on_order = order_discounts(rules, order_base, at, coupon_code)
    order_total = sum_money([discount.amount for discount in on_order], currency)
    if order_total.is_zero():
        shares = [Money.zero(currency)] * len(discounted)
    else:
        shares = order_total.allocate([remaining.cents for _, _, remaining in discounted])

    lines = tuple(
        QuoteLine(
            sku=line_input.sku,
            quantity=line_input.quantity,
            unit_price=line_input.unit_price,
            line_discounts=tuple(applied),
            order_discount=share,
            tax_rate_bp=line_input.tax_rate_bp,
            tax=tax_on(remaining - share, line_input.tax_rate_bp),
        )
        for (line_input, applied, remaining), share in zip(discounted, shares, strict=True)
    )
    return Quote(currency, at, coupon_code, lines, tuple(on_order))
