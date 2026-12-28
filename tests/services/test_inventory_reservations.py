import sqlite3
from datetime import timedelta

import pytest

from order_fulfillment.domain.common import FixedClock
from order_fulfillment.domain.inventory import (
    DuplicateReservationError,
    InvalidReservationStateError,
    ReservationExpiredError,
    ReservationNotFoundError,
    ReservationStatus,
    StockLevel,
)
from order_fulfillment.persistence.database import transaction
from order_fulfillment.persistence.inventory import StockInconsistencyError
from tests.conftest import START
from tests.services.inventory_support import TTL, items, level, outbox_events, outbox_types, stocked_service


class TestGetReservation:
    def test_get_reservation_raises_not_found_when_id_is_unknown(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        with pytest.raises(ReservationNotFoundError):
            stocked_service(connection, clock).get_reservation("res-999999")


class TestRelease:
    def test_release_frees_every_line_and_writes_released_event(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        service = stocked_service(connection, clock)
        service.reserve("ord-0", items(CHAIR=2))
        reservation = service.reserve("ord-1", items(CHAIR=11, TABLE=3))
        clock.advance(timedelta(minutes=4))

        released = service.release(reservation.id)

        assert released.status is ReservationStatus.RELEASED
        assert service.get_reservation(reservation.id).status is ReservationStatus.RELEASED
        assert level(service, "BER", "CHAIR") == StockLevel("BER", "CHAIR", on_hand=6, reserved=2)
        assert level(service, "HAM", "CHAIR") == StockLevel("HAM", "CHAIR", on_hand=9, reserved=0)
        assert level(service, "HAM", "TABLE") == StockLevel("HAM", "TABLE", on_hand=4, reserved=0)
        last = outbox_events(connection)[-1]
        assert last.event_type == "inventory.reservation_released"
        assert last.occurred_at == START + timedelta(minutes=4)

    def test_release_is_rejected_and_stock_unchanged_when_already_released(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        service = stocked_service(connection, clock)
        reservation = service.reserve("ord-1", items(CHAIR=4))
        service.release(reservation.id)
        service.reserve("ord-2", items(CHAIR=5))

        with pytest.raises(InvalidReservationStateError):
            service.release(reservation.id)

        assert level(service, "BER", "CHAIR").reserved == 5
        assert outbox_types(connection).count("inventory.reservation_released") == 1

    def test_release_raises_not_found_when_reservation_is_unknown(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        with pytest.raises(ReservationNotFoundError):
            stocked_service(connection, clock).release("res-000042")

    def test_release_rolls_back_all_lines_when_stored_stock_is_inconsistent(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        service = stocked_service(connection, clock)
        reservation = service.reserve("ord-1", items(CHAIR=8, TABLE=2))
        connection.execute("UPDATE stock_levels SET reserved = 1 WHERE warehouse_code = 'HAM' AND sku = 'TABLE'")

        with pytest.raises(StockInconsistencyError):
            service.release(reservation.id)

        assert level(service, "HAM", "CHAIR").reserved == 8
        assert service.get_reservation(reservation.id).status is ReservationStatus.ACTIVE


class TestFulfill:
    def test_fulfill_removes_reserved_units_from_stock_and_writes_fulfilled_event(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        service = stocked_service(connection, clock)
        reservation = service.reserve("ord-1", items(CHAIR=11, LAMP=4))
        clock.advance(TTL - timedelta(microseconds=1))

        fulfilled = service.fulfill(reservation.id)

        assert fulfilled.status is ReservationStatus.FULFILLED
        assert service.get_reservation(reservation.id).status is ReservationStatus.FULFILLED
        assert level(service, "BER", "CHAIR") == StockLevel("BER", "CHAIR", on_hand=4, reserved=0)
        assert level(service, "HAM", "CHAIR") == StockLevel("HAM", "CHAIR", on_hand=0, reserved=0)
        assert level(service, "MUC", "LAMP") == StockLevel("MUC", "LAMP", on_hand=7, reserved=0)
        assert outbox_types(connection)[-1] == "inventory.reservation_fulfilled"

    def test_fulfill_raises_expired_and_keeps_stock_reserved_when_expiry_time_is_reached(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        service = stocked_service(connection, clock)
        reservation = service.reserve("ord-1", items(TABLE=3))
        clock.advance(TTL)

        with pytest.raises(ReservationExpiredError):
            service.fulfill(reservation.id)

        assert level(service, "HAM", "TABLE") == StockLevel("HAM", "TABLE", on_hand=4, reserved=3)
        assert outbox_types(connection)[-1] == "inventory.stock_reserved"

    def test_fulfill_is_rejected_when_reservation_was_released(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        service = stocked_service(connection, clock)
        reservation = service.reserve("ord-1", items(TABLE=3))
        service.release(reservation.id)

        with pytest.raises(InvalidReservationStateError):
            service.fulfill(reservation.id)

        assert level(service, "HAM", "TABLE") == StockLevel("HAM", "TABLE", on_hand=4, reserved=0)


class TestConfirm:
    def test_confirm_within_transaction_holds_stock_beyond_the_reservation_time_and_writes_event(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        service = stocked_service(connection, clock)
        reservation = service.reserve("ord-1", items(CHAIR=8))
        clock.advance(TTL - timedelta(microseconds=1))

        with transaction(connection):
            confirmed = service.confirm_within_transaction(reservation.id)

        assert confirmed.status is ReservationStatus.CONFIRMED
        last = outbox_events(connection)[-1]
        assert (last.event_type, last.aggregate_id, last.occurred_at) == (
            "inventory.reservation_confirmed",
            reservation.id,
            START + TTL - timedelta(microseconds=1),
        )
        clock.advance(timedelta(days=3))
        assert service.expire_due_reservations() == []
        assert service.get_reservation(reservation.id) == confirmed
        assert level(service, "HAM", "CHAIR") == StockLevel("HAM", "CHAIR", on_hand=9, reserved=8)

    def test_confirm_within_transaction_raises_expired_when_reservation_time_is_over(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        service = stocked_service(connection, clock)
        reservation = service.reserve("ord-1", items(TABLE=3))
        clock.advance(TTL)

        with pytest.raises(ReservationExpiredError), transaction(connection):
            service.confirm_within_transaction(reservation.id)

        assert service.get_reservation(reservation.id).status is ReservationStatus.ACTIVE
        assert outbox_types(connection)[-1] == "inventory.stock_reserved"

    def test_confirm_within_transaction_raises_runtime_error_without_open_transaction(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        service = stocked_service(connection, clock)
        reservation = service.reserve("ord-1", items(TABLE=3))

        with pytest.raises(RuntimeError, match="open transaction"):
            service.confirm_within_transaction(reservation.id)

        assert service.get_reservation(reservation.id).status is ReservationStatus.ACTIVE

    def test_confirmed_reservation_is_fulfilled_after_the_reservation_time_is_over(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        service = stocked_service(connection, clock)
        reservation = service.reserve("ord-1", items(TABLE=3))
        with transaction(connection):
            service.confirm_within_transaction(reservation.id)
        clock.advance(TTL + timedelta(days=2))

        assert service.fulfill(reservation.id).status is ReservationStatus.FULFILLED
        assert level(service, "HAM", "TABLE") == StockLevel("HAM", "TABLE", on_hand=1, reserved=0)

    def test_reserve_is_rejected_while_the_order_has_a_confirmed_reservation(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        service = stocked_service(connection, clock)
        reservation = service.reserve("ord-1", items(TABLE=3))
        with transaction(connection):
            service.confirm_within_transaction(reservation.id)

        with pytest.raises(DuplicateReservationError):
            service.reserve("ord-1", items(TABLE=1))

        assert level(service, "HAM", "TABLE") == StockLevel("HAM", "TABLE", on_hand=4, reserved=3)


class TestExpireDueReservations:
    def test_expire_due_reservations_expires_only_due_ones_in_expiry_order(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        service = stocked_service(connection, clock)
        first = service.reserve("ord-1", items(CHAIR=3))
        clock.advance(timedelta(minutes=5))
        second = service.reserve("ord-2", items(TABLE=2))
        clock.advance(timedelta(minutes=5))
        third = service.reserve("ord-3", items(LAMP=6))
        clock.set(second.expires_at)

        expired = service.expire_due_reservations()

        assert [r.id for r in expired] == [first.id, second.id]
        assert all(r.status is ReservationStatus.EXPIRED for r in expired)
        assert service.get_reservation(third.id).status is ReservationStatus.ACTIVE
        assert level(service, "BER", "CHAIR").reserved == 0
        assert level(service, "HAM", "TABLE").reserved == 0
        assert level(service, "MUC", "LAMP").reserved == 6

    def test_expire_due_reservations_writes_one_expired_event_per_reservation_at_current_time(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        service = stocked_service(connection, clock)
        service.reserve("ord-1", items(CHAIR=3))
        service.reserve("ord-2", items(TABLE=2))
        clock.advance(TTL + timedelta(minutes=7))

        service.expire_due_reservations()

        expired_events = [e for e in outbox_events(connection) if e.event_type == "inventory.reservation_expired"]
        assert [e.aggregate_id for e in expired_events] == ["res-000001", "res-000002"]
        assert all(e.occurred_at == START + TTL + timedelta(minutes=7) for e in expired_events)

    def test_expire_due_reservations_returns_nothing_and_writes_nothing_on_second_run(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        service = stocked_service(connection, clock)
        service.reserve("ord-1", items(CHAIR=3))
        clock.advance(TTL)
        service.expire_due_reservations()
        events_before = outbox_types(connection)

        assert service.expire_due_reservations() == []
        assert outbox_types(connection) == events_before
        assert level(service, "BER", "CHAIR").reserved == 0

    def test_expire_due_reservations_ignores_fulfilled_and_released_reservations(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        service = stocked_service(connection, clock)
        service.fulfill(service.reserve("ord-1", items(CHAIR=3)).id)
        service.release(service.reserve("ord-2", items(TABLE=2)).id)
        clock.advance(TTL * 3)

        assert service.expire_due_reservations() == []
        assert level(service, "BER", "CHAIR") == StockLevel("BER", "CHAIR", on_hand=3, reserved=0)


class TestWithinTransaction:
    def test_reserve_within_transaction_raises_runtime_error_and_reserves_nothing_without_open_transaction(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        service = stocked_service(connection, clock)

        with pytest.raises(RuntimeError, match="open transaction"):
            service.reserve_within_transaction("ord-1", items(CHAIR=2))

        assert level(service, "BER", "CHAIR") == StockLevel("BER", "CHAIR", on_hand=6, reserved=0)

    def test_release_within_transaction_raises_runtime_error_and_keeps_stock_without_open_transaction(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        service = stocked_service(connection, clock)
        reservation = service.reserve("ord-1", items(CHAIR=2))

        with pytest.raises(RuntimeError, match="open transaction"):
            service.release_within_transaction(reservation.id)

        assert service.get_reservation(reservation.id).status is ReservationStatus.ACTIVE
        assert level(service, "BER", "CHAIR") == StockLevel("BER", "CHAIR", on_hand=6, reserved=2)

    def test_reserve_within_transaction_is_undone_when_the_callers_transaction_rolls_back(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        service = stocked_service(connection, clock)
        events_before = outbox_types(connection)

        with pytest.raises(LookupError), transaction(connection):
            service.reserve_within_transaction("ord-1", items(CHAIR=2))
            raise LookupError("caller failed")

        assert level(service, "BER", "CHAIR") == StockLevel("BER", "CHAIR", on_hand=6, reserved=0)
        assert outbox_types(connection) == events_before
        with pytest.raises(ReservationNotFoundError):
            service.get_reservation("res-000001")
