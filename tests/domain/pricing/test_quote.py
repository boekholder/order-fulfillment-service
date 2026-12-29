from datetime import UTC, datetime
from fractions import Fraction
from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st

from order_fulfillment.domain.common import CurrencyMismatchError, Money
from order_fulfillment.domain.pricing import (
    AppliedDiscount,
    DiscountKind,
    DiscountRule,
    DiscountScope,
    Period,
    QuoteLineInput,
    TaxSummary,
    build_quote,
    tax_on,
)

NOW = datetime(2026, 3, 2, 9, 30, tzinfo=UTC)
ALWAYS = Period(datetime(2026, 1, 1, tzinfo=UTC))
CHAIRS = ("HOME", "FURNITURE", "CHAIRS")
LIGHT = ("HOME", "LIGHT")


def eur(cents: int) -> Money:
    return Money(cents, "EUR")


def item(
    sku: str, quantity: int, unit_cents: int, path: tuple[str, ...] = CHAIRS, rate_bp: int = 1900
) -> QuoteLineInput:
    return QuoteLineInput(sku, quantity, eur(unit_cents), path, rate_bp)


def rule(code: str, scope: DiscountScope, percent_bp: int, target: str | None = None, **extra: Any) -> DiscountRule:
    return DiscountRule(
        code=code,
        name=code.title(),
        scope=scope,
        kind=DiscountKind.PERCENTAGE,
        period=ALWAYS,
        target=target,
        percent_bp=percent_bp,
        **extra,
    )


def fixed_item_rule(code: str, sku: str, cents: int) -> DiscountRule:
    return DiscountRule(
        code=code,
        name=code.title(),
        scope=DiscountScope.ITEM,
        kind=DiscountKind.FIXED_AMOUNT,
        period=ALWAYS,
        target=sku,
        amount=eur(cents),
    )


class TestWithoutDiscounts:
    def test_quote_prices_each_line_and_adds_tax_per_line(self) -> None:
        quote = build_quote([item("CHAIR-OAK-L", 3, 4990), item("LAMP-BRASS", 2, 1290, LIGHT, 700)], [], NOW, "EUR")

        oak, lamp = quote.lines
        assert (oak.subtotal, oak.discount, oak.net, oak.tax, oak.gross) == (
            eur(14970),
            eur(0),
            eur(14970),
            eur(2844),
            eur(17814),
        )
        assert (lamp.subtotal, lamp.net, lamp.tax, lamp.gross) == (eur(2580), eur(2580), eur(181), eur(2761))
        assert (quote.subtotal, quote.discount_total, quote.net_total, quote.tax_total, quote.gross_total) == (
            eur(17550),
            eur(0),
            eur(17550),
            eur(3025),
            eur(20575),
        )

    def test_quote_keeps_lines_in_given_order_and_records_currency_instant_and_coupon(self) -> None:
        quote = build_quote([item("LAMP-BRASS", 1, 1290), item("CHAIR-ASH-M", 1, 3725)], [], NOW, "EUR", "HELLO-26")

        assert [line.sku for line in quote.lines] == ["LAMP-BRASS", "CHAIR-ASH-M"]
        assert (quote.currency, quote.priced_at, quote.coupon_code) == ("EUR", NOW, "HELLO-26")
        assert quote.order_discounts == ()

    def test_taxes_sum_net_and_tax_per_rate_ordered_by_rate(self) -> None:
        quote = build_quote(
            [
                item("CHAIR-OAK-L", 1, 4990, rate_bp=1900),
                item("BOOK", 2, 1450, rate_bp=700),
                item("CHAIR-ASH-M", 2, 3725, rate_bp=1900),
            ],
            [],
            NOW,
            "EUR",
        )

        assert quote.taxes() == [
            TaxSummary(700, eur(2900), eur(203)),
            TaxSummary(1900, eur(12440), eur(948 + 1416)),
        ]

    def test_build_quote_raises_currency_mismatch_when_a_unit_price_is_in_another_currency(self) -> None:
        line = QuoteLineInput("CHAIR-OAK-L", 1, Money(5407, "USD"), CHAIRS, 1900)

        with pytest.raises(CurrencyMismatchError):
            build_quote([line], [], NOW, "EUR")

    def test_build_quote_raises_value_error_when_there_are_no_lines(self) -> None:
        with pytest.raises(ValueError, match="at least one line"):
            build_quote([], [], NOW, "EUR")


