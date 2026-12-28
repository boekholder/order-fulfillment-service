from __future__ import annotations

import sqlite3
from collections.abc import Collection
from datetime import datetime

from order_fulfillment.domain.inventory import (
    InsufficientStockError,
    Reservation,
    ReservationLine,
    ReservationStatus,
    StockLevel,
    Warehouse,
    WarehouseStock,
)
from order_fulfillment.persistence.database import format_timestamp, parse_timestamp


class StockInconsistencyError(RuntimeError):
    """Stored stock contradicts a reservation, e.g. fewer reserved units than a reservation holds."""


class WarehouseRepository:
    def __init__(self, connection: sqlite3.Connection) -> None:
        self._connection = connection

    def add(self, warehouse: Warehouse) -> None:
        self._connection.execute(
            "INSERT INTO warehouses (code, name, priority) VALUES (?, ?, ?)",
            (warehouse.code, warehouse.name, warehouse.priority),
        )

    def get(self, code: str) -> Warehouse | None:
        row = self._connection.execute("SELECT code, name, priority FROM warehouses WHERE code = ?", (code,)).fetchone()
        return None if row is None else Warehouse(row["code"], row["name"], row["priority"])

    def list_all(self) -> list[Warehouse]:
        rows = self._connection.execute("SELECT code, name, priority FROM warehouses ORDER BY priority, code")
        return [Warehouse(row["code"], row["name"], row["priority"]) for row in rows]


class StockRepository:
    """Stock levels. Every change is a single conditional UPDATE, so concurrent writers cannot oversell."""

    def __init__(self, connection: sqlite3.Connection) -> None:
        self._connection = connection

    def get(self, warehouse_code: str, sku: str) -> StockLevel | None:
        row = self._connection.execute(
            "SELECT warehouse_code, sku, on_hand, reserved FROM stock_levels WHERE warehouse_code = ? AND sku = ?",
            (warehouse_code, sku),
        ).fetchone()
        return None if row is None else _to_stock_level(row)

    def levels_for_sku(self, sku: str) -> list[StockLevel]:
        rows = self._connection.execute(
            "SELECT warehouse_code, sku, on_hand, reserved FROM stock_levels WHERE sku = ? ORDER BY warehouse_code",
            (sku,),
        )
        return [_to_stock_level(row) for row in rows]

    def candidates_for(self, skus: Collection[str]) -> list[WarehouseStock]:
        """Available units of the given SKUs per warehouse, ordered by warehouse priority and code."""
        if not skus:
            return []
        placeholders = ", ".join("?" for _ in skus)
        rows = self._connection.execute(
            "SELECT w.code, w.priority, s.sku, s.on_hand - s.reserved AS available "
            "FROM warehouses w JOIN stock_levels s ON s.warehouse_code = w.code "
            f"WHERE s.sku IN ({placeholders}) "
            "ORDER BY w.priority, w.code, s.sku",
            tuple(sorted(skus)),
        ).fetchall()
        priorities: dict[str, int] = {}
        available: dict[str, dict[str, int]] = {}
        for row in rows:
            priorities[row["code"]] = row["priority"]
            available.setdefault(row["code"], {})[row["sku"]] = row["available"]
        return [WarehouseStock(code, priorities[code], available[code]) for code in priorities]

    def add_on_hand(self, warehouse_code: str, sku: str, quantity: int) -> None:
        self._connection.execute(
            "INSERT INTO stock_levels (warehouse_code, sku, on_hand, reserved) VALUES (?, ?, ?, 0) "
            "ON CONFLICT (warehouse_code, sku) DO UPDATE SET on_hand = on_hand + excluded.on_hand",
            (warehouse_code, sku, quantity),
        )

    def reserve(self, warehouse_code: str, sku: str, quantity: int) -> None:
        cursor = self._connection.execute(
            "UPDATE stock_levels SET reserved = reserved + ? "
            "WHERE warehouse_code = ? AND sku = ? AND on_hand - reserved >= ?",
            (quantity, warehouse_code, sku, quantity),
        )
        if cursor.rowcount != 1:
            level = self.get(warehouse_code, sku)
            raise InsufficientStockError(sku, quantity, 0 if level is None else level.available)

    def release(self, warehouse_code: str, sku: str, quantity: int) -> None:
        cursor = self._connection.execute(
            "UPDATE stock_levels SET reserved = reserved - ? WHERE warehouse_code = ? AND sku = ? AND reserved >= ?",
            (quantity, warehouse_code, sku, quantity),
        )
        if cursor.rowcount != 1:
            raise StockInconsistencyError(f"cannot release {quantity} of {sku!r} in {warehouse_code!r}")

    def consume(self, warehouse_code: str, sku: str, quantity: int) -> None:
        """Removes reserved units that leave the warehouse."""
        cursor = self._connection.execute(
            "UPDATE stock_levels SET on_hand = on_hand - ?, reserved = reserved - ? "
            "WHERE warehouse_code = ? AND sku = ? AND reserved >= ? AND on_hand >= ?",
            (quantity, quantity, warehouse_code, sku, quantity, quantity),
        )
        if cursor.rowcount != 1:
            raise StockInconsistencyError(f"cannot consume {quantity} of {sku!r} in {warehouse_code!r}")


