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
from order_fulfillment.persistence.orders import OrderRepository
from tests.conftest import START
from tests.services.inventory_support import TTL, level, outbox_events, outbox_types
from tests.services.orders_support import OrderShop, order_shop

LATER = START + timedelta(minutes=6)


def shop_with_order(connection: sqlite3.Connection, clock: FixedClock) -> OrderShop:
    """One placed order ``ord-000001``: 3 CHAIR-OAK-L and 2 LAMP-BRASS, reserved in Berlin, gross 205.75 EUR."""
    shop = order_shop(connection, clock)
    shop.orders.place_order([("CHAIR-OAK-L", 3), ("LAMP-BRASS", 2)], "EUR", "DE-EAST")
    clock.set(LATER)
    return shop


class TestGetAndList:
    def test_get_order_raises_not_found_when_id_is_unknown(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        shop = shop_with_order(connection, clock)

        with pytest.raises(OrderNotFoundError) as raised:
            shop.orders.get_order("ord-000002")

        assert raised.value.order_id == "ord-000002"

    def test_list_orders_returns_orders_by_placement_and_filters_by_status(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        shop = shop_with_order(connection, clock)
        shop.orders.place_order([("LAMP-BRASS", 1)], "EUR", "DE-EAST")
        clock.advance(timedelta(minutes=1))
        shop.orders.place_order([("CHAIR-ASH-M", 2)], "EUR", "DE-EAST")
        shop.orders.mark_paid("ord-000002")

        assert [order.id for order in shop.orders.list_orders()] == ["ord-000001", "ord-000002", "ord-000003"]
        assert [order.id for order in shop.orders.list_orders(OrderStatus.PLACED)] == ["ord-000001", "ord-000003"]
        assert [order.id for order in shop.orders.list_orders(OrderStatus.PAID)] == ["ord-000002"]


class TestMarkPaid:
    def test_mark_paid_stores_paid_order_and_writes_paid_event(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        shop = shop_with_order(connection, clock)

        paid = shop.orders.mark_paid("ord-000001")

        assert (paid.status, paid.version, paid.placed_at, paid.updated_at) == (OrderStatus.PAID, 2, START, LATER)
        assert shop.orders.get_order("ord-000001") == paid
        event = outbox_events(connection)[-1]
        assert (event.event_type, event.aggregate_id, event.occurred_at) == ("orders.order_paid", "ord-000001", LATER)
        assert event.payload == {
            "order_id": "ord-000001",
            "from_status": "PLACED",
            "to_status": "PAID",
            "currency": "EUR",
            "gross_cents": 20575,
        }

    def test_mark_paid_confirms_the_reservation_and_keeps_the_stock_reserved(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        shop = shop_with_order(connection, clock)
        events_before = len(outbox_types(connection))

        paid = shop.orders.mark_paid("ord-000001")

        assert shop.inventory.get_reservation(paid.reservation_id).status is ReservationStatus.CONFIRMED
        assert level(shop.inventory, "BER", "CHAIR-OAK-L") == StockLevel("BER", "CHAIR-OAK-L", on_hand=5, reserved=3)
        assert outbox_types(connection)[events_before:] == ["inventory.reservation_confirmed", "orders.order_paid"]

    def test_mark_paid_keeps_the_stock_reserved_after_the_reservation_time_is_over(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        shop = shop_with_order(connection, clock)
        paid = shop.orders.mark_paid("ord-000001")
        clock.set(START + TTL + timedelta(days=4))

        assert shop.inventory.expire_due_reservations() == []
        assert shop.inventory.get_reservation(paid.reservation_id).status is ReservationStatus.CONFIRMED
        assert level(shop.inventory, "BER", "CHAIR-OAK-L") == StockLevel("BER", "CHAIR-OAK-L", on_hand=5, reserved=3)

    def test_mark_paid_is_rejected_and_changes_nothing_when_order_is_already_paid(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        shop = shop_with_order(connection, clock)
        paid = shop.orders.mark_paid("ord-000001")
        events_before = outbox_types(connection)
        clock.advance(timedelta(minutes=1))

        with pytest.raises(InvalidOrderTransitionError):
            shop.orders.mark_paid("ord-000001")

        assert shop.orders.get_order("ord-000001") == paid
        assert outbox_types(connection) == events_before

    def test_mark_paid_raises_not_found_when_order_does_not_exist(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        with pytest.raises(OrderNotFoundError):
            shop_with_order(connection, clock).orders.mark_paid("ord-000009")

    def test_mark_paid_succeeds_one_second_before_the_reservation_runs_out(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        shop = shop_with_order(connection, clock)
        clock.set(START + TTL - timedelta(seconds=1))

        assert shop.orders.mark_paid("ord-000001").status is OrderStatus.PAID

    def test_mark_paid_is_rejected_and_changes_nothing_when_reservation_runs_out_at_this_instant(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        shop = shop_with_order(connection, clock)
        placed = shop.orders.get_order("ord-000001")
        events_before = outbox_types(connection)
        clock.set(START + TTL)

        with pytest.raises(OrderReservationExpiredError) as raised:
            shop.orders.mark_paid("ord-000001")

        assert (raised.value.order_id, raised.value.reservation_id) == ("ord-000001", "res-000001")
        assert shop.orders.get_order("ord-000001") == placed
        assert outbox_types(connection) == events_before

    def test_mark_paid_is_rejected_when_reservation_has_already_been_expired(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        shop = shop_with_order(connection, clock)
        clock.set(START + TTL)
        shop.inventory.expire_due_reservations()
        clock.set(START + TTL - timedelta(minutes=1))

        with pytest.raises(OrderReservationExpiredError):
            shop.orders.mark_paid("ord-000001")

    def test_mark_paid_within_transaction_refuses_to_run_without_an_open_transaction(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        shop = shop_with_order(connection, clock)

        with pytest.raises(RuntimeError):
            shop.orders.mark_paid_within_transaction("ord-000001")

        assert shop.orders.get_order("ord-000001").status is OrderStatus.PLACED


class TestPayableOrder:
    def test_payable_order_returns_the_unchanged_order_while_it_awaits_payment(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        shop = shop_with_order(connection, clock)
        events_before = outbox_types(connection)

        payable = shop.orders.payable_order("ord-000001")

        assert payable == shop.orders.get_order("ord-000001")
        assert payable.status is OrderStatus.PLACED
        assert outbox_types(connection) == events_before

    def test_payable_order_raises_transition_error_when_order_is_already_paid(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        shop = shop_with_order(connection, clock)
        shop.orders.mark_paid("ord-000001")

        with pytest.raises(InvalidOrderTransitionError):
            shop.orders.payable_order("ord-000001")

    def test_payable_order_raises_reservation_expired_when_stock_is_no_longer_held(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        shop = shop_with_order(connection, clock)
        clock.set(START + TTL)

        with pytest.raises(OrderReservationExpiredError):
            shop.orders.payable_order("ord-000001")


class TestCancelOrder:
    def test_cancel_order_releases_reservation_and_writes_released_then_cancelled_event(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        shop = shop_with_order(connection, clock)
        events_before = len(outbox_types(connection))

        cancelled = shop.orders.cancel_order("ord-000001")

        assert (cancelled.status, cancelled.cancellation_reason, cancelled.version, cancelled.updated_at) == (
            OrderStatus.CANCELLED,
            CancellationReason.CUSTOMER_REQUEST,
            2,
            LATER,
        )
        assert shop.orders.get_order("ord-000001") == cancelled
        assert shop.inventory.get_reservation(cancelled.reservation_id).status is ReservationStatus.RELEASED
        assert level(shop.inventory, "BER", "CHAIR-OAK-L") == StockLevel("BER", "CHAIR-OAK-L", on_hand=5, reserved=0)
        assert level(shop.inventory, "BER", "LAMP-BRASS") == StockLevel("BER", "LAMP-BRASS", on_hand=4, reserved=0)
        assert outbox_types(connection)[events_before:] == ["inventory.reservation_released", "orders.order_cancelled"]
        assert outbox_events(connection)[-1].payload == {
            "order_id": "ord-000001",
            "from_status": "PLACED",
            "to_status": "CANCELLED",
            "currency": "EUR",
            "gross_cents": 20575,
            "reason": "CUSTOMER_REQUEST",
        }

    def test_cancel_order_records_the_given_reason_for_a_paid_order(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        shop = shop_with_order(connection, clock)
        shop.orders.mark_paid("ord-000001")

        cancelled = shop.orders.cancel_order("ord-000001", CancellationReason.PAYMENT_DECLINED)

        assert (cancelled.status, cancelled.cancellation_reason, cancelled.version) == (
            OrderStatus.CANCELLED,
            CancellationReason.PAYMENT_DECLINED,
            3,
        )
        assert outbox_events(connection)[-1].payload["from_status"] == "PAID"
        assert shop.inventory.get_reservation(cancelled.reservation_id).status is ReservationStatus.RELEASED

    def test_cancel_order_leaves_expired_reservation_alone_when_stock_was_already_freed(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        shop = shop_with_order(connection, clock)
        clock.set(START + TTL)
        shop.inventory.expire_due_reservations()
        events_before = len(outbox_types(connection))

        cancelled = shop.orders.cancel_order("ord-000001", CancellationReason.RESERVATION_EXPIRED)

        assert cancelled.status is OrderStatus.CANCELLED
        assert shop.inventory.get_reservation(cancelled.reservation_id).status is ReservationStatus.EXPIRED
        assert level(shop.inventory, "BER", "CHAIR-OAK-L") == StockLevel("BER", "CHAIR-OAK-L", on_hand=5, reserved=0)
        assert outbox_types(connection)[events_before:] == ["orders.order_cancelled"]

    def test_cancel_order_is_rejected_and_changes_nothing_when_order_is_already_cancelled(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        shop = shop_with_order(connection, clock)
        cancelled = shop.orders.cancel_order("ord-000001")
        events_before = outbox_types(connection)

        with pytest.raises(InvalidOrderTransitionError):
            shop.orders.cancel_order("ord-000001")

        assert shop.orders.get_order("ord-000001") == cancelled
        assert outbox_types(connection) == events_before

    def test_cancel_order_is_rejected_and_keeps_stock_reserved_when_order_has_already_shipped(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        shop = shop_with_order(connection, clock)
        paid = shop.orders.mark_paid("ord-000001")
        OrderRepository(connection).update(
            paid.record_shipment({"CHAIR-OAK-L": 3, "LAMP-BRASS": 2}, LATER), expected_version=paid.version
        )
        events_before = outbox_types(connection)

        with pytest.raises(InvalidOrderTransitionError) as raised:
            shop.orders.cancel_order("ord-000001")

        assert raised.value.status == "SHIPPED"
        assert shop.orders.get_order("ord-000001").status is OrderStatus.SHIPPED
        assert shop.inventory.get_reservation(paid.reservation_id).status is ReservationStatus.CONFIRMED
        assert level(shop.inventory, "BER", "CHAIR-OAK-L") == StockLevel("BER", "CHAIR-OAK-L", on_hand=5, reserved=3)
        assert outbox_types(connection) == events_before

    def test_cancel_order_raises_not_found_when_order_does_not_exist(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        with pytest.raises(OrderNotFoundError):
            shop_with_order(connection, clock).orders.cancel_order("ord-000009")


def test_cancel_within_transaction_refuses_to_run_without_an_open_transaction(
    connection: sqlite3.Connection, clock: FixedClock
) -> None:
    shop = shop_with_order(connection, clock)

    with pytest.raises(RuntimeError):
        shop.orders.cancel_within_transaction("ord-000001", CancellationReason.CUSTOMER_REQUEST)

    assert shop.orders.get_order("ord-000001").status is OrderStatus.PLACED
    assert shop.inventory.get_reservation("res-000001").status is ReservationStatus.ACTIVE


class TestCancelForExpiredReservation:
    def test_cancel_for_expired_reservation_cancels_order_still_awaiting_payment(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        shop = shop_with_order(connection, clock)
        clock.set(START + TTL)
        shop.inventory.expire_due_reservations()
        events_before = len(outbox_types(connection))

        cancelled = shop.orders.cancel_for_expired_reservation("ord-000001")

        assert (cancelled.status, cancelled.cancellation_reason, cancelled.version) == (
            OrderStatus.CANCELLED,
            CancellationReason.RESERVATION_EXPIRED,
            2,
        )
        assert shop.orders.get_order("ord-000001") == cancelled
        assert outbox_types(connection)[events_before:] == ["orders.order_cancelled"]

    def test_cancel_for_expired_reservation_leaves_paid_order_unchanged(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        shop = shop_with_order(connection, clock)
        paid = shop.orders.mark_paid("ord-000001")
        events_before = outbox_types(connection)

        assert shop.orders.cancel_for_expired_reservation("ord-000001") == paid
        assert shop.orders.get_order("ord-000001") == paid
        assert outbox_types(connection) == events_before

    def test_cancel_for_expired_reservation_leaves_cancelled_order_unchanged(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        shop = shop_with_order(connection, clock)
        cancelled = shop.orders.cancel_order("ord-000001")

        assert shop.orders.cancel_for_expired_reservation("ord-000001") == cancelled

    def test_cancel_for_expired_reservation_raises_not_found_when_order_is_unknown(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        with pytest.raises(OrderNotFoundError):
            shop_with_order(connection, clock).orders.cancel_for_expired_reservation("ord-000009")
