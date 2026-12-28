from datetime import UTC, datetime, timedelta

import pytest

from order_fulfillment.domain.common import Money
from order_fulfillment.domain.orders import CancellationReason, LinePart, Order, OrderAction, OrderLine, OrderStatus
from order_fulfillment.domain.orders import events as order_events

NOW = datetime(2026, 3, 2, 9, 30, tzinfo=UTC)
LATER = NOW + timedelta(minutes=7)


def eur(cents: int) -> Money:
    return Money(cents, "EUR")


def placed_order() -> Order:
    lines = (
        OrderLine(1, "CHAIR-OAK-L", 3, eur(4990), eur(1497), eur(500), 1900, eur(2465), (LinePart("CHAIR-OAK-L", 3),)),
        OrderLine(2, "LAMP-BRASS", 2, eur(1290), eur(0), eur(120), 700, eur(172), (LinePart("LAMP-BRASS", 2),)),
    )
    return Order("ord-000042", OrderStatus.PLACED, "EUR", "SPRING", lines, "res-000017", "DE-EAST", NOW, NOW)


def test_order_placed_describes_order_with_totals_and_every_line() -> None:
    event = order_events.order_placed(placed_order())

    assert (event.event_type, event.aggregate_id, event.occurred_at) == ("orders.order_placed", "ord-000042", NOW)
    assert event.payload == {
        "order_id": "ord-000042",
        "reservation_id": "res-000017",
        "destination": "DE-EAST",
        "currency": "EUR",
        "coupon_code": "SPRING",
        "net_cents": 15433,
        "tax_cents": 2637,
        "gross_cents": 18070,
        "lines": [
            {"sku": "CHAIR-OAK-L", "quantity": 3, "unit_price_cents": 4990, "net_cents": 12973, "tax_cents": 2465},
            {"sku": "LAMP-BRASS", "quantity": 2, "unit_price_cents": 1290, "net_cents": 2460, "tax_cents": 172},
        ],
    }


def test_order_transitioned_names_both_statuses_and_happens_when_the_order_changed() -> None:
    previous = placed_order()
    paid = previous.mark_paid(LATER)

    event = order_events.order_transitioned(previous, paid, OrderAction.PAY)

    assert (event.event_type, event.aggregate_id, event.occurred_at) == ("orders.order_paid", "ord-000042", LATER)
    assert event.payload == {
        "order_id": "ord-000042",
        "from_status": "PLACED",
        "to_status": "PAID",
        "currency": "EUR",
        "gross_cents": 18070,
    }


def test_order_transitioned_includes_reason_when_order_was_cancelled() -> None:
    previous = placed_order().mark_paid(NOW)
    cancelled = previous.cancel(CancellationReason.PAYMENT_DECLINED, LATER)

    event = order_events.order_transitioned(previous, cancelled, OrderAction.CANCEL)

    assert event.event_type == "orders.order_cancelled"
    assert event.payload == {
        "order_id": "ord-000042",
        "from_status": "PAID",
        "to_status": "CANCELLED",
        "currency": "EUR",
        "gross_cents": 18070,
        "reason": "PAYMENT_DECLINED",
    }


@pytest.mark.parametrize(
    ("action", "event_type"),
    [
        (OrderAction.PAY, "orders.order_paid"),
        (OrderAction.SHIP_PARTIALLY, "orders.order_partially_shipped"),
        (OrderAction.SHIP, "orders.order_shipped"),
        (OrderAction.DELIVER, "orders.order_delivered"),
        (OrderAction.CANCEL, "orders.order_cancelled"),
    ],
)
def test_order_transitioned_uses_the_event_type_of_the_action(action: OrderAction, event_type: str) -> None:
    order = placed_order()

    assert order_events.order_transitioned(order, order, action).event_type == event_type
