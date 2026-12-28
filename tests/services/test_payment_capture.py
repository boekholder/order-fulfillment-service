import sqlite3
from datetime import timedelta

import pytest

from order_fulfillment.domain.common import FixedClock
from order_fulfillment.domain.inventory import ReservationStatus, StockLevel
from order_fulfillment.domain.orders import (
    CancellationReason,
    InvalidOrderTransitionError,
    OrderNotFoundError,
    OrderReservationExpiredError,
    OrderStatus,
)
from order_fulfillment.domain.payments import (
    IdempotencyKeyReusedError,
    InvalidPaymentRequestError,
    Payment,
    PaymentDeclinedError,
    PaymentLine,
    PaymentNotFoundError,
    PaymentStatus,
)
from tests.conftest import START
from tests.services.inventory_support import TTL, level, outbox_events, outbox_types
from tests.services.orders_support import count_rows
from tests.services.payments_support import LATER, FailingGateway, eur, payment_shop


class TestCapture:
    def test_capture_stores_payment_of_the_order_gross_and_marks_order_paid(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        shop = payment_shop(connection, clock)

        payment = shop.payments.capture("ord-000001", "tok_visa", "key-1")

        assert payment == Payment(
            id="pay-000001",
            order_id="ord-000001",
            status=PaymentStatus.CAPTURED,
            amount=eur(20575),
            lines=(PaymentLine(1, eur(17814)), PaymentLine(2, eur(2761))),
            idempotency_key="key-1",
            created_at=LATER,
            updated_at=LATER,
            gateway_reference="ch-000001",
        )
        assert shop.payments.get_payment("pay-000001") == payment
        assert shop.gateway.charged == {"ch-000001": eur(20575)}
        order = shop.orders.get_order("ord-000001")
        assert (order.status, order.version, order.updated_at) == (OrderStatus.PAID, 2, LATER)

    def test_capture_writes_order_paid_and_payment_captured_events(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        shop = payment_shop(connection, clock)
        events_before = len(outbox_types(connection))

        shop.payments.capture("ord-000001", "tok_visa", "key-1")

        events = outbox_events(connection)[events_before:]
        assert [event.event_type for event in events] == [
            "inventory.reservation_confirmed",
            "orders.order_paid",
            "payments.payment_captured",
        ]
        assert events[2].payload == {
            "payment_id": "pay-000001",
            "order_id": "ord-000001",
            "currency": "EUR",
            "amount_cents": 20575,
            "gateway_reference": "ch-000001",
        }

    def test_capture_confirms_the_reservation_and_keeps_the_stock_reserved(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        shop = payment_shop(connection, clock)

        shop.payments.capture("ord-000001", "tok_visa", "key-1")

        assert shop.inventory.get_reservation("res-000001").status is ReservationStatus.CONFIRMED
        assert level(shop.inventory, "BER", "CHAIR-OAK-L") == StockLevel("BER", "CHAIR-OAK-L", on_hand=5, reserved=3)

    def test_capture_succeeds_one_second_before_the_reservation_runs_out(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        shop = payment_shop(connection, clock)
        clock.set(START + TTL - timedelta(seconds=1))

        payment = shop.payments.capture("ord-000001", "tok_visa", "key-1")

        assert payment.status is PaymentStatus.CAPTURED
        assert shop.orders.get_order("ord-000001").status is OrderStatus.PAID


class TestCaptureRejected:
    def test_capture_is_rejected_without_charging_when_reservation_runs_out_at_this_instant(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        shop = payment_shop(connection, clock)
        clock.set(START + TTL)
        events_before = outbox_types(connection)

        with pytest.raises(OrderReservationExpiredError) as raised:
            shop.payments.capture("ord-000001", "tok_visa", "key-1")

        assert (raised.value.order_id, raised.value.reservation_id) == ("ord-000001", "res-000001")
        assert shop.gateway.charged == {}
        assert shop.orders.get_order("ord-000001").status is OrderStatus.PLACED
        assert count_rows(connection, "payments") == 0
        assert outbox_types(connection) == events_before

    def test_capture_is_rejected_when_reservation_has_already_been_expired(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        shop = payment_shop(connection, clock)
        clock.set(START + TTL + timedelta(minutes=3))
        shop.inventory.expire_due_reservations()

        with pytest.raises(OrderReservationExpiredError):
            shop.payments.capture("ord-000001", "tok_visa", "key-1")

        assert shop.gateway.charged == {}

    def test_capture_is_rejected_without_charging_when_order_is_already_paid(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        shop = payment_shop(connection, clock)
        first = shop.payments.capture("ord-000001", "tok_visa", "key-1")
        events_before = outbox_types(connection)

        with pytest.raises(InvalidOrderTransitionError):
            shop.payments.capture("ord-000001", "tok_visa", "key-2")

        assert shop.gateway.charged == {"ch-000001": eur(20575)}
        assert shop.payments.payments_for_order("ord-000001") == [first]
        assert outbox_types(connection) == events_before

    def test_capture_is_rejected_without_charging_when_order_is_cancelled(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        shop = payment_shop(connection, clock)
        shop.orders.cancel_order("ord-000001")

        with pytest.raises(InvalidOrderTransitionError):
            shop.payments.capture("ord-000001", "tok_visa", "key-1")

        assert shop.gateway.charged == {}
        assert count_rows(connection, "payments") == 0

    def test_capture_raises_order_not_found_when_order_is_unknown(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        shop = payment_shop(connection, clock)

        with pytest.raises(OrderNotFoundError):
            shop.payments.capture("ord-000002", "tok_visa", "key-1")

        assert shop.gateway.charged == {}

    @pytest.mark.parametrize(("token", "key"), [("", "key-1"), ("  ", "key-1"), ("tok_visa", ""), ("tok_visa", "a b")])
    def test_capture_raises_invalid_request_without_charging_when_token_or_key_is_malformed(
        self, connection: sqlite3.Connection, clock: FixedClock, token: str, key: str
    ) -> None:
        shop = payment_shop(connection, clock)

        with pytest.raises(InvalidPaymentRequestError):
            shop.payments.capture("ord-000001", token, key)

        assert shop.gateway.charged == {}
        assert shop.orders.get_order("ord-000001").status is OrderStatus.PLACED

    def test_capture_rolls_back_everything_when_gateway_call_fails(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        shop = payment_shop(connection, clock, FailingGateway(fail_charge=True))
        events_before = outbox_types(connection)

        with pytest.raises(ConnectionError):
            shop.payments.capture("ord-000001", "tok_visa", "key-1")

        assert shop.orders.get_order("ord-000001").status is OrderStatus.PLACED
        assert count_rows(connection, "payments") == 0
        assert outbox_types(connection) == events_before


class TestDecline:
    def test_declined_capture_raises_payment_declined_and_records_the_attempt(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        shop = payment_shop(connection, clock)

        with pytest.raises(PaymentDeclinedError) as raised:
            shop.payments.capture("ord-000001", "tok_insufficient_funds", "key-1")

        assert (raised.value.payment_id, raised.value.order_id, raised.value.reason) == (
            "pay-000001",
            "ord-000001",
            "insufficient_funds",
        )
        payment = shop.payments.get_payment("pay-000001")
        assert (payment.status, payment.decline_reason, payment.gateway_reference, payment.amount) == (
            PaymentStatus.DECLINED,
            "insufficient_funds",
            None,
            eur(20575),
        )
        assert shop.gateway.charged == {}

    def test_declined_capture_cancels_the_order_and_gives_its_stock_back(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        shop = payment_shop(connection, clock)
        events_before = len(outbox_types(connection))

        with pytest.raises(PaymentDeclinedError):
            shop.payments.capture("ord-000001", "tok_card_declined", "key-1")

        order = shop.orders.get_order("ord-000001")
        assert (order.status, order.cancellation_reason) == (OrderStatus.CANCELLED, CancellationReason.PAYMENT_DECLINED)
        assert shop.inventory.get_reservation("res-000001").status is ReservationStatus.RELEASED
        assert level(shop.inventory, "BER", "CHAIR-OAK-L") == StockLevel("BER", "CHAIR-OAK-L", on_hand=5, reserved=0)
        events = outbox_events(connection)[events_before:]
        assert [event.event_type for event in events] == [
            "inventory.reservation_released",
            "orders.order_cancelled",
            "payments.payment_declined",
        ]
        assert events[2].payload["reason"] == "card_declined"


class TestIdempotency:
    def test_capture_returns_recorded_payment_without_charging_again_when_key_is_repeated(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        shop = payment_shop(connection, clock)
        first = shop.payments.capture("ord-000001", "tok_visa", "key-1")
        events_before = outbox_types(connection)
        clock.advance(timedelta(minutes=2))

        repeated = shop.payments.capture("ord-000001", "tok_visa", "key-1")

        assert repeated == first
        assert shop.gateway.charged == {"ch-000001": eur(20575)}
        assert count_rows(connection, "payments") == 1
        assert outbox_types(connection) == events_before

    def test_capture_raises_payment_declined_again_when_key_of_a_declined_attempt_is_repeated(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        shop = payment_shop(connection, clock)
        with pytest.raises(PaymentDeclinedError):
            shop.payments.capture("ord-000001", "tok_card_declined", "key-1")
        events_before = outbox_types(connection)

        with pytest.raises(PaymentDeclinedError) as raised:
            shop.payments.capture("ord-000001", "tok_card_declined", "key-1")

        assert (raised.value.payment_id, raised.value.reason) == ("pay-000001", "card_declined")
        assert count_rows(connection, "payments") == 1
        assert outbox_types(connection) == events_before

    def test_capture_raises_key_reused_without_charging_when_key_belongs_to_another_order(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        shop = payment_shop(connection, clock)
        shop.orders.place_order([("LAMP-BRASS", 1)], "EUR", "DE-EAST")
        shop.payments.capture("ord-000001", "tok_visa", "key-1")

        with pytest.raises(IdempotencyKeyReusedError) as raised:
            shop.payments.capture("ord-000002", "tok_visa", "key-1")

        assert raised.value.idempotency_key == "key-1"
        assert shop.orders.get_order("ord-000002").status is OrderStatus.PLACED
        assert shop.gateway.charged == {"ch-000001": eur(20575)}

    def test_retried_capture_after_lost_gateway_answer_charges_only_once(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        failing = FailingGateway(fail_charge=True)
        shop = payment_shop(connection, clock, failing)
        with pytest.raises(ConnectionError):
            shop.payments.capture("ord-000001", "tok_visa", "key-1")
        failing.fail_charge = False

        payment = shop.payments.capture("ord-000001", "tok_visa", "key-1")

        assert (payment.status, payment.gateway_reference) == (PaymentStatus.CAPTURED, "ch-000001")
        assert failing.inner.charged == {"ch-000001": eur(20575)}


class TestQueries:
    def test_payments_for_order_lists_recorded_attempts(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        shop = payment_shop(connection, clock)
        shop.orders.place_order([("LAMP-BRASS", 1)], "EUR", "DE-EAST")
        shop.orders.place_order([("CHAIR-ASH-M", 1)], "EUR", "DE-EAST")
        captured = shop.payments.capture("ord-000001", "tok_visa", "key-1")
        with pytest.raises(PaymentDeclinedError):
            shop.payments.capture("ord-000002", "tok_card_declined", "key-2")

        assert shop.payments.payments_for_order("ord-000001") == [captured]
        assert [p.id for p in shop.payments.payments_for_order("ord-000002")] == ["pay-000002"]
        assert shop.payments.payments_for_order("ord-000003") == []

    def test_payments_for_order_raises_order_not_found_when_order_is_unknown(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        shop = payment_shop(connection, clock)

        with pytest.raises(OrderNotFoundError):
            shop.payments.payments_for_order("ord-000009")

    def test_get_payment_raises_not_found_when_id_is_unknown(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        shop = payment_shop(connection, clock)

        with pytest.raises(PaymentNotFoundError) as raised:
            shop.payments.get_payment("pay-000001")

        assert raised.value.payment_id == "pay-000001"
