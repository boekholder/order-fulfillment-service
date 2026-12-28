import sqlite3
from datetime import timedelta

import pytest

from order_fulfillment.domain.common import CurrencyMismatchError, FixedClock, Money
from order_fulfillment.domain.orders import CancellationReason
from order_fulfillment.domain.payments import (
    GatewayRefund,
    IdempotencyKeyReusedError,
    InvalidPaymentRequestError,
    InvalidPaymentStateError,
    PaymentDeclinedError,
    PaymentNotFoundError,
    PaymentStatus,
    Refund,
    RefundExceedsRefundableError,
    RefundLine,
    RefundReason,
)
from tests.services.inventory_support import outbox_events, outbox_types
from tests.services.orders_support import count_rows
from tests.services.payments_support import LATER, FailingGateway, PaymentShop, eur, payment_shop

REFUND_AT = LATER + timedelta(days=3)


def paid_shop(connection: sqlite3.Connection, clock: FixedClock, gateway: FailingGateway | None = None) -> PaymentShop:
    """``payment_shop`` with ``ord-000001`` paid as ``pay-000001`` (205.75 EUR), then the clock set to ``REFUND_AT``."""
    shop = payment_shop(connection, clock, gateway)
    shop.payments.capture("ord-000001", "tok_visa", "key-capture")
    clock.set(REFUND_AT)
    return shop


