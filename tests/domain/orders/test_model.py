from dataclasses import replace
from datetime import UTC, datetime, timedelta
from fractions import Fraction
from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st

from order_fulfillment.domain.common import Money
from order_fulfillment.domain.orders import (
    CancellationReason,
    InvalidOrderError,
    InvalidOrderTransitionError,
    LinePart,
    Order,
    OrderAction,
    OrderLine,
    OrderStatus,
    ShipmentExceedsOrderError,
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
    line = OrderLine(
        1, "CHAIR-OAK-L", 3, eur(4990), eur(1497), eur(500), 1900, eur(2465), (LinePart("CHAIR-OAK-L", 3),)
    )
    return replace(line, **changes)


def lamp_line(**changes: Any) -> OrderLine:
    line = OrderLine(2, "LAMP-BRASS", 2, eur(1290), eur(0), eur(120), 700, eur(172), (LinePart("LAMP-BRASS", 2),))
    return replace(line, **changes)


def placed_order(**changes: Any) -> Order:
    order = Order("ord-000042", S.PLACED, "EUR", "SPRING", (oak_line(), lamp_line()), "res-000017", "DE-EAST", NOW, NOW)
    return replace(order, **changes)


ALL_ITEMS = {"CHAIR-OAK-L": 3, "LAMP-BRASS": 2}


def outstanding(order: Order) -> dict[str, int]:
    units: dict[str, int] = {}
    for line in order.lines:
        for part in line.parts:
            if part.unshipped:
                units[part.sku] = units.get(part.sku, 0) + part.unshipped
    return units


def apply_action(order: Order, action: OrderAction) -> Order:
    """SHIP_PARTIALLY ships a single unit and SHIP everything still outstanding."""
    match action:
        case A.PAY:
            return order.mark_paid(LATER)
        case A.SHIP_PARTIALLY:
            first = min(outstanding(order), default="LAMP-BRASS")
            return order.record_shipment({first: 1}, now=LATER)
        case A.SHIP:
            return order.record_shipment(outstanding(order), now=LATER)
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


class TestOrderInvariants:
    def test_order_totals_add_up_the_lines(self) -> None:
        order = placed_order()

        assert order.subtotal == eur(17550)
        assert order.discount_total == eur(2117)
        assert order.net_total == eur(15433)
        assert order.tax_total == eur(2637)
        assert order.gross_total == eur(18070)

    def test_order_raises_invalid_order_error_when_it_has_no_lines(self) -> None:
        with pytest.raises(InvalidOrderError, match="at least one line"):
            placed_order(lines=())

    def test_order_raises_invalid_order_error_when_cancelled_without_reason(self) -> None:
        with pytest.raises(InvalidOrderError, match="cancellation reason"):
            placed_order(status=S.CANCELLED)

    @pytest.mark.parametrize("status", [S.PLACED, S.PAID, S.SHIPPED])
    def test_order_raises_invalid_order_error_when_reason_is_given_but_order_is_not_cancelled(
        self, status: OrderStatus
    ) -> None:
        with pytest.raises(InvalidOrderError, match="cancellation reason"):
            placed_order(status=status, cancellation_reason=CancellationReason.CUSTOMER_REQUEST)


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

        contents = {"CHAIR-OAK-L": {"CHAIR-OAK-L": 1}, "LAMP-BRASS": {"LAMP-BRASS": 1}}

        order = Order.place("ord-000042", quote, contents, "res-000017", "DE-SOUTH", LATER)

        assert order.lines == (
            OrderLine(
                1, "CHAIR-OAK-L", 3, eur(4990), eur(0), eur(1497), 1900, eur(2560), (LinePart("CHAIR-OAK-L", 3),)
            ),
            OrderLine(2, "LAMP-BRASS", 2, eur(1290), eur(0), eur(258), 700, eur(163), (LinePart("LAMP-BRASS", 2),)),
        )
        assert (order.id, order.status, order.currency, order.coupon_code, order.reservation_id) == (
            "ord-000042",
            S.PLACED,
            "EUR",
            "SPRING",
            "res-000017",
        )
        assert order.destination == "DE-SOUTH"
        assert (order.placed_at, order.updated_at, order.version, order.cancellation_reason) == (LATER, LATER, 1, None)
        assert (order.net_total, order.tax_total, order.gross_total) == (eur(15795), eur(2723), eur(18518))

    def test_place_freezes_bundle_contents_as_parts_scaled_by_the_ordered_quantity(self) -> None:
        quote = build_quote([QuoteLineInput("SET-PAIR", 3, eur(9900), ("HOME",), 1900)], [], NOW, "EUR")
        contents = {"SET-PAIR": {"LAMP-BRASS": 1, "CHAIR-OAK-L": 2}}

        order = Order.place("ord-000042", quote, contents, "res-000017", "DE-EAST", LATER)

        assert order.lines[0].parts == (LinePart("CHAIR-OAK-L", 6), LinePart("LAMP-BRASS", 3))
        assert (order.lines[0].units, order.lines[0].shipped_units) == (9, 0)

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
        contents = {line.sku: {line.sku: 1} for line in inputs}

        order = Order.place("ord-000001", quote, contents, "res-000001", "DE-EAST", NOW)

        assert order.subtotal == quote.subtotal
        assert order.discount_total == quote.discount_total
        assert order.net_total == quote.net_total
        assert order.tax_total == quote.tax_total
        assert order.gross_total == quote.gross_total
        assert order.gross_total == order.subtotal - order.discount_total + order.tax_total
        assert [line.sku for line in order.lines] == [f"SKU-{index}" for index in range(len(specs))]


class TestTransitionTable:
    def test_next_status_follows_the_order_life_cycle_for_every_status_and_action(self) -> None:
        actual = {pair: next_status(*pair) for pair in ALL_PAIRS}

        assert actual == {pair: EXPECTED_TRANSITIONS.get(pair) for pair in ALL_PAIRS}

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

    def test_record_shipment_moves_paid_order_to_partially_shipped_when_units_remain(self) -> None:
        shipped = order_in(S.PAID).record_shipment({"CHAIR-OAK-L": 3, "LAMP-BRASS": 1}, now=LATER)

        assert (shipped.status, shipped.version, shipped.updated_at) == (S.PARTIALLY_SHIPPED, 2, LATER)
        assert [line.parts for line in shipped.lines] == [
            (LinePart("CHAIR-OAK-L", 3, 3),),
            (LinePart("LAMP-BRASS", 2, 1),),
        ]

    def test_record_shipment_moves_paid_order_to_shipped_when_shipment_holds_every_unit(self) -> None:
        shipped = order_in(S.PAID).record_shipment(ALL_ITEMS, now=LATER)

        assert shipped.status is S.SHIPPED
        assert [line.shipped_units for line in shipped.lines] == [3, 2]

    def test_record_shipment_keeps_partially_shipped_order_there_and_counts_another_change(self) -> None:
        order = order_in(S.PAID).record_shipment({"LAMP-BRASS": 2}, NOW)

        shipped = order.record_shipment({"CHAIR-OAK-L": 2}, now=LATER)

        assert (shipped.status, shipped.version) == (S.PARTIALLY_SHIPPED, 3)
        assert [line.shipped_units for line in shipped.lines] == [2, 2]

    def test_record_shipment_completes_partially_shipped_order_with_the_last_units(self) -> None:
        order = order_in(S.PAID).record_shipment({"LAMP-BRASS": 2}, NOW)

        shipped = order.record_shipment({"CHAIR-OAK-L": 3}, now=LATER)

        assert shipped.status is S.SHIPPED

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

    @pytest.mark.parametrize("items", [ALL_ITEMS, {"LAMP-BRASS": 1}])
    def test_record_shipment_is_rejected_when_order_is_not_paid(self, items: dict[str, int]) -> None:
        with pytest.raises(InvalidOrderTransitionError, match="cannot ship"):
            placed_order().record_shipment(items, LATER)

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
            if action is A.SHIP_PARTIALLY and sum(outstanding(order).values()) == 1:
                continue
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


def mixed_order() -> Order:
    """Line 1: 2 SET-PAIR (4 CHAIR-OAK-L, 2 LAMP-BRASS), gross 1000.00; line 2: 3 LAMP-BRASS, gross 10.00."""
    bundle = OrderLine(
        1,
        "SET-PAIR",
        2,
        eur(50000),
        eur(0),
        eur(0),
        0,
        eur(0),
        (LinePart("CHAIR-OAK-L", 4), LinePart("LAMP-BRASS", 2)),
    )
    lamps = OrderLine(2, "LAMP-BRASS", 3, eur(1000), eur(2000), eur(0), 0, eur(0), (LinePart("LAMP-BRASS", 3),))
    return placed_order(status=S.PAID, lines=(bundle, lamps))


class TestShipmentRecording:
    def test_record_shipment_fills_lines_sharing_a_variant_in_line_order(self) -> None:
        shipped = mixed_order().record_shipment({"LAMP-BRASS": 4}, LATER)

        assert [line.parts for line in shipped.lines] == [
            (LinePart("CHAIR-OAK-L", 4, 0), LinePart("LAMP-BRASS", 2, 2)),
            (LinePart("LAMP-BRASS", 3, 2),),
        ]
        assert shipped.status is S.PARTIALLY_SHIPPED

    def test_record_shipment_continues_after_the_units_shipped_before(self) -> None:
        order = mixed_order().record_shipment({"LAMP-BRASS": 3}, NOW)

        shipped = order.record_shipment({"LAMP-BRASS": 2, "CHAIR-OAK-L": 4}, LATER)

        assert [line.shipped_units for line in shipped.lines] == [6, 3]
        assert shipped.status is S.SHIPPED

    def test_record_shipment_keeps_prices_and_everything_but_the_shipped_counts(self) -> None:
        order = mixed_order()

        shipped = order.record_shipment({"CHAIR-OAK-L": 1}, LATER)

        assert [(line.sku, line.gross, line.units) for line in shipped.lines] == [
            (line.sku, line.gross, line.units) for line in order.lines
        ]
        assert order.lines[0].shipped_units == 0

    def test_record_shipment_raises_exceeds_order_when_more_units_are_shipped_than_outstanding(self) -> None:
        order = mixed_order().record_shipment({"LAMP-BRASS": 4}, NOW)

        with pytest.raises(ShipmentExceedsOrderError) as raised:
            order.record_shipment({"LAMP-BRASS": 2}, LATER)

        error = raised.value
        assert (error.order_id, error.sku, error.shipped, error.outstanding) == ("ord-000042", "LAMP-BRASS", 2, 1)

    def test_record_shipment_raises_exceeds_order_when_variant_is_not_part_of_the_order(self) -> None:
        with pytest.raises(ShipmentExceedsOrderError) as raised:
            mixed_order().record_shipment({"CHAIR-ASH-M": 1}, LATER)

        assert (raised.value.sku, raised.value.outstanding) == ("CHAIR-ASH-M", 0)

    def test_record_shipment_is_rejected_when_order_has_shipped_everything_already(self) -> None:
        order = order_in(S.PAID).record_shipment(ALL_ITEMS, NOW)

        with pytest.raises(InvalidOrderTransitionError, match="cannot ship"):
            order.record_shipment({"LAMP-BRASS": 1}, LATER)


class TestUnshippedValue:
    def test_unshipped_value_is_the_whole_gross_amount_before_anything_shipped(self) -> None:
        order = mixed_order()

        assert [line.unshipped_value for line in order.lines] == [eur(100000), eur(1000)]
        assert order.unshipped_value_total == order.gross_total

    def test_unshipped_value_counts_every_unit_of_a_bundle_line_the_same(self) -> None:
        order = mixed_order().record_shipment({"CHAIR-OAK-L": 4}, LATER)

        assert order.lines[0].unshipped_value == eur(33333)

    def test_unshipped_value_gives_the_leftover_cent_to_the_larger_remainder(self) -> None:
        order = mixed_order().record_shipment({"LAMP-BRASS": 3}, LATER)

        assert [line.unshipped_value for line in order.lines] == [eur(66667), eur(667)]

    def test_unshipped_value_leaves_the_tied_cent_with_the_shipped_units_when_gross_splits_between_two_cents(
        self,
    ) -> None:
        lamps = OrderLine(1, "LAMP-BRASS", 2, eur(263), eur(0), eur(0), 700, eur(37), (LinePart("LAMP-BRASS", 2),))
        order = placed_order(status=S.PAID, lines=(lamps,)).record_shipment({"LAMP-BRASS": 1}, LATER)

        assert order.lines[0].gross == eur(563)
        assert order.lines[0].unshipped_value == eur(281)

    def test_unshipped_value_is_zero_once_every_unit_of_a_line_has_shipped(self) -> None:
        order = mixed_order().record_shipment({"LAMP-BRASS": 5}, LATER)

        assert [line.unshipped_value for line in order.lines] == [eur(66667), eur(0)]
        assert order.unshipped_value_total == eur(66667)

    @given(units=st.integers(1, 40), unit_cents=st.integers(0, 50_000), shipped=st.integers(0, 40))
    def test_shipped_and_unshipped_value_add_up_to_the_gross_amount(
        self, units: int, unit_cents: int, shipped: int
    ) -> None:
        shipped = min(shipped, units)
        part = LinePart("LAMP-BRASS", units)
        line = OrderLine(1, "LAMP-BRASS", units, eur(unit_cents), eur(0), eur(0), 0, eur(0), (part,))
        order = placed_order(status=S.PAID, lines=(line,))
        if shipped:
            order = order.record_shipment({"LAMP-BRASS": shipped}, LATER)

        unshipped = order.lines[0].unshipped_value
        assert abs(unshipped.cents - Fraction(unit_cents * units * (units - shipped), units)) < 1
        assert eur(0) <= unshipped <= order.lines[0].gross
