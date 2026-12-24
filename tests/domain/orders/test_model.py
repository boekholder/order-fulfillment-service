from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st

from order_fulfillment.domain.common import Money
from order_fulfillment.domain.orders import (
    TRANSITIONS,
    CancellationReason,
    InvalidOrderError,
    InvalidOrderTransitionError,
    Order,
    OrderAction,
    OrderLine,
    OrderStatus,
    allowed_actions,
    next_status,
)
from order_fulfillment.domain.pricing import (
    DiscountKind,
    DiscountRule,
    DiscountScope,
    Period,
    QuoteLineInput,
    build_quote,
)

NOW = datetime(2026, 3, 2, 9, 30, tzinfo=UTC)
LATER = NOW + timedelta(hours=3)

S = OrderStatus
A = OrderAction
EXPECTED_TRANSITIONS: dict[tuple[OrderStatus, OrderAction], OrderStatus] = {
    (S.PLACED, A.PAY): S.PAID,
    (S.PLACED, A.CANCEL): S.CANCELLED,
    (S.PAID, A.SHIP_PARTIALLY): S.PARTIALLY_SHIPPED,
    (S.PAID, A.SHIP): S.SHIPPED,
    (S.PAID, A.CANCEL): S.CANCELLED,
    (S.PARTIALLY_SHIPPED, A.SHIP_PARTIALLY): S.PARTIALLY_SHIPPED,
    (S.PARTIALLY_SHIPPED, A.SHIP): S.SHIPPED,
    (S.PARTIALLY_SHIPPED, A.CANCEL): S.CANCELLED,
    (S.SHIPPED, A.DELIVER): S.DELIVERED,
}
ALL_PAIRS = [(status, action) for status in OrderStatus for action in OrderAction]


def eur(cents: int) -> Money:
    return Money(cents, "EUR")


def oak_line(**changes: Any) -> OrderLine:
    line = OrderLine(1, "CHAIR-OAK-L", 3, eur(4990), eur(1497), eur(500), 1900, eur(2465))
    return replace(line, **changes)


def lamp_line(**changes: Any) -> OrderLine:
    line = OrderLine(2, "LAMP-BRASS", 2, eur(1290), eur(0), eur(120), 700, eur(172))
    return replace(line, **changes)


def placed_order(**changes: Any) -> Order:
    order = Order("ord-000042", S.PLACED, "EUR", "SPRING", (oak_line(), lamp_line()), "res-000017", NOW, NOW)
    return replace(order, **changes)


def apply_action(order: Order, action: OrderAction) -> Order:
    match action:
        case A.PAY:
            return order.mark_paid(LATER)
        case A.SHIP_PARTIALLY:
            return order.record_shipment(completes_order=False, now=LATER)
        case A.SHIP:
            return order.record_shipment(completes_order=True, now=LATER)
        case A.DELIVER:
            return order.mark_delivered(LATER)
        case A.CANCEL:
            return order.cancel(CancellationReason.CUSTOMER_REQUEST, LATER)


def order_in(status: OrderStatus) -> Order:
    reason = CancellationReason.PAYMENT_DECLINED if status is S.CANCELLED else None
    return placed_order(status=status, cancellation_reason=reason)


class TestOrderLine:
    def test_line_amounts_are_derived_from_unit_price_quantity_discounts_and_tax(self) -> None:
        line = oak_line()

        assert (line.subtotal, line.discount, line.net, line.gross) == (eur(14970), eur(1997), eur(12973), eur(15438))

    def test_line_accepts_discount_that_takes_the_whole_subtotal(self) -> None:
        line = oak_line(line_discount=eur(14470), order_discount=eur(500), tax=eur(0))

        assert line.net == eur(0)

    def test_line_raises_invalid_order_error_when_discount_exceeds_subtotal_by_one_cent(self) -> None:
        with pytest.raises(InvalidOrderError, match="below zero"):
            oak_line(line_discount=eur(14471), order_discount=eur(500))

    @pytest.mark.parametrize(
        "changes",
        [
            {"line_no": 0},
            {"sku": "chair-oak"},
            {"quantity": 0},
            {"quantity": True},
            {"tax": Money(2465, "USD")},
            {"order_discount": Money(500, "USD")},
            {"line_discount": eur(-1)},
            {"tax": eur(-1)},
            {"unit_price": eur(-4990)},
        ],
    )
    def test_line_raises_invalid_order_error_when_a_field_is_invalid(self, changes: dict[str, Any]) -> None:
        with pytest.raises(InvalidOrderError):
            oak_line(**changes)