class TestRefund:
    def test_refund_stores_partial_refund_split_over_the_order_lines(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        shop = paid_shop(connection, clock)

        payment = shop.payments.refund("pay-000001", eur(5000), RefundReason.GOODWILL, "key-r1")

        assert payment.refunds == (
            Refund(
                "rfd-000001",
                eur(5000),
                RefundReason.GOODWILL,
                "key-r1",
                REFUND_AT,
                (RefundLine(1, eur(4329)), RefundLine(2, eur(671))),
            ),
        )
        assert (payment.status, payment.version, payment.updated_at) == (
            PaymentStatus.PARTIALLY_REFUNDED,
            2,
            REFUND_AT,
        )
        assert (payment.refunded_total, payment.refundable) == (eur(5000), eur(15575))
        assert shop.payments.get_payment("pay-000001") == payment

    def test_refund_pays_money_back_through_the_gateway_under_the_request_key(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        shop = paid_shop(connection, clock)

        shop.payments.refund("pay-000001", eur(5000), RefundReason.GOODWILL, "key-r1")

        assert shop.gateway.refunds == {"key-r1": GatewayRefund("ch-000001", eur(5000))}

    def test_refund_writes_refund_issued_event(self, connection: sqlite3.Connection, clock: FixedClock) -> None:
        shop = paid_shop(connection, clock)
        shop.payments.refund("pay-000001", eur(5000), RefundReason.GOODWILL, "key-r1")
        events_before = len(outbox_types(connection))

        shop.payments.refund("pay-000001", eur(2500), RefundReason.RETURNED_GOODS, "key-r2")

        events = outbox_events(connection)[events_before:]
        assert [(e.event_type, e.aggregate_id, e.occurred_at) for e in events] == [
            ("payments.refund_issued", "pay-000001", REFUND_AT)
        ]
        assert events[0].payload == {
            "refund_id": "rfd-000002",
            "payment_id": "pay-000001",
            "order_id": "ord-000001",
            "currency": "EUR",
            "amount_cents": 2500,
            "refunded_total_cents": 7500,
            "reason": "RETURNED_GOODS",
            "lines": [{"line_no": 1, "amount_cents": 2165}, {"line_no": 2, "amount_cents": 335}],
        }

    def test_refund_of_the_rest_marks_payment_refunded(self, connection: sqlite3.Connection, clock: FixedClock) -> None:
        shop = paid_shop(connection, clock)
        shop.payments.refund("pay-000001", eur(5000), RefundReason.GOODWILL, "key-r1")

        payment = shop.payments.refund("pay-000001", eur(15575), RefundReason.RETURNED_GOODS, "key-r2")

        assert (payment.status, payment.refundable) == (PaymentStatus.REFUNDED, eur(0))
        assert [payment.refunded_for_line(n) for n in (1, 2)] == [eur(17814), eur(2761)]

    def test_refund_leaves_the_order_as_it_is(self, connection: sqlite3.Connection, clock: FixedClock) -> None:
        shop = paid_shop(connection, clock)
        order_before = shop.orders.get_order("ord-000001")

        shop.payments.refund("pay-000001", eur(20575), RefundReason.GOODWILL, "key-r1")

        assert shop.orders.get_order("ord-000001") == order_before


class TestRefundRejected:
    def test_refund_is_rejected_and_changes_nothing_when_amount_exceeds_the_rest_by_one_cent(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        shop = paid_shop(connection, clock)
        before = shop.payments.refund("pay-000001", eur(5000), RefundReason.GOODWILL, "key-r1")
        events_before = outbox_types(connection)

        with pytest.raises(RefundExceedsRefundableError) as raised:
            shop.payments.refund("pay-000001", eur(15576), RefundReason.GOODWILL, "key-r2")

        assert (raised.value.requested_cents, raised.value.refundable_cents) == (15576, 15575)
        assert shop.payments.get_payment("pay-000001") == before
        assert list(shop.gateway.refunds) == ["key-r1"]
        assert outbox_types(connection) == events_before

    def test_refund_raises_invalid_state_when_payment_was_declined(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        shop = payment_shop(connection, clock)
        with pytest.raises(PaymentDeclinedError):
            shop.payments.capture("ord-000001", "tok_card_declined", "key-capture")

        with pytest.raises(InvalidPaymentStateError):
            shop.payments.refund("pay-000001", eur(100), RefundReason.GOODWILL, "key-r1")

        assert shop.gateway.refunds == {}
        assert count_rows(connection, "refunds") == 0

    def test_refund_raises_currency_mismatch_when_amount_is_not_in_the_payment_currency(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        shop = paid_shop(connection, clock)

        with pytest.raises(CurrencyMismatchError):
            shop.payments.refund("pay-000001", Money(500, "USD"), RefundReason.GOODWILL, "key-r1")

        assert shop.gateway.refunds == {}

    def test_refund_raises_not_found_when_payment_is_unknown(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        shop = paid_shop(connection, clock)

        with pytest.raises(PaymentNotFoundError):
            shop.payments.refund("pay-000002", eur(100), RefundReason.GOODWILL, "key-r1")

    def test_refund_raises_invalid_request_when_key_is_malformed(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        shop = paid_shop(connection, clock)

        with pytest.raises(InvalidPaymentRequestError):
            shop.payments.refund("pay-000001", eur(100), RefundReason.GOODWILL, "")

        assert shop.gateway.refunds == {}

    def test_refund_rolls_back_everything_when_gateway_call_fails(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        shop = paid_shop(connection, clock, FailingGateway(fail_refund=True))
        before = shop.payments.get_payment("pay-000001")
        events_before = outbox_types(connection)

        with pytest.raises(ConnectionError):
            shop.payments.refund("pay-000001", eur(5000), RefundReason.GOODWILL, "key-r1")

        assert shop.payments.get_payment("pay-000001") == before
        assert count_rows(connection, "refunds") == 0
        assert outbox_types(connection) == events_before


class TestRefundIdempotency:
    def test_refund_returns_payment_without_refunding_again_when_request_is_repeated(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        shop = paid_shop(connection, clock)
        first = shop.payments.refund("pay-000001", eur(5000), RefundReason.GOODWILL, "key-r1")
        events_before = outbox_types(connection)

        repeated = shop.payments.refund("pay-000001", eur(5000), RefundReason.GOODWILL, "key-r1")

        assert repeated == first
        assert count_rows(connection, "refunds") == 1
        assert outbox_types(connection) == events_before

    @pytest.mark.parametrize(
        ("payment_id", "cents", "reason"),
        [
            ("pay-000001", 5001, RefundReason.GOODWILL),
            ("pay-000001", 5000, RefundReason.RETURNED_GOODS),
            ("pay-000002", 5000, RefundReason.GOODWILL),
        ],
    )
    def test_refund_raises_key_reused_when_key_was_used_for_a_different_refund(
        self, connection: sqlite3.Connection, clock: FixedClock, payment_id: str, cents: int, reason: RefundReason
    ) -> None:
        shop = paid_shop(connection, clock)
        shop.orders.place_order([("LAMP-BRASS", 1)], "EUR", "DE-EAST")
        shop.payments.capture("ord-000002", "tok_visa", "key-capture-2")
        first = shop.payments.refund("pay-000001", eur(5000), RefundReason.GOODWILL, "key-r1")

        with pytest.raises(IdempotencyKeyReusedError):
            shop.payments.refund(payment_id, eur(cents), reason, "key-r1")

        assert shop.payments.get_payment("pay-000001") == first
        assert shop.payments.get_payment("pay-000002").refunds == ()
        assert count_rows(connection, "refunds") == 1


class TestRefundCancelledOrder:
    def test_refund_cancelled_order_gives_back_the_whole_payment(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        shop = paid_shop(connection, clock)
        shop.orders.cancel_order("ord-000001")
        events_before = len(outbox_types(connection))

        payment = shop.payments.refund_cancelled_order("ord-000001")

        assert payment is not None
        assert (payment.id, payment.status, payment.refundable) == ("pay-000001", PaymentStatus.REFUNDED, eur(0))
        refund = payment.refunds[0]
        assert (refund.amount, refund.reason, refund.idempotency_key) == (
            eur(20575),
            RefundReason.ORDER_CANCELLED,
            "order-cancelled:ord-000001",
        )
        assert shop.gateway.refunds == {"order-cancelled:ord-000001": GatewayRefund("ch-000001", eur(20575))}
        assert outbox_types(connection)[events_before:] == ["payments.refund_issued"]

    def test_refund_cancelled_order_gives_back_only_what_was_not_refunded_before(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        shop = paid_shop(connection, clock)
        shop.payments.refund("pay-000001", eur(5000), RefundReason.GOODWILL, "key-r1")
        shop.orders.cancel_order("ord-000001")

        payment = shop.payments.refund_cancelled_order("ord-000001")

        assert payment is not None
        assert [refund.amount for refund in payment.refunds] == [eur(5000), eur(15575)]
        assert payment.status is PaymentStatus.REFUNDED

    def test_refund_cancelled_order_refunds_only_once_when_cancellation_is_handled_twice(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        shop = paid_shop(connection, clock)
        shop.orders.cancel_order("ord-000001")
        first = shop.payments.refund_cancelled_order("ord-000001")
        events_before = outbox_types(connection)

        again = shop.payments.refund_cancelled_order("ord-000001")

        assert again == first
        assert count_rows(connection, "refunds") == 1
        assert outbox_types(connection) == events_before

    def test_refund_cancelled_order_does_nothing_when_payment_is_already_fully_refunded(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        shop = paid_shop(connection, clock)
        refunded = shop.payments.refund("pay-000001", eur(20575), RefundReason.GOODWILL, "key-r1")
        shop.orders.cancel_order("ord-000001")
        events_before = outbox_types(connection)

        assert shop.payments.refund_cancelled_order("ord-000001") == refunded
        assert outbox_types(connection) == events_before
        assert list(shop.gateway.refunds) == ["key-r1"]

    def test_refund_cancelled_order_does_nothing_when_order_was_never_paid(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        shop = payment_shop(connection, clock)
        shop.orders.cancel_order("ord-000001", CancellationReason.CUSTOMER_REQUEST)
        events_before = outbox_types(connection)

        assert shop.payments.refund_cancelled_order("ord-000001") is None
        assert outbox_types(connection) == events_before

    def test_refund_cancelled_order_does_nothing_when_the_only_attempt_was_declined(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        shop = payment_shop(connection, clock)
        with pytest.raises(PaymentDeclinedError):
            shop.payments.capture("ord-000001", "tok_card_declined", "key-capture")

        assert shop.payments.refund_cancelled_order("ord-000001") is None
        assert shop.gateway.refunds == {}
