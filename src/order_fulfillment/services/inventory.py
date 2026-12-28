from __future__ import annotations

import sqlite3
from collections.abc import Sequence
from datetime import datetime, timedelta

from order_fulfillment.domain.common import Clock, IdGenerator
from order_fulfillment.domain.inventory import (
    DuplicateReservationError,
    DuplicateWarehouseError,
    RequestedItem,
    Reservation,
    ReservationLine,
    ReservationNotFoundError,
    StockLevel,
    UnknownWarehouseError,
    Warehouse,
    allocate,
    requested_quantities,
    require_positive_quantity,
    require_sku,
)
from order_fulfillment.domain.inventory import events as inventory_events
from order_fulfillment.persistence.database import transaction
from order_fulfillment.persistence.inventory import ReservationRepository, StockRepository, WarehouseRepository
from order_fulfillment.persistence.outbox import OutboxRepository

DEFAULT_RESERVATION_TTL = timedelta(minutes=15)


class InventoryService:
    """Use cases around warehouses, stock and reservations. Each public method is one transaction."""

    def __init__(
        self,
        connection: sqlite3.Connection,
        clock: Clock,
        ids: IdGenerator,
        reservation_ttl: timedelta = DEFAULT_RESERVATION_TTL,
    ) -> None:
        if reservation_ttl <= timedelta(0):
            raise ValueError("reservation_ttl must be positive")
        self._connection = connection
        self._clock = clock
        self._ids = ids
        self._reservation_ttl = reservation_ttl
        self._warehouses = WarehouseRepository(connection)
        self._stock = StockRepository(connection)
        self._reservations = ReservationRepository(connection)
        self._outbox = OutboxRepository(connection)

    def add_warehouse(self, code: str, name: str, priority: int) -> Warehouse:
        warehouse = Warehouse(code, name, priority)
        with transaction(self._connection):
            if self._warehouses.get(code) is not None:
                raise DuplicateWarehouseError(code)
            self._warehouses.add(warehouse)
        return warehouse

    def get_warehouse(self, code: str) -> Warehouse:
        warehouse = self._warehouses.get(code)
        if warehouse is None:
            raise UnknownWarehouseError(code)
        return warehouse

    def list_warehouses(self) -> list[Warehouse]:
        return self._warehouses.list_all()

    def receive_stock(self, warehouse_code: str, sku: str, quantity: int) -> StockLevel:
        require_sku(sku)
        require_positive_quantity(quantity)
        with transaction(self._connection):
            if self._warehouses.get(warehouse_code) is None:
                raise UnknownWarehouseError(warehouse_code)
            self._stock.add_on_hand(warehouse_code, sku, quantity)
            level = self._stock.get(warehouse_code, sku)
            assert level is not None
            self._outbox.append(inventory_events.stock_received(level, quantity, self._clock.now()))
        return level

    def stock_levels(self, sku: str) -> list[StockLevel]:
        require_sku(sku)
        return self._stock.levels_for_sku(sku)

    def reserve(self, order_ref: str, items: Sequence[RequestedItem]) -> Reservation:
        """Reserves stock for an order. Reservations that are due expire first, so their stock counts again."""
        with transaction(self._connection):
            return self.reserve_within_transaction(order_ref, items)

    def reserve_within_transaction(self, order_ref: str, items: Sequence[RequestedItem]) -> Reservation:
        """Like ``reserve``, but as part of a transaction the caller has already opened and will end."""
        self._require_transaction()
        requested = requested_quantities(items)
        now = self._clock.now()
        self._expire_due(now)
        if self._reservations.holding_stock_for_order(order_ref) is not None:
            raise DuplicateReservationError(order_ref)
        lines = allocate(requested, self._stock.candidates_for(requested.keys()))
        for line in lines:
            self._stock.reserve(line.warehouse_code, line.sku, line.quantity)
        reservation = Reservation.create(self._ids.new_id(), order_ref, lines, now, self._reservation_ttl)
        self._reservations.add(reservation)
        self._outbox.append(inventory_events.stock_reserved(reservation))
        return reservation

    def get_reservation(self, reservation_id: str) -> Reservation:
        reservation = self._reservations.get(reservation_id)
        if reservation is None:
            raise ReservationNotFoundError(reservation_id)
        return reservation

    def confirm_within_transaction(self, reservation_id: str) -> Reservation:
        """Holds the reserved stock without a time limit, as part of a transaction the caller has opened.

        Used once the order is paid: from then on the stock must not run out, however long shipping takes.
        """
        self._require_transaction()
        now = self._clock.now()
        confirmed = self.get_reservation(reservation_id).confirm(now)
        self._reservations.update(confirmed)
        self._outbox.append(inventory_events.reservation_confirmed(confirmed, now))
        return confirmed

    def release(self, reservation_id: str) -> Reservation:
        """Gives reserved stock back, e.g. when an order is cancelled; units that already left stay consumed."""
        with transaction(self._connection):
            return self.release_within_transaction(reservation_id)

    def release_within_transaction(self, reservation_id: str) -> Reservation:
        """Like ``release``, but as part of a transaction the caller has already opened and will end."""
        self._require_transaction()
        released = self.get_reservation(reservation_id).release()
        for line in released.open_lines:
            self._stock.release(line.warehouse_code, line.sku, line.quantity)
        self._reservations.update(released)
        self._outbox.append(inventory_events.reservation_released(released, self._clock.now()))
        return released

    def fulfill(self, reservation_id: str) -> Reservation:
        """Takes all units still reserved out of stock when they leave their warehouses."""
        now = self._clock.now()
        with transaction(self._connection):
            current = self.get_reservation(reservation_id)
            return self._fulfill(current.fulfill(now), current.open_lines, now)

    def fulfill_warehouse_within_transaction(self, reservation_id: str, warehouse_code: str) -> Reservation:
        """Takes the units reserved in one warehouse out of stock when they leave it together.

        Runs as part of a transaction the caller has already opened and will end.
        """
        self._require_transaction()
        now = self._clock.now()
        current = self.get_reservation(reservation_id)
        fulfilled = current.fulfill_warehouse(warehouse_code, now)
        return self._fulfill(fulfilled, current.open_lines_in(warehouse_code), now)

    def expire_due_reservations(self) -> list[Reservation]:
        with transaction(self._connection):
            return self._expire_due(self._clock.now())

    def _fulfill(self, fulfilled: Reservation, leaving: Sequence[ReservationLine], now: datetime) -> Reservation:
        for line in leaving:
            self._stock.consume(line.warehouse_code, line.sku, line.quantity)
        self._reservations.update(fulfilled)
        self._outbox.append(inventory_events.reservation_fulfilled(fulfilled, leaving, now))
        return fulfilled

    def _expire_due(self, now: datetime) -> list[Reservation]:
        expired: list[Reservation] = []
        for reservation in self._reservations.due_for_expiry(now):
            ended = reservation.expire(now)
            for line in ended.open_lines:
                self._stock.release(line.warehouse_code, line.sku, line.quantity)
            self._reservations.update(ended)
            self._outbox.append(inventory_events.reservation_expired(ended, now))
            expired.append(ended)
        return expired

    def _require_transaction(self) -> None:
        if not self._connection.in_transaction:
            raise RuntimeError("this operation must run inside an open transaction")
