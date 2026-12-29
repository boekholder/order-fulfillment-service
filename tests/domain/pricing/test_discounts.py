from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st

from order_fulfillment.domain.common import Money
from order_fulfillment.domain.pricing import (
    AppliedDiscount,
    DiscountKind,
    DiscountRule,
    DiscountScope,
    InvalidDiscountError,
    LineContext,
    Period,
    best_combination,
    line_discounts,
    order_discounts,
)

NOW = datetime(2026, 3, 2, 9, 30, tzinfo=UTC)
ALWAYS = Period(datetime(2026, 1, 1, tzinfo=UTC))
TICK = timedelta(microseconds=1)
CHAIR_PATH = ("HOME", "FURNITURE", "CHAIRS")


def eur(cents: int) -> Money:
    return Money(cents, "EUR")


def pct(code: str, percent_bp: int, **overrides: Any) -> DiscountRule:
    fields: dict[str, Any] = {"scope": DiscountScope.ITEM, "target": "CHAIR-OAK-L", "period": ALWAYS}
    fields.update(overrides)
    return DiscountRule(code=code, name=code.title(), kind=DiscountKind.PERCENTAGE, percent_bp=percent_bp, **fields)


def off(code: str, amount: Money, **overrides: Any) -> DiscountRule:
    fields: dict[str, Any] = {"scope": DiscountScope.ITEM, "target": "CHAIR-OAK-L", "period": ALWAYS}
    fields.update(overrides)
    return DiscountRule(code=code, name=code.title(), kind=DiscountKind.FIXED_AMOUNT, amount=amount, **fields)


def order_pct(code: str, percent_bp: int, **overrides: Any) -> DiscountRule:
    return pct(code, percent_bp, scope=DiscountScope.ORDER, target=None, **overrides)


def line(
    sku: str = "CHAIR-OAK-L", quantity: int = 3, unit_cents: int = 4990, path: tuple[str, ...] = CHAIR_PATH
) -> LineContext:
    return LineContext(sku, quantity, path, eur(unit_cents * quantity))


def applied(*pairs: tuple[str, int]) -> list[AppliedDiscount]:
    return [AppliedDiscount(code, eur(cents)) for code, cents in pairs]


class TestValidation:
    @pytest.mark.parametrize(
        "overrides",
        [
            {"code": "spring"},
            {"name": " "},
            {"scope": DiscountScope.ORDER, "target": "CHAIR-OAK-L"},
            {"scope": DiscountScope.ORDER, "target": None, "min_quantity": 2},
            {"target": None},
            {"target": "chair-oak-l"},
            {"scope": DiscountScope.CATEGORY, "target": "chairs"},
            {"scope": DiscountScope.CATEGORY, "target": "CHAIRS", "min_subtotal": Money(5000, "EUR")},
            {"percent_bp": 0},
            {"percent_bp": 10_001},
            {"percent_bp": None},
            {"amount": Money(500, "EUR")},
            {"priority": -1},
            {"min_quantity": 0},
            {"coupon_code": "save-10"},
        ],
    )
    def test_percentage_rule_raises_invalid_discount_when_a_field_is_invalid(self, overrides: dict[str, Any]) -> None:
        fields: dict[str, Any] = {
            "code": "SPRING",
            "name": "Spring",
            "scope": DiscountScope.ITEM,
            "kind": DiscountKind.PERCENTAGE,
            "period": ALWAYS,
            "target": "CHAIR-OAK-L",
            "percent_bp": 1000,
        }
        fields.update(overrides)

        with pytest.raises(InvalidDiscountError):
            DiscountRule(**fields)

    @pytest.mark.parametrize(
        "overrides",
        [
            {"amount": None},
            {"amount": Money(0, "EUR")},
            {"percent_bp": 500},
            {"scope": DiscountScope.ORDER, "target": None, "min_subtotal": Money(0, "EUR")},
            {"scope": DiscountScope.ORDER, "target": None, "min_subtotal": Money(5000, "USD")},
        ],
    )
    def test_fixed_amount_rule_raises_invalid_discount_when_amount_settings_are_invalid(
        self, overrides: dict[str, Any]
    ) -> None:
        fields: dict[str, Any] = {
            "code": "SPRING",
            "name": "Spring",
            "scope": DiscountScope.ITEM,
            "kind": DiscountKind.FIXED_AMOUNT,
            "period": ALWAYS,
            "target": "CHAIR-OAK-L",
            "amount": Money(500, "EUR"),
        }
        fields.update(overrides)

        with pytest.raises(InvalidDiscountError):
            DiscountRule(**fields)

    def test_percentage_rule_accepts_one_hundred_percent(self) -> None:
        assert pct("FREE", 10_000).percent_bp == 10_000

    def test_order_rule_accepts_a_minimum_subtotal_of_a_single_cent(self) -> None:
        assert order_pct("BIG", 500, min_subtotal=eur(1)).min_subtotal == eur(1)

    def test_currency_comes_from_amount_or_minimum_subtotal_and_is_none_for_plain_percentages(self) -> None:
        assert off("FIVE", Money(500, "CHF")).currency == "CHF"
        assert order_pct("BIG", 500, min_subtotal=Money(20000, "USD")).currency == "USD"
        assert pct("TEN", 1000).currency is None