class ReservationRepository:
    def __init__(self, connection: sqlite3.Connection) -> None:
        self._connection = connection

    def add(self, reservation: Reservation) -> None:
        self._connection.execute(
            "INSERT INTO reservations (id, order_ref, status, created_at, expires_at) VALUES (?, ?, ?, ?, ?)",
            (
                reservation.id,
                reservation.order_ref,
                reservation.status.value,
                format_timestamp(reservation.created_at),
                format_timestamp(reservation.expires_at),
            ),
        )
        self._connection.executemany(
            "INSERT INTO reservation_lines (reservation_id, line_no, sku, warehouse_code, quantity, fulfilled) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            [
                (reservation.id, line_no, line.sku, line.warehouse_code, line.quantity, int(line.fulfilled))
                for line_no, line in enumerate(reservation.lines, start=1)
            ],
        )

    def get(self, reservation_id: str) -> Reservation | None:
        row = self._connection.execute(
            "SELECT id, order_ref, status, created_at, expires_at FROM reservations WHERE id = ?",
            (reservation_id,),
        ).fetchone()
        return None if row is None else self._to_reservation(row)

    def update(self, reservation: Reservation) -> None:
        """Stores the status and which lines have been fulfilled; lines are never added or removed."""
        self._connection.execute(
            "UPDATE reservations SET status = ? WHERE id = ?", (reservation.status.value, reservation.id)
        )
        self._connection.executemany(
            "UPDATE reservation_lines SET fulfilled = ? WHERE reservation_id = ? AND line_no = ?",
            [(int(line.fulfilled), reservation.id, line_no) for line_no, line in enumerate(reservation.lines, start=1)],
        )

    def holding_stock_for_order(self, order_ref: str) -> Reservation | None:
        """The reservation that still sets stock aside for the order, active or confirmed."""
        row = self._connection.execute(
            "SELECT id, order_ref, status, created_at, expires_at FROM reservations "
            "WHERE order_ref = ? AND status IN ('ACTIVE', 'CONFIRMED') ORDER BY created_at, id LIMIT 1",
            (order_ref,),
        ).fetchone()
        return None if row is None else self._to_reservation(row)

    def due_for_expiry(self, now: datetime) -> list[Reservation]:
        rows = self._connection.execute(
            "SELECT id, order_ref, status, created_at, expires_at FROM reservations "
            "WHERE status = 'ACTIVE' AND expires_at <= ? ORDER BY expires_at, id",
            (format_timestamp(now),),
        ).fetchall()
        return [self._to_reservation(row) for row in rows]

    def _to_reservation(self, row: sqlite3.Row) -> Reservation:
        lines = self._connection.execute(
            "SELECT sku, warehouse_code, quantity, fulfilled FROM reservation_lines WHERE reservation_id = ? "
            "ORDER BY line_no",
            (row["id"],),
        )
        return Reservation(
            id=row["id"],
            order_ref=row["order_ref"],
            status=ReservationStatus(row["status"]),
            lines=tuple(
                ReservationLine(line["sku"], line["warehouse_code"], line["quantity"], bool(line["fulfilled"]))
                for line in lines
            ),
            created_at=parse_timestamp(row["created_at"]),
            expires_at=parse_timestamp(row["expires_at"]),
        )


def _to_stock_level(row: sqlite3.Row) -> StockLevel:
    return StockLevel(row["warehouse_code"], row["sku"], row["on_hand"], row["reserved"])