class TestDiscounts:
    def test_line_discount_reduces_net_and_tax_is_charged_on_the_rest(self) -> None:
        rules = [rule("OAK", DiscountScope.ITEM, 1500, "CHAIR-OAK-L")]

        quote = build_quote([item("CHAIR-OAK-L", 3, 4990), item("LAMP-BRASS", 1, 1290, LIGHT)], rules, NOW, "EUR")

        oak, lamp = quote.lines
        assert oak.line_discounts == (AppliedDiscount("OAK", eur(2246)),)
        assert (oak.net, oak.tax) == (eur(12724), eur(2418))
        assert (lamp.discount, lamp.net) == (eur(0), eur(1290))

    def test_order_discount_is_computed_on_lines_after_line_discounts(self) -> None:
        rules = [rule("OAK", DiscountScope.ITEM, 1500, "CHAIR-OAK-L"), rule("ALL", DiscountScope.ORDER, 1000)]

        quote = build_quote([item("CHAIR-OAK-L", 3, 4990), item("LAMP-BRASS", 1, 1290, LIGHT)], rules, NOW, "EUR")

        assert quote.order_discounts == (AppliedDiscount("ALL", eur(1401)),)
        assert [line.order_discount for line in quote.lines] == [eur(1272), eur(129)]

    def test_order_discount_shares_add_up_exactly_when_rounding_each_line_would_not(self) -> None:
        rules = [rule("ALL", DiscountScope.ORDER, 1000)]
        lines = [item("CHAIR-OAK-L", 1, 3335), item("CHAIR-ASH-M", 1, 3335), item("LAMP-BRASS", 1, 3335)]

        quote = build_quote(lines, rules, NOW, "EUR")

        assert quote.order_discounts == (AppliedDiscount("ALL", eur(1001)),)
        assert [line.order_discount for line in quote.lines] == [eur(334), eur(334), eur(333)]
        assert quote.discount_total == eur(1001)
        assert quote.net_total == eur(9004)

    def test_order_discount_share_follows_line_amounts_by_largest_remainder(self) -> None:
        rules = [rule("ALL", DiscountScope.ORDER, 700)]
        lines = [item("A-1", 1, 1999), item("B-2", 1, 2999), item("C-3", 1, 5003)]

        quote = build_quote(lines, rules, NOW, "EUR")

        assert quote.order_discounts == (AppliedDiscount("ALL", eur(700)),)
        assert [line.order_discount for line in quote.lines] == [eur(140), eur(210), eur(350)]

    def test_tax_is_charged_on_net_after_order_discount_share(self) -> None:
        rules = [rule("ALL", DiscountScope.ORDER, 1000)]

        quote = build_quote(
            [item("CHAIR-OAK-L", 1, 3335, rate_bp=1900), item("BOOK", 1, 1950, rate_bp=700)], rules, NOW, "EUR"
        )

        chair, book = quote.lines
        assert (chair.order_discount, chair.net, chair.tax) == (eur(334), eur(3001), eur(570))
        assert (book.order_discount, book.net, book.tax) == (eur(195), eur(1755), eur(123))

    def test_order_minimum_is_checked_against_subtotal_after_line_discounts(self) -> None:
        rules = [
            rule("OAK", DiscountScope.ITEM, 1000, "CHAIR-OAK-L"),
            rule("BIG", DiscountScope.ORDER, 500, min_subtotal=eur(13473)),
        ]

        reached = build_quote([item("CHAIR-OAK-L", 3, 4990)], rules, NOW, "EUR")
        missed = build_quote([item("CHAIR-OAK-L", 3, 4700)], rules, NOW, "EUR")

        assert reached.order_discounts == (AppliedDiscount("BIG", eur(674)),)
        assert missed.order_discounts == ()
        assert missed.lines[0].order_discount == eur(0)

    def test_fully_discounted_line_gets_no_share_of_order_discount(self) -> None:
        rules = [rule("FREE", DiscountScope.ITEM, 10_000, "GIFT"), rule("ALL", DiscountScope.ORDER, 1000)]

        quote = build_quote([item("GIFT", 1, 990), item("CHAIR-OAK-L", 1, 4990)], rules, NOW, "EUR")

        gift, chair = quote.lines
        assert (gift.net, gift.order_discount, gift.tax) == (eur(0), eur(0), eur(0))
        assert chair.order_discount == eur(499)

    def test_coupon_discount_applies_only_when_coupon_is_given(self) -> None:
        rules = [rule("WELCOME", DiscountScope.ORDER, 1000, coupon_code="HELLO-26")]

        with_coupon = build_quote([item("CHAIR-OAK-L", 1, 4990)], rules, NOW, "EUR", "HELLO-26")
        without = build_quote([item("CHAIR-OAK-L", 1, 4990)], rules, NOW, "EUR")

        assert with_coupon.discount_total == eur(499)
        assert without.discount_total == eur(0)

    def test_coupon_line_discount_applies_only_when_coupon_is_given(self) -> None:
        rules = [rule("SIT", DiscountScope.CATEGORY, 2000, "CHAIRS", coupon_code="SIT-26")]
        lines = [item("CHAIR-OAK-L", 3, 4990), item("LAMP-BRASS", 2, 1290, LIGHT)]

        with_coupon = build_quote(lines, rules, NOW, "EUR", "SIT-26")
        without = build_quote(lines, rules, NOW, "EUR")

        assert [line.line_discounts for line in with_coupon.lines] == [(AppliedDiscount("SIT", eur(2994)),), ()]
        assert without.discount_total == eur(0)

    def test_fixed_line_discount_counts_once_per_unit_and_never_exceeds_the_line(self) -> None:
        rules = [fixed_item_rule("OAK-OFF", "CHAIR-OAK-L", 350), fixed_item_rule("LAMP-OFF", "LAMP-BRASS", 1500)]

        quote = build_quote([item("CHAIR-OAK-L", 3, 4990), item("LAMP-BRASS", 2, 1290, LIGHT, 700)], rules, NOW, "EUR")

        oak, lamp = quote.lines
        assert oak.line_discounts == (AppliedDiscount("OAK-OFF", eur(1050)),)
        assert (oak.net, oak.tax) == (eur(13920), eur(2645))
        assert lamp.line_discounts == (AppliedDiscount("LAMP-OFF", eur(2580)),)
        assert (lamp.net, lamp.tax) == (eur(0), eur(0))


