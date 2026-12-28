from datetime import UTC, datetime, timedelta

from order_fulfillment.domain.common import Money
from order_fulfillment.domain.orders import LinePart, Order, OrderLine, OrderStatus
from order_fulfillment.domain.payments import Payment, RefundReason
from order_fulfillment.domain.payments import events as payment_events

NOW = datetime(2026, 3, 2, 9, 30, tzinfo=UTC)
LATER = NOW + timedelta(hours=2)


def eur(cents: int) -> Money:
    return Money(cents, "EUR")


def placed_order() -> Order:
    lines = (
        OrderLine(1, "CHAIR-OAK-L", 3, eur(4990), eur(1497), eur(500), 1900, eur(2465), (LinePart("CHAIR-OAK-L", 3),)),
        OrderLine(2, "LAMP-BRASS", 2, eur(1290), eur(0), eur(120), 700, eur(172), (LinePart("LAMP-BRASS", 2),)),
    )
    return Order("ord-000042", OrderStatus.PLACED, "EUR", None, lines, "res-000017", "DE-EAST", NOW, NOW)


def test_payment_captured_describes_amount_and_gateway_reference() -> None:
    payment = Payment.captured("pay-000007", placed_order(), "key-1", "ch-000003", NOW)

    event = payment_events.payment_captured(payment)

    assert (event.event_type, event.aggregate_id, event.occurred_at) == ("payments.payment_captured", "pay-000007", NOW)
    assert event.payload == {
        "payment_id": "pay-000007",
        "order_id": "ord-000042",
        "currency": "EUR",
        "amount_cents": 18070,
        "gateway_reference": "ch-000003",
    }


def test_payment_declined_describes_amount_and_decline_reason() -> None:
    payment = Payment.declined("pay-000008", placed_order(), "key-1", "insufficient_funds", NOW)

    event = payment_events.payment_declined(payment)

    assert (event.event_type, event.aggregate_id, event.occurred_at) == ("payments.payment_declined", "pay-000008", NOW)
    assert event.payload == {
        "payment_id": "pay-000008",
        "order_id": "ord-000042",
        "currency": "EUR",
        "amount_cents": 18070,
        "reason": "insufficient_funds",
    }


def test_refund_issued_describes_refund_lines_and_new_refunded_total() -> None:
    payment = Payment.captured("pay-000007", placed_order(), "key-1", "ch-000003", NOW)
    first, _ = payment.refund("rfd-000001", eur(3000), RefundReason.GOODWILL, "key-2", NOW)
    second, refund = first.refund("rfd-000002", eur(4500), RefundReason.RETURNED_GOODS, "key-3", LATER)

    event = payment_events.refund_issued(second, refund)

    assert (event.event_type, event.aggregate_id, event.occurred_at) == ("payments.refund_issued", "pay-000007", LATER)
    assert event.payload == {
        "refund_id": "rfd-000002",
        "payment_id": "pay-000007",
        "order_id": "ord-000042",
        "currency": "EUR",
        "amount_cents": 4500,
        "refunded_total_cents": 7500,
        "reason": "RETURNED_GOODS",
        "lines": [{"line_no": 1, "amount_cents": 3845}, {"line_no": 2, "amount_cents": 655}],
    }
