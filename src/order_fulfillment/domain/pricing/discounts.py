"""Discount rules and how they combine.

Item and category rules reduce single lines, order rules reduce the whole order after the line discounts. On each line
and on the order, the customer gets the better of two options: all applicable non-exclusive rules stacked, or the best
single exclusive rule. Exclusivity only competes within its level; an exclusive line rule does not prevent an order
rule.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from fractions import Fraction

from order_fulfillment.domain.common.money import Money, Rounding
from order_fulfillment.domain.common.sku import is_valid_sku
from order_fulfillment.domain.pricing.errors import InvalidDiscountError
from order_fulfillment.domain.pricing.model import Period, is_valid_code
from order_fulfillment.domain.pricing.tax import BASIS_POINTS


class DiscountScope(StrEnum):
    ITEM = "ITEM"
    CATEGORY = "CATEGORY"
    ORDER = "ORDER"


class DiscountKind(StrEnum):
    PERCENTAGE = "PERCENTAGE"
    FIXED_AMOUNT = "FIXED_AMOUNT"


@dataclass(frozen=True, slots=True)
class DiscountRule:
    """A discount and the conditions under which it applies.

    ``target`` is the SKU of an item rule or the category code of a category rule; a category rule also covers all
    subcategories. A fixed amount is taken off per unit on lines and once on the order. ``min_quantity`` is the least
    quantity a line needs, ``min_subtotal`` the least order subtotal after line discounts. A rule with an amount or a
    minimum subtotal only applies to quotes in that currency. A rule with a coupon code only applies when the coupon
    is given.
    """

    code: str
    name: str
    scope: DiscountScope
    kind: DiscountKind
    period: Period
    target: str | None = None
    percent_bp: int | None = None
    amount: Money | None = None
    priority: int = 0
    exclusive: bool = False
    min_quantity: int = 1
    min_subtotal: Money | None = None
    coupon_code: str | None = None

    def __post_init__(self) -> None:
        if not is_valid_code(self.code):
            raise InvalidDiscountError(f"invalid discount code: {self.code!r}")
        if not self.name.strip():
            raise InvalidDiscountError("discount name must not be empty")
        self._check_scope()
        self._check_value()
        if type(self.priority) is not int or self.priority < 0:
            raise InvalidDiscountError(f"priority must be a non-negative integer, got {self.priority!r}")
        if self.coupon_code is not None and not is_valid_code(self.coupon_code):
            raise InvalidDiscountError(f"invalid coupon code: {self.coupon_code!r}")

    @property
    def currency(self) -> str | None:
        if self.amount is not None:
            return self.amount.currency
        if self.min_subtotal is not None:
            return self.min_subtotal.currency
        return None

    def applies_to_line(self, line: LineContext, at: datetime, coupon_code: str | None) -> bool:
        if self.scope is DiscountScope.ITEM:
            on_target = line.sku == self.target
        elif self.scope is DiscountScope.CATEGORY:
            on_target = self.target in line.category_path
        else:
            return False
        return (
            on_target and line.quantity >= self.min_quantity and self._in_force(at, line.subtotal.currency, coupon_code)
        )

    def applies_to_order(self, subtotal: Money, at: datetime, coupon_code: str | None) -> bool:
        if self.scope is not DiscountScope.ORDER or not self._in_force(at, subtotal.currency, coupon_code):
            return False
        return self.min_subtotal is None or subtotal >= self.min_subtotal

    def discount_on(self, remaining: Money, quantity: int) -> Money:
        """What the rule takes off ``remaining``, which is never reduced below zero.

        Percentages are rounded half up; a fixed amount counts once per unit on a line and once on the order.
        """
        if self.kind is DiscountKind.PERCENTAGE:
            assert self.percent_bp is not None
            return remaining.multiply(Fraction(self.percent_bp, BASIS_POINTS), Rounding.HALF_UP)
        assert self.amount is not None
        units = 1 if self.scope is DiscountScope.ORDER else quantity
        return min(self.amount.times(units), remaining)

    def _in_force(self, at: datetime, currency: str, coupon_code: str | None) -> bool:
        if not self.period.contains(at):
            return False
        if self.currency is not None and self.currency != currency:
            return False
        return self.coupon_code is None or self.coupon_code == coupon_code

    def _check_scope(self) -> None:
        if self.scope is DiscountScope.ORDER:
            if self.target is not None:
                raise InvalidDiscountError("an order discount has no target")
            if self.min_quantity != 1:
                raise InvalidDiscountError("an order discount has no minimum quantity")
        else:
            valid = is_valid_sku if self.scope is DiscountScope.ITEM else is_valid_code
            if self.target is None or not valid(self.target):
                raise InvalidDiscountError(f"invalid target for a {self.scope.value} discount: {self.target!r}")
            if self.min_subtotal is not None:
                raise InvalidDiscountError("only an order discount can have a minimum subtotal")
        if type(self.min_quantity) is not int or self.min_quantity < 1:
            raise InvalidDiscountError(f"minimum quantity must be a positive integer, got {self.min_quantity!r}")

    def _check_value(self) -> None:
        if self.kind is DiscountKind.PERCENTAGE:
            if self.amount is not None:
                raise InvalidDiscountError("a percentage discount has no amount")
            if type(self.percent_bp) is not int or not 0 < self.percent_bp <= BASIS_POINTS:
                raise InvalidDiscountError(
                    f"percentage must be between 1 and {BASIS_POINTS} basis points, got {self.percent_bp!r}"
                )
        else:
            if self.percent_bp is not None:
                raise InvalidDiscountError("a fixed amount discount has no percentage")
            if self.amount is None or self.amount.cents <= 0:
                raise InvalidDiscountError("a fixed amount discount needs a positive amount")
        if self.min_subtotal is not None:
            if self.min_subtotal.cents <= 0:
                raise InvalidDiscountError("minimum subtotal must be positive")
            if self.amount is not None and self.amount.currency != self.min_subtotal.currency:
                raise InvalidDiscountError("amount and minimum subtotal must be in the same currency")


@dataclass(frozen=True, slots=True)
class LineContext:
    """What line rules look at: the item, its quantity, its category path from the root and its undiscounted total."""

    sku: str
    quantity: int
    category_path: tuple[str, ...]
    subtotal: Money


@dataclass(frozen=True, slots=True)
class AppliedDiscount:
    rule_code: str
    amount: Money


def line_discounts(
    rules: Sequence[DiscountRule], line: LineContext, at: datetime, coupon_code: str | None
) -> list[AppliedDiscount]:
    applicable = [rule for rule in rules if rule.applies_to_line(line, at, coupon_code)]
    return best_combination(applicable, line.subtotal, line.quantity)


def order_discounts(
    rules: Sequence[DiscountRule], subtotal: Money, at: datetime, coupon_code: str | None
) -> list[AppliedDiscount]:
    applicable = [rule for rule in rules if rule.applies_to_order(subtotal, at, coupon_code)]
    return best_combination(applicable, subtotal, 1)


def best_combination(applicable: Sequence[DiscountRule], base: Money, quantity: int) -> list[AppliedDiscount]:
    """The combination of rules that takes the most off ``base``.

    Candidates are all non-exclusive rules stacked, and every exclusive rule on its own. Stacked rules apply one
    after another in order of priority, then code, each to what the previous ones left. On equal discounts the stack
    wins over exclusive rules, and an exclusive rule wins over those after it in that order. Rules that end up taking
    nothing off are left out.
    """
    ordered = sorted(applicable, key=lambda rule: (rule.priority, rule.code))
    candidates: list[list[DiscountRule]] = []
    stack = [rule for rule in ordered if not rule.exclusive]
    if stack:
        candidates.append(stack)
    candidates.extend([rule] for rule in ordered if rule.exclusive)

    best: list[AppliedDiscount] = []
    best_total = -1
    for candidate in candidates:
        applied = _apply_in_order(candidate, base, quantity)
        total = sum(discount.amount.cents for discount in applied)
        if total > best_total:
            best, best_total = applied, total
    return [discount for discount in best if not discount.amount.is_zero()]


def _apply_in_order(rules: Sequence[DiscountRule], base: Money, quantity: int) -> list[AppliedDiscount]:
    remaining = base
    applied: list[AppliedDiscount] = []
    for rule in rules:
        amount = rule.discount_on(remaining, quantity)
        remaining = remaining - amount
        applied.append(AppliedDiscount(rule.code, amount))
    return applied