line_inputs = st.lists(
    st.tuples(st.integers(1, 40), st.integers(0, 10**6), st.sampled_from([0, 700, 1900]), st.booleans()),
    min_size=1,
    max_size=8,
)


class TestInvariants:
    @given(
        specs=line_inputs,
        line_bp=st.integers(1, 10_000),
        order_bp=st.integers(1, 10_000),
        order_fixed=st.integers(1, 10**6),
    )
    def test_quote_totals_are_consistent_and_order_shares_add_up(
        self, specs: list[tuple[int, int, int, bool]], line_bp: int, order_bp: int, order_fixed: int
    ) -> None:
        inputs = [
            item(f"SKU-{i}", quantity, unit, path=CHAIRS if in_chairs else LIGHT, rate_bp=rate)
            for i, (quantity, unit, rate, in_chairs) in enumerate(specs)
        ]
        rules = [
            rule("CHAIRS", DiscountScope.CATEGORY, line_bp, "CHAIRS"),
            rule("ALL", DiscountScope.ORDER, order_bp),
            DiscountRule(
                code="TENNER",
                name="Tenner",
                scope=DiscountScope.ORDER,
                kind=DiscountKind.FIXED_AMOUNT,
                period=ALWAYS,
                amount=eur(order_fixed),
            ),
        ]

        quote = build_quote(inputs, rules, NOW, "EUR")

        assert quote.subtotal - quote.discount_total == quote.net_total
        assert quote.net_total + quote.tax_total == quote.gross_total
        order_total = sum(discount.amount.cents for discount in quote.order_discounts)
        assert sum(line.order_discount.cents for line in quote.lines) == order_total
        for line in quote.lines:
            assert line.net.cents >= 0
            assert line.tax == tax_on(line.net, line.tax_rate_bp)
        assert sum(s.tax.cents for s in quote.taxes()) == quote.tax_total.cents
        assert sum(s.net.cents for s in quote.taxes()) == quote.net_total.cents

    @given(specs=line_inputs, order_bp=st.integers(1, 10_000))
    def test_order_discount_share_of_each_line_is_within_one_cent_of_its_exact_share(
        self, specs: list[tuple[int, int, int, bool]], order_bp: int
    ) -> None:
        inputs = [item(f"SKU-{i}", quantity, unit) for i, (quantity, unit, _, _) in enumerate(specs)]

        quote = build_quote(inputs, [rule("ALL", DiscountScope.ORDER, order_bp)], NOW, "EUR")

        order_total = sum(discount.amount.cents for discount in quote.order_discounts)
        weight_total = quote.subtotal.cents
        for line in quote.lines:
            exact = Fraction(order_total * line.subtotal.cents, weight_total) if weight_total else Fraction(0)
            assert abs(line.order_discount.cents - exact) < 1
