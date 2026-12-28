import sqlite3
from datetime import UTC, datetime, timedelta

import pytest

from order_fulfillment.domain.inventory import (
    InsufficientStockError,
    Reservation,
    ReservationLine,
    ReservationStatus,
    StockLevel,
    Warehouse,
    WarehouseStock,
)
from order_fulfillment.persistence.inventory import (
    ReservationRepository,
    StockInconsistencyError,
    StockRepository,
    WarehouseRepository,
)

NOW = datetime(2026, 3, 2, 9, 30, 0, 500, tzinfo=UTC)
TTL = timedelta(minutes=15)


@pytest.fixture
def warehouses(connection: sqlite3.Connection) -> WarehouseRepository:
    repository = WarehouseRepository(connection)
    repository.add(Warehouse("HAM", "Hamburg", 2))
    repository.add(Warehouse("BER", "Berlin", 2))
    repository.add(Warehouse("MUC", "München", 1))
    return repository


@pytest.fixture
def stock(connection: sqlite3.Connection, warehouses: WarehouseRepository) -> StockRepository:
    return StockRepository(connection)


class TestWarehouseRepository:
    def test_get_returns_stored_warehouse_or_none_when_unknown(self, warehouses: WarehouseRepository) -> None:
        assert warehouses.get("BER") == Warehouse("BER", "Berlin", 2)
        assert warehouses.get("FRA") is None

    def test_list_all_orders_by_priority_then_code(self, warehouses: WarehouseRepository) -> None:
        assert [w.code for w in warehouses.list_all()] == ["MUC", "BER", "HAM"]


class TestStockRepository:
    def test_add_on_hand_creates_level_with_nothing_reserved_when_none_exists(self, stock: StockRepository) -> None:
        stock.add_on_hand("BER", "CHAIR", 12)

        assert stock.get("BER", "CHAIR") == StockLevel("BER", "CHAIR", on_hand=12, reserved=0)

    def test_add_on_hand_adds_to_existing_level_and_keeps_reserved(self, stock: StockRepository) -> None:
        stock.add_on_hand("BER", "CHAIR", 12)
        stock.reserve("BER", "CHAIR", 5)

        stock.add_on_hand("BER", "CHAIR", 7)

        assert stock.get("BER", "CHAIR") == StockLevel("BER", "CHAIR", on_hand=19, reserved=5)

    def test_get_returns_none_when_sku_is_not_stocked_in_warehouse(self, stock: StockRepository) -> None:
        stock.add_on_hand("BER", "CHAIR", 12)

        assert stock.get("HAM", "CHAIR") is None
        assert stock.get("BER", "TABLE") is None

    def test_levels_for_sku_lists_only_that_sku_ordered_by_warehouse_code(self, stock: StockRepository) -> None:
        stock.add_on_hand("MUC", "CHAIR", 3)
        stock.add_on_hand("BER", "CHAIR", 8)
        stock.add_on_hand("BER", "TABLE", 4)

        assert stock.levels_for_sku("CHAIR") == [
            StockLevel("BER", "CHAIR", 8, 0),
            StockLevel("MUC", "CHAIR", 3, 0),
        ]

    def test_candidates_for_groups_available_units_by_warehouse_in_priority_order(self, stock: StockRepository) -> None:
        stock.add_on_hand("HAM", "CHAIR", 6)
        stock.add_on_hand("BER", "CHAIR", 9)
        stock.add_on_hand("BER", "TABLE", 4)
        stock.add_on_hand("MUC", "TABLE", 2)
        stock.add_on_hand("MUC", "LAMP", 5)
        stock.reserve("BER", "CHAIR", 7)

        candidates = stock.candidates_for({"CHAIR", "TABLE"})

        assert candidates == [
            WarehouseStock("MUC", 1, {"TABLE": 2}),
            WarehouseStock("BER", 2, {"CHAIR": 2, "TABLE": 4}),
            WarehouseStock("HAM", 2, {"CHAIR": 6}),
        ]

    def test_candidates_for_returns_empty_list_when_no_skus_are_requested(self, stock: StockRepository) -> None:
        stock.add_on_hand("BER", "CHAIR", 9)

        assert stock.candidates_for(set()) == []

    def test_reserve_succeeds_when_requested_equals_available(self, stock: StockRepository) -> None:
        stock.add_on_hand("BER", "CHAIR", 9)
        stock.reserve("BER", "CHAIR", 4)

        stock.reserve("BER", "CHAIR", 5)

        assert stock.get("BER", "CHAIR") == StockLevel("BER", "CHAIR", on_hand=9, reserved=9)

    def test_reserve_raises_insufficient_stock_and_changes_nothing_when_one_unit_short(
        self, stock: StockRepository
    ) -> None:
        stock.add_on_hand("BER", "CHAIR", 9)
        stock.reserve("BER", "CHAIR", 4)

        with pytest.raises(InsufficientStockError) as error:
            stock.reserve("BER", "CHAIR", 6)

        assert (error.value.sku, error.value.requested, error.value.available) == ("CHAIR", 6, 5)
        assert stock.get("BER", "CHAIR") == StockLevel("BER", "CHAIR", on_hand=9, reserved=4)

    def test_reserve_raises_insufficient_stock_with_zero_available_when_level_is_missing(
        self, stock: StockRepository
    ) -> None:
        with pytest.raises(InsufficientStockError) as error:
            stock.reserve("BER", "CHAIR", 2)

        assert error.value.available == 0

    def test_release_returns_reserved_units_to_available(self, stock: StockRepository) -> None:
        stock.add_on_hand("BER", "CHAIR", 9)
        stock.reserve("BER", "CHAIR", 7)

        stock.release("BER", "CHAIR", 3)

        assert stock.get("BER", "CHAIR") == StockLevel("BER", "CHAIR", on_hand=9, reserved=4)

    def test_release_raises_inconsistency_and_changes_nothing_when_less_is_reserved(
        self, stock: StockRepository
    ) -> None:
        stock.add_on_hand("BER", "CHAIR", 9)
        stock.reserve("BER", "CHAIR", 2)

        with pytest.raises(StockInconsistencyError):
            stock.release("BER", "CHAIR", 3)

        assert stock.get("BER", "CHAIR") == StockLevel("BER", "CHAIR", on_hand=9, reserved=2)

    def test_consume_removes_units_from_on_hand_and_reserved(self, stock: StockRepository) -> None:
        stock.add_on_hand("BER", "CHAIR", 9)
        stock.reserve("BER", "CHAIR", 7)

        stock.consume("BER", "CHAIR", 7)

        assert stock.get("BER", "CHAIR") == StockLevel("BER", "CHAIR", on_hand=2, reserved=0)

    def test_consume_raises_inconsistency_and_changes_nothing_when_units_are_not_reserved(
        self, stock: StockRepository
    ) -> None:
        stock.add_on_hand("BER", "CHAIR", 9)
        stock.reserve("BER", "CHAIR", 3)

        with pytest.raises(StockInconsistencyError):
            stock.consume("BER", "CHAIR", 4)

        assert stock.get("BER", "CHAIR") == StockLevel("BER", "CHAIR", on_hand=9, reserved=3)