class TestApplicability:
    def test_item_rule_applies_only_to_its_target_sku(self) -> None:
        rule = pct("OAK", 1000)

        assert rule.applies_to_line(line("CHAIR-OAK-L"), NOW, None)
        assert not rule.applies_to_line(line("CHAIR-ASH-M"), NOW, None)

    def test_category_rule_applies_to_items_in_category_and_its_subcategories_only(self) -> None:
        rule = pct("FURN", 1000, scope=DiscountScope.CATEGORY, target="FURNITURE")

        assert rule.applies_to_line(line(path=("HOME", "FURNITURE", "CHAIRS")), NOW, None)
        assert rule.applies_to_line(line(path=("HOME", "FURNITURE")), NOW, None)
        assert not rule.applies_to_line(line("LAMP-BRASS", path=("HOME", "LIGHT")), NOW, None)
        assert not rule.applies_to_line(line(path=("HOME",)), NOW, None)

    def test_line_rule_applies_when_quantity_reaches_minimum_but_not_one_below(self) -> None:
        rule = pct("BULK", 1500, min_quantity=4)

        assert rule.applies_to_line(line(quantity=4), NOW, None)
        assert rule.applies_to_line(line(quantity=5), NOW, None)
        assert not rule.applies_to_line(line(quantity=3), NOW, None)

    def test_rule_applies_from_start_of_period_until_just_before_its_end(self) -> None:
        rule = pct("WEEK", 1000, period=Period(NOW, NOW + timedelta(days=7)))

        assert rule.applies_to_line(line(), NOW, None)
        assert not rule.applies_to_line(line(), NOW - TICK, None)
        assert rule.applies_to_line(line(), NOW + timedelta(days=7) - TICK, None)
        assert not rule.applies_to_line(line(), NOW + timedelta(days=7), None)

    def test_fixed_amount_rule_applies_only_to_lines_in_its_currency(self) -> None:
        rule = off("FIVE", eur(500))
        usd_line = LineContext("CHAIR-OAK-L", 3, CHAIR_PATH, Money(16200, "USD"))

        assert rule.applies_to_line(line(), NOW, None)
        assert not rule.applies_to_line(usd_line, NOW, None)

    def test_percentage_rule_applies_in_any_currency(self) -> None:
        usd_line = LineContext("CHAIR-OAK-L", 3, CHAIR_PATH, Money(16200, "USD"))

        assert pct("TEN", 1000).applies_to_line(usd_line, NOW, None)

    def test_coupon_rule_applies_only_when_its_coupon_is_given(self) -> None:
        rule = pct("WELCOME", 1000, coupon_code="HELLO-26")

        assert rule.applies_to_line(line(), NOW, "HELLO-26")
        assert not rule.applies_to_line(line(), NOW, None)
        assert not rule.applies_to_line(line(), NOW, "OTHER-26")

    def test_rule_without_coupon_applies_whether_or_not_a_coupon_is_given(self) -> None:
        rule = pct("TEN", 1000)

        assert rule.applies_to_line(line(), NOW, "HELLO-26")
        assert rule.applies_to_line(line(), NOW, None)

    def test_order_rule_never_applies_to_lines_and_line_rule_never_to_order(self) -> None:
        assert not order_pct("ALL", 500).applies_to_line(line(), NOW, None)
        assert not pct("OAK", 1000).applies_to_order(eur(50000), NOW, None)

    def test_order_rule_applies_when_subtotal_reaches_minimum_but_not_one_cent_below(self) -> None:
        rule = order_pct("BIG", 500, min_subtotal=eur(20000))

        assert rule.applies_to_order(eur(20000), NOW, None)
        assert not rule.applies_to_order(eur(19999), NOW, None)

    def test_order_rule_with_minimum_subtotal_applies_only_in_that_currency(self) -> None:
        rule = order_pct("BIG", 500, min_subtotal=eur(20000))

        assert not rule.applies_to_order(Money(90000, "USD"), NOW, None)

    def test_order_rule_respects_period_and_coupon(self) -> None:
        rule = order_pct("SPRING", 500, coupon_code="SPRING-26", period=Period(NOW, NOW + timedelta(days=1)))

        assert rule.applies_to_order(eur(10000), NOW, "SPRING-26")
        assert not rule.applies_to_order(eur(10000), NOW, None)
        assert not rule.applies_to_order(eur(10000), NOW - TICK, "SPRING-26")