class TestOrderValidation:
    def test_order_totals_add_up_the_lines(self) -> None:
        order = placed_order()

        assert order.subtotal == eur(17550)
        assert order.discount_total == eur(2117)
        assert order.net_total == eur(15433)
        assert order.tax_total == eur(2637)
        assert order.gross_total == eur(18070)

    @pytest.mark.parametrize(
        ("changes", "message"),
        [
            ({"id": " "}, "order id"),
            ({"reservation_id": ""}, "reservation_id"),
            ({"lines": ()}, "at least one line"),
            ({"lines": (lamp_line(line_no=1), oak_line(line_no=3))}, "numbered"),
            ({"lines": (lamp_line(), oak_line())}, "numbered"),
            ({"lines": (oak_line(), oak_line(line_no=2))}, "only once"),
            ({"currency": "USD"}, "not USD"),
            ({"placed_at": datetime(2026, 3, 2, 9, 30)}, "timezone-aware"),
            ({"updated_at": NOW - timedelta(microseconds=1)}, "before placed_at"),
            ({"version": 0}, "version"),
            ({"status": S.CANCELLED}, "cancellation reason"),
            ({"cancellation_reason": CancellationReason.CUSTOMER_REQUEST}, "cancellation reason"),
        ],
    )
    def test_order_raises_invalid_order_error_when_it_is_inconsistent(
        self, changes: dict[str, Any], message: str
    ) -> None:
        with pytest.raises(InvalidOrderError, match=message):
            placed_order(**changes)

    def test_order_accepts_update_at_the_same_instant_it_was_placed(self) -> None:
        assert placed_order(updated_at=NOW).updated_at == NOW


class TestPlace:
    def test_place_freezes_every_quote_line_with_its_discounts_and_tax(self) -> None:
        spring = DiscountRule(
            code="SPRING",
            name="Spring",
            scope=DiscountScope.ORDER,
            kind=DiscountKind.PERCENTAGE,
            period=Period(NOW - timedelta(days=30)),
            percent_bp=1000,
            coupon_code="SPRING",
        )
        quote = build_quote(
            [
                QuoteLineInput("CHAIR-OAK-L", 3, eur(4990), ("HOME", "FURNITURE", "CHAIRS"), 1900),
                QuoteLineInput("LAMP-BRASS", 2, eur(1290), ("HOME", "LIGHT"), 700),
            ],
            [spring],
            NOW,
            "EUR",
            "SPRING",
        )

        order = Order.place("ord-000042", quote, "res-000017", LATER)

        assert order.lines == (
            OrderLine(1, "CHAIR-OAK-L", 3, eur(4990), eur(0), eur(1497), 1900, eur(2560)),
            OrderLine(2, "LAMP-BRASS", 2, eur(1290), eur(0), eur(258), 700, eur(163)),
        )
        assert (order.id, order.status, order.currency, order.coupon_code, order.reservation_id) == (
            "ord-000042",
            S.PLACED,
            "EUR",
            "SPRING",
            "res-000017",
        )
        assert (order.placed_at, order.updated_at, order.version, order.cancellation_reason) == (LATER, LATER, 1, None)
        assert (order.net_total, order.tax_total, order.gross_total) == (eur(15795), eur(2723), eur(18518))

    @given(
        specs=st.lists(
            st.tuples(st.integers(1, 50), st.integers(0, 100_000), st.sampled_from([0, 700, 1900, 2500])),
            min_size=1,
            max_size=6,
        ),
        order_bp=st.integers(0, 10_000),
    )
    def test_place_keeps_every_total_of_the_quote(self, specs: list[tuple[int, int, int]], order_bp: int) -> None:
        rules = (
            [
                DiscountRule(
                    code="ALL",
                    name="All",
                    scope=DiscountScope.ORDER,
                    kind=DiscountKind.PERCENTAGE,
                    period=Period(NOW - timedelta(days=1)),
                    percent_bp=order_bp,
                )
            ]
            if order_bp
            else []
        )
        inputs = [
            QuoteLineInput(f"SKU-{index}", quantity, eur(cents), ("HOME",), rate)
            for index, (quantity, cents, rate) in enumerate(specs)
        ]
        quote = build_quote(inputs, rules, NOW, "EUR")

        order = Order.place("ord-000001", quote, "res-000001", NOW)

        assert order.subtotal == quote.subtotal
        assert order.discount_total == quote.discount_total
        assert order.net_total == quote.net_total
        assert order.tax_total == quote.tax_total
        assert order.gross_total == quote.gross_total
        assert order.gross_total == order.subtotal - order.discount_total + order.tax_total
        assert [line.sku for line in order.lines] == [f"SKU-{index}" for index in range(len(specs))]