def reservation(reservation_id: str, order_ref: str, created_at: datetime = NOW) -> Reservation:
    lines = [ReservationLine("TABLE", "BER", 2), ReservationLine("CHAIR", "HAM", 5), ReservationLine("CHAIR", "BER", 3)]
    return Reservation.create(reservation_id, order_ref, lines, created_at, TTL)


class TestReservationRepository:
    @pytest.fixture
    def reservations(self, connection: sqlite3.Connection, warehouses: WarehouseRepository) -> ReservationRepository:
        return ReservationRepository(connection)

    def test_get_restores_reservation_with_lines_in_original_order(self, reservations: ReservationRepository) -> None:
        original = reservation("res-1", "ord-1")
        reservations.add(original)

        assert reservations.get("res-1") == original

    def test_get_returns_none_when_reservation_is_unknown(self, reservations: ReservationRepository) -> None:
        assert reservations.get("res-404") is None

    def test_update_changes_only_the_given_reservation(self, reservations: ReservationRepository) -> None:
        reservations.add(reservation("res-1", "ord-1"))
        reservations.add(reservation("res-2", "ord-2"))

        reservations.update(reservation("res-1", "ord-1").release())

        assert reservations.get("res-1") == reservation("res-1", "ord-1").release()
        assert reservations.get("res-2") == reservation("res-2", "ord-2")

    def test_update_stores_which_lines_were_fulfilled_and_keeps_the_others_open(
        self, reservations: ReservationRepository
    ) -> None:
        reservations.add(reservation("res-1", "ord-1"))
        partial = reservation("res-1", "ord-1").confirm(NOW).fulfill_warehouse("BER", NOW)

        reservations.update(partial)

        stored = reservations.get("res-1")
        assert stored == partial
        assert stored is not None
        assert [line.fulfilled for line in stored.lines] == [True, False, True]

    def test_holding_stock_for_order_ignores_ended_reservations_of_the_same_order(
        self, reservations: ReservationRepository
    ) -> None:
        reservations.add(reservation("res-1", "ord-1"))
        reservations.update(reservation("res-1", "ord-1").release())
        assert reservations.holding_stock_for_order("ord-1") is None

        reservations.add(reservation("res-2", "ord-1"))
        reservations.add(reservation("res-3", "ord-3"))

        assert reservations.holding_stock_for_order("ord-1") == reservation("res-2", "ord-1")

    def test_holding_stock_for_order_finds_confirmed_reservation(self, reservations: ReservationRepository) -> None:
        confirmed = reservation("res-1", "ord-1").confirm(NOW)
        reservations.add(reservation("res-1", "ord-1"))
        reservations.update(confirmed)

        assert reservations.holding_stock_for_order("ord-1") == confirmed

    def test_due_for_expiry_skips_confirmed_reservations(self, reservations: ReservationRepository) -> None:
        reservations.add(reservation("res-1", "ord-1"))
        reservations.update(reservation("res-1", "ord-1").confirm(NOW))
        reservations.add(reservation("res-2", "ord-2"))

        assert [r.id for r in reservations.due_for_expiry(NOW + timedelta(days=30))] == ["res-2"]

    def test_due_for_expiry_includes_reservations_expiring_exactly_now_ordered_by_expiry(
        self, reservations: ReservationRepository
    ) -> None:
        reservations.add(reservation("res-b", "ord-1", NOW + timedelta(minutes=2)))
        reservations.add(reservation("res-a", "ord-2", NOW + timedelta(minutes=2)))
        reservations.add(reservation("res-c", "ord-3", NOW))
        reservations.add(reservation("res-late", "ord-4", NOW + timedelta(minutes=2, microseconds=1)))
        reservations.add(reservation("res-gone", "ord-5", NOW))
        reservations.update(reservation("res-gone", "ord-5").release())

        due = reservations.due_for_expiry(NOW + TTL + timedelta(minutes=2))

        assert [r.id for r in due] == ["res-c", "res-a", "res-b"]
        assert all(r.status is ReservationStatus.ACTIVE for r in due)
