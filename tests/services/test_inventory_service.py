import sqlite3
from datetime import timedelta

import pytest

from order_fulfillment.domain.common import FixedClock, SequentialIdGenerator
from order_fulfillment.domain.inventory import (
    DuplicateReservationError,
    DuplicateWarehouseError,
    InsufficientStockError,
    InvalidQuantityError,
    InvalidReservationRequestError,
    InvalidSkuError,
    InvalidWarehouseError,
    ReservationLine,
    ReservationStatus,
    StockLevel,
    UnknownWarehouseError,
    Warehouse,
)
from order_fulfillment.services.inventory import DEFAULT_RESERVATION_TTL, InventoryService
from tests.conftest import START
from tests.services.inventory_support import (
    TTL,
    items,
    level,
    make_service,
    outbox_events,
    outbox_types,
    stocked_service,
)


class TestSetup:
    def test_service_uses_fifteen_minute_reservations_by_default(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        service = InventoryService(connection, clock, SequentialIdGenerator("res"))
        service.add_warehouse("BER", "Berlin", 1)
        service.receive_stock("BER", "CHAIR", 4)

        reservation = service.reserve("ord-1", items(CHAIR=2))

        assert timedelta(minutes=15) == DEFAULT_RESERVATION_TTL
        assert reservation.expires_at == START + timedelta(minutes=15)

    @pytest.mark.parametrize("ttl", [timedelta(0), timedelta(minutes=-1)])
    def test_service_raises_value_error_when_reservation_ttl_is_not_positive(
        self, connection: sqlite3.Connection, clock: FixedClock, ttl: timedelta
    ) -> None:
        with pytest.raises(ValueError, match="reservation_ttl"):
            InventoryService(connection, clock, SequentialIdGenerator("res"), reservation_ttl=ttl)


class TestWarehouses:
    def test_add_warehouse_persists_warehouse_and_lists_it_by_priority(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        service = make_service(connection, clock)

        created = service.add_warehouse("HAM", "Hamburg", 4)
        service.add_warehouse("BER", "Berlin", 2)

        assert created == Warehouse("HAM", "Hamburg", 4)
        assert service.list_warehouses() == [Warehouse("BER", "Berlin", 2), Warehouse("HAM", "Hamburg", 4)]

    def test_add_warehouse_raises_duplicate_and_keeps_original_when_code_exists(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        service = make_service(connection, clock)
        service.add_warehouse("BER", "Berlin", 2)

        with pytest.raises(DuplicateWarehouseError):
            service.add_warehouse("BER", "Berlin Nord", 5)

        assert service.list_warehouses() == [Warehouse("BER", "Berlin", 2)]

    def test_add_warehouse_raises_invalid_warehouse_and_persists_nothing_when_code_is_invalid(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        service = make_service(connection, clock)

        with pytest.raises(InvalidWarehouseError):
            service.add_warehouse("ber", "Berlin", 2)

        assert service.list_warehouses() == []


class TestReceiveStock:
    def test_receive_stock_increases_on_hand_and_writes_stock_received_event(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        service = make_service(connection, clock)
        service.add_warehouse("BER", "Berlin", 1)
        service.receive_stock("BER", "CHAIR", 6)
        clock.advance(timedelta(minutes=3))

        result = service.receive_stock("BER", "CHAIR", 5)

        assert result == StockLevel("BER", "CHAIR", on_hand=11, reserved=0)
        last = outbox_events(connection)[-1]
        assert last.event_type == "inventory.stock_received"
        assert last.occurred_at == START + timedelta(minutes=3)
        assert last.payload == {"warehouse_code": "BER", "sku": "CHAIR", "quantity": 5, "on_hand": 11}

    def test_receive_stock_raises_unknown_warehouse_and_writes_nothing_when_warehouse_is_missing(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        service = make_service(connection, clock)

        with pytest.raises(UnknownWarehouseError):
            service.receive_stock("FRA", "CHAIR", 6)

        assert service.stock_levels("CHAIR") == []
        assert outbox_types(connection) == []

    @pytest.mark.parametrize(
        ("sku", "quantity", "error"), [("chair", 3, InvalidSkuError), ("CHAIR", 0, InvalidQuantityError)]
    )
    def test_receive_stock_rejects_invalid_sku_or_quantity_without_changes(
        self, connection: sqlite3.Connection, clock: FixedClock, sku: str, quantity: int, error: type[Exception]
    ) -> None:
        service = make_service(connection, clock)
        service.add_warehouse("BER", "Berlin", 1)

        with pytest.raises(error):
            service.receive_stock("BER", sku, quantity)

        assert outbox_types(connection) == []

    def test_stock_levels_rejects_invalid_sku(self, connection: sqlite3.Connection, clock: FixedClock) -> None:
        with pytest.raises(InvalidSkuError):
            make_service(connection, clock).stock_levels("chair")


class TestReserve:
    def test_reserve_holds_stock_in_one_warehouse_when_it_has_everything(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        service = stocked_service(connection, clock)

        reservation = service.reserve("ord-4711", items(CHAIR=5, TABLE=3))

        assert reservation.id == "res-000001"
        assert reservation.status is ReservationStatus.ACTIVE
        assert reservation.lines == (ReservationLine("CHAIR", "HAM", 5), ReservationLine("TABLE", "HAM", 3))
        assert reservation.created_at == START
        assert reservation.expires_at == START + TTL
        assert level(service, "HAM", "CHAIR") == StockLevel("HAM", "CHAIR", on_hand=9, reserved=5)
        assert level(service, "HAM", "TABLE") == StockLevel("HAM", "TABLE", on_hand=4, reserved=3)
        assert level(service, "BER", "CHAIR") == StockLevel("BER", "CHAIR", on_hand=6, reserved=0)

    def test_reserve_persists_reservation_and_writes_stock_reserved_event(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        service = stocked_service(connection, clock)

        reservation = service.reserve("ord-4711", items(CHAIR=8, LAMP=2))

        assert service.get_reservation(reservation.id) == reservation
        last = outbox_events(connection)[-1]
        assert last.event_type == "inventory.stock_reserved"
        assert last.aggregate_id == reservation.id
        assert last.payload["lines"] == [
            {"sku": "CHAIR", "warehouse_code": "HAM", "quantity": 8},
            {"sku": "LAMP", "warehouse_code": "MUC", "quantity": 2},
        ]

    def test_reserve_splits_sku_over_warehouses_when_none_has_enough_alone(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        service = stocked_service(connection, clock)

        reservation = service.reserve("ord-1", items(CHAIR=13))

        assert reservation.lines == (ReservationLine("CHAIR", "BER", 4), ReservationLine("CHAIR", "HAM", 9))

    def test_reserve_takes_earlier_reservations_into_account(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        service = stocked_service(connection, clock)
        service.reserve("ord-1", items(CHAIR=7))

        second = service.reserve("ord-2", items(CHAIR=6))

        assert second.id == "res-000002"
        assert second.lines == (ReservationLine("CHAIR", "BER", 6),)
        assert level(service, "HAM", "CHAIR").available == 2
        assert level(service, "BER", "CHAIR").available == 0

    def test_reserve_succeeds_when_request_takes_the_last_unit(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        service = stocked_service(connection, clock)

        service.reserve("ord-1", items(CHAIR=15))

        assert sum(lv.available for lv in service.stock_levels("CHAIR")) == 0

    def test_reserve_raises_insufficient_stock_and_changes_nothing_when_one_unit_is_missing(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        service = stocked_service(connection, clock)
        events_before = outbox_types(connection)

        with pytest.raises(InsufficientStockError) as error:
            service.reserve("ord-1", items(LAMP=3, CHAIR=16))

        assert (error.value.sku, error.value.requested, error.value.available) == ("CHAIR", 16, 15)
        assert [lv.reserved for lv in service.stock_levels("CHAIR")] == [0, 0]
        assert level(service, "MUC", "LAMP").reserved == 0
        assert outbox_types(connection) == events_before

    def test_reserve_rejects_second_active_reservation_for_the_same_order(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        service = stocked_service(connection, clock)
        service.reserve("ord-1", items(CHAIR=2))

        with pytest.raises(DuplicateReservationError):
            service.reserve("ord-1", items(TABLE=1))

        assert level(service, "HAM", "TABLE").reserved == 0

    def test_reserve_allows_new_reservation_for_order_after_its_previous_one_was_released(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        service = stocked_service(connection, clock)
        first = service.reserve("ord-1", items(CHAIR=2))
        service.release(first.id)

        second = service.reserve("ord-1", items(CHAIR=3))

        assert second.status is ReservationStatus.ACTIVE
        assert level(service, "BER", "CHAIR").reserved == 3

    @pytest.mark.parametrize("order_ref", ["", "   "])
    def test_reserve_raises_invalid_request_and_reserves_nothing_when_order_ref_is_blank(
        self, connection: sqlite3.Connection, clock: FixedClock, order_ref: str
    ) -> None:
        service = stocked_service(connection, clock)
        events_before = outbox_types(connection)

        with pytest.raises(InvalidReservationRequestError):
            service.reserve(order_ref, items(CHAIR=2))

        assert level(service, "BER", "CHAIR") == StockLevel("BER", "CHAIR", on_hand=6, reserved=0)
        assert outbox_types(connection) == events_before

    def test_reserve_rejects_request_without_items(self, connection: sqlite3.Connection, clock: FixedClock) -> None:
        with pytest.raises(InvalidReservationRequestError):
            stocked_service(connection, clock).reserve("ord-1", [])

    def test_reserve_releases_due_reservations_first_so_their_stock_can_be_reserved_again(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        service = stocked_service(connection, clock)
        stale = service.reserve("ord-1", items(TABLE=4))
        clock.advance(TTL)

        fresh = service.reserve("ord-2", items(TABLE=3))

        assert service.get_reservation(stale.id).status is ReservationStatus.EXPIRED
        assert fresh.lines == (ReservationLine("TABLE", "HAM", 3),)
        assert level(service, "HAM", "TABLE").reserved == 3
        assert outbox_types(connection)[-2:] == ["inventory.reservation_expired", "inventory.stock_reserved"]

    def test_reserve_keeps_unexpired_reservation_one_microsecond_before_expiry(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        service = stocked_service(connection, clock)
        held = service.reserve("ord-1", items(TABLE=4))
        clock.advance(TTL - timedelta(microseconds=1))

        with pytest.raises(InsufficientStockError):
            service.reserve("ord-2", items(TABLE=1))

        assert service.get_reservation(held.id).status is ReservationStatus.ACTIVE