class TestDiscountOn:
    @pytest.mark.parametrize(("remaining", "expected"), [(1264, 126), (1265, 127), (1266, 127)])
    def test_percentage_discount_rounds_half_up(self, remaining: int, expected: int) -> None:
        assert pct("TEN", 1000).discount_on(eur(remaining), 1) == eur(expected)

    def test_fixed_amount_counts_once_per_unit_on_a_line(self) -> None:
        assert off("FIVE", eur(150)).discount_on(eur(14970), 3) == eur(450)

    def test_fixed_amount_is_capped_at_remaining_amount(self) -> None:
        assert off("BIG", eur(2000)).discount_on(eur(4500), 3) == eur(4500)

    def test_fixed_amount_on_order_counts_once_whatever_the_quantity(self) -> None:
        rule = off("TENNER", eur(1000), scope=DiscountScope.ORDER, target=None)

        assert rule.discount_on(eur(14970), 3) == eur(1000)


class TestBestCombination:
    def test_stacked_percentages_apply_to_what_previous_rules_left(self) -> None:
        rules = [pct("TEN", 1000, priority=1), pct("FIVE", 500, priority=2)]

        assert best_combination(rules, eur(10000), 1) == applied(("TEN", 1000), ("FIVE", 450))

    def test_stack_applies_rules_in_priority_order_regardless_of_input_order(self) -> None:
        rules = [pct("TEN", 1000, priority=2), off("FIXED", eur(500), priority=1)]

        assert best_combination(rules, eur(10000), 1) == applied(("FIXED", 500), ("TEN", 950))

    def test_stack_orders_rules_with_equal_priority_by_code(self) -> None:
        rules = [pct("ZED", 1000, priority=1), off("ALPHA", eur(500), priority=1)]

        assert best_combination(rules, eur(10000), 1) == applied(("ALPHA", 500), ("ZED", 950))

    def test_exclusive_rule_alone_wins_when_it_takes_more_than_the_stack(self) -> None:
        rules = [pct("TEN", 1000), pct("FIVE", 500, priority=1), pct("VIP", 2000, exclusive=True, priority=9)]

        assert best_combination(rules, eur(10000), 1) == applied(("VIP", 2000))

    def test_stack_wins_when_it_takes_more_than_any_exclusive_rule(self) -> None:
        rules = [pct("TEN", 1000), pct("FIVE", 500, priority=1), pct("VIP", 1200, exclusive=True)]

        assert best_combination(rules, eur(10000), 1) == applied(("TEN", 1000), ("FIVE", 450))

    def test_stack_wins_over_exclusive_rule_when_both_take_the_same(self) -> None:
        rules = [off("VIP", eur(1000), exclusive=True), pct("TEN", 1000, priority=5)]

        assert best_combination(rules, eur(10000), 1) == applied(("TEN", 1000))

    def test_best_exclusive_rule_wins_when_there_is_no_stack(self) -> None:
        rules = [pct("SMALL", 500, exclusive=True), pct("LARGE", 1500, exclusive=True, priority=3)]

        assert best_combination(rules, eur(10000), 1) == applied(("LARGE", 1500))

    def test_earlier_exclusive_rule_wins_when_exclusive_rules_take_the_same(self) -> None:
        rules = [
            off("LATE", eur(800), exclusive=True, priority=2),
            pct("EARLY", 800, exclusive=True, priority=1),
            off("ALSO-EARLY", eur(800), exclusive=True, priority=1),
        ]

        assert best_combination(rules, eur(10000), 1) == applied(("ALSO-EARLY", 800))

    def test_rules_that_take_nothing_off_are_left_out(self) -> None:
        rules = [pct("FREE", 10_000, priority=1), off("FIVE", eur(500), priority=2)]

        assert best_combination(rules, eur(4990), 1) == applied(("FREE", 4990))

    def test_best_combination_returns_nothing_when_no_rules_apply(self) -> None:
        assert best_combination([], eur(10000), 1) == []

    @given(
        base=st.integers(0, 10**8),
        quantity=st.integers(1, 50),
        specs=st.lists(
            st.tuples(st.booleans(), st.integers(1, 10_000), st.integers(0, 5), st.booleans(), st.integers(1, 10**6)),
            max_size=6,
        ),
    )
    def test_best_combination_never_exceeds_base_and_beats_every_single_candidate(
        self, base: int, quantity: int, specs: list[tuple[bool, int, int, bool, int]]
    ) -> None:
        rules = [
            pct(f"R{i}", value, priority=priority, exclusive=exclusive)
            if is_pct
            else off(f"R{i}", eur(cents), priority=priority, exclusive=exclusive)
            for i, (is_pct, value, priority, exclusive, cents) in enumerate(specs)
        ]

        result = best_combination(rules, eur(base), quantity)
        total = sum(discount.amount.cents for discount in result)

        assert 0 <= total <= base
        assert all(discount.amount.cents > 0 for discount in result)
        for rule in rules:
            if rule.exclusive:
                assert total >= rule.discount_on(eur(base), quantity).cents


class TestLineAndOrderDiscounts:
    def test_line_discounts_ignore_rules_that_do_not_apply_to_the_line(self) -> None:
        rules = [
            pct("ASH", 9000, target="CHAIR-ASH-M", exclusive=True),
            pct("CHAIRS", 1000, scope=DiscountScope.CATEGORY, target="CHAIRS"),
            pct("LATER", 5000, period=Period(NOW + TICK)),
        ]

        assert line_discounts(rules, line(quantity=3), NOW, None) == applied(("CHAIRS", 1497))

    def test_order_discounts_use_only_order_rules_that_apply(self) -> None:
        rules = [
            order_pct("ALL", 500),
            order_pct("BIG", 1000, min_subtotal=eur(50000), exclusive=True),
            pct("OAK", 2000),
        ]

        assert order_discounts(rules, eur(14970), NOW, None) == applied(("ALL", 749))
        assert order_discounts(rules, eur(50000), NOW, None) == applied(("BIG", 5000))