class TestTransitionTable:
    @pytest.mark.parametrize(("status", "action"), ALL_PAIRS)
    def test_next_status_follows_the_order_life_cycle_for_every_status_and_action(
        self, status: OrderStatus, action: OrderAction
    ) -> None:
        assert next_status(status, action) == EXPECTED_TRANSITIONS.get((status, action))

    def test_transition_table_contains_exactly_the_allowed_transitions(self) -> None:
        assert dict(TRANSITIONS) == EXPECTED_TRANSITIONS

    @pytest.mark.parametrize(
        ("status", "actions"),
        [
            (S.PLACED, [A.PAY, A.CANCEL]),
            (S.PAID, [A.SHIP_PARTIALLY, A.SHIP, A.CANCEL]),
            (S.PARTIALLY_SHIPPED, [A.SHIP_PARTIALLY, A.SHIP, A.CANCEL]),
            (S.SHIPPED, [A.DELIVER]),
            (S.DELIVERED, []),
            (S.CANCELLED, []),
        ],
    )
    def test_allowed_actions_lists_the_actions_of_the_status_in_declaration_order(
        self, status: OrderStatus, actions: list[OrderAction]
    ) -> None:
        assert allowed_actions(status) == actions
        assert order_in(status).allowed_actions() == actions


class TestTransitions:
    def test_mark_paid_moves_placed_order_to_paid_and_counts_the_change(self) -> None:
        order = placed_order()

        paid = order.mark_paid(LATER)

        assert (paid.status, paid.version, paid.updated_at, paid.placed_at) == (S.PAID, 2, LATER, NOW)
        assert paid.lines == order.lines
        assert order.status is S.PLACED

    def test_record_shipment_moves_paid_order_to_partially_shipped_when_items_remain(self) -> None:
        shipped = order_in(S.PAID).record_shipment(completes_order=False, now=LATER)

        assert shipped.status is S.PARTIALLY_SHIPPED

    def test_record_shipment_moves_paid_order_to_shipped_when_shipment_completes_it(self) -> None:
        shipped = order_in(S.PAID).record_shipment(completes_order=True, now=LATER)

        assert shipped.status is S.SHIPPED

    def test_record_shipment_keeps_partially_shipped_order_there_and_counts_another_change(self) -> None:
        order = placed_order(status=S.PARTIALLY_SHIPPED, version=3)

        shipped = order.record_shipment(completes_order=False, now=LATER)

        assert (shipped.status, shipped.version) == (S.PARTIALLY_SHIPPED, 4)

    def test_mark_delivered_moves_shipped_order_to_delivered(self) -> None:
        assert order_in(S.SHIPPED).mark_delivered(LATER).status is S.DELIVERED

    @pytest.mark.parametrize("status", [S.PLACED, S.PAID, S.PARTIALLY_SHIPPED])
    def test_cancel_moves_order_to_cancelled_and_records_the_reason(self, status: OrderStatus) -> None:
        cancelled = order_in(status).cancel(CancellationReason.RESERVATION_EXPIRED, LATER)

        assert (cancelled.status, cancelled.cancellation_reason, cancelled.updated_at) == (
            S.CANCELLED,
            CancellationReason.RESERVATION_EXPIRED,
            LATER,
        )

    @pytest.mark.parametrize("status", [S.SHIPPED, S.DELIVERED, S.CANCELLED])
    def test_cancel_is_rejected_when_order_has_already_shipped_or_ended(self, status: OrderStatus) -> None:
        order = order_in(status)

        with pytest.raises(InvalidOrderTransitionError) as raised:
            order.cancel(CancellationReason.CUSTOMER_REQUEST, LATER)

        assert (raised.value.order_id, raised.value.status, raised.value.action) == (
            "ord-000042",
            status.value,
            "CANCEL",
        )

    @pytest.mark.parametrize("status", [S.PAID, S.PARTIALLY_SHIPPED, S.SHIPPED, S.DELIVERED, S.CANCELLED])
    def test_mark_paid_is_rejected_when_order_is_no_longer_placed(self, status: OrderStatus) -> None:
        with pytest.raises(InvalidOrderTransitionError, match="cannot pay"):
            order_in(status).mark_paid(LATER)

    @pytest.mark.parametrize("completes_order", [True, False])
    def test_record_shipment_is_rejected_when_order_is_not_paid(self, completes_order: bool) -> None:
        with pytest.raises(InvalidOrderTransitionError):
            placed_order().record_shipment(completes_order, LATER)

    def test_mark_delivered_is_rejected_when_order_is_only_partially_shipped(self) -> None:
        with pytest.raises(InvalidOrderTransitionError):
            order_in(S.PARTIALLY_SHIPPED).mark_delivered(LATER)

    @given(actions=st.lists(st.sampled_from(list(OrderAction)), max_size=12))
    def test_any_action_sequence_follows_the_table_and_counts_only_successful_steps(
        self, actions: list[OrderAction]
    ) -> None:
        order = placed_order()
        status = S.PLACED
        applied = 0
        for action in actions:
            expected = EXPECTED_TRANSITIONS.get((status, action))
            if expected is None:
                with pytest.raises(InvalidOrderTransitionError):
                    apply_action(order, action)
                continue
            order = apply_action(order, action)
            status = expected
            applied += 1
            assert order.status is status
        assert order.version == 1 + applied
        assert (order.cancellation_reason is not None) == (order.status is S.CANCELLED)
