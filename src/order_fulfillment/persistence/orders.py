from __future__ import annotations

import sqlite3

from order_fulfillment.domain.common import Money
from order_fulfillment.domain.orders import (
    CancellationReason,
    ConcurrentOrderUpdateError,
    LinePart,
    Order,
    OrderLine,
    OrderStatus,
)
from order_fulfillment.persistence.database import format_timestamp, parse_timestamp

_ORDER_COLUMNS = (
    "id, status, currency, coupon_code, reservation_id, destination, placed_at, updated_at, version, "
    "cancellation_reason"
)


class OrderRepository:
    """Orders with their lines. Prices never change after the order is placed; updates change the header and the
    shipped quantities of the line parts."""

    def __init__(self, connection: sqlite3.Connection) -> None:
        self._connection = connection

    def add(self, order: Order) -> None:
        self._connection.execute(
            f"INSERT INTO orders ({_ORDER_COLUMNS}) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                order.id,
                order.status.value,
                order.currency,
                order.coupon_code,
                order.reservation_id,
                order.destination,
                format_timestamp(order.placed_at),
                format_timestamp(order.updated_at),
                order.version,
                None if order.cancellation_reason is None else order.cancellation_reason.value,
            ),
        )
        self._connection.executemany(
            "INSERT INTO order_lines (order_id, line_no, sku, quantity, unit_price_cents, line_discount_cents, "
            "order_discount_cents, tax_rate_bp, tax_cents) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [
                (
                    order.id,
                    line.line_no,
                    line.sku,
                    line.quantity,
                    line.unit_price.cents,
                    line.line_discount.cents,
                    line.order_discount.cents,
                    line.tax_rate_bp,
                    line.tax.cents,
                )
                for line in order.lines
            ],
        )
        self._connection.executemany(
            "INSERT INTO order_line_parts (order_id, line_no, sku, quantity, shipped) VALUES (?, ?, ?, ?, ?)",
            [
                (order.id, line.line_no, part.sku, part.quantity, part.shipped)
                for line in order.lines
                for part in line.parts
            ],
        )

    def get(self, order_id: str) -> Order | None:
        row = self._connection.execute(f"SELECT {_ORDER_COLUMNS} FROM orders WHERE id = ?", (order_id,)).fetchone()
        return None if row is None else self._to_order(row)

    def update(self, order: Order, expected_version: int) -> None:
        """Stores a changed order, but only if the stored version is still the one the change was based on."""
        cursor = self._connection.execute(
            "UPDATE orders SET status = ?, updated_at = ?, version = ?, cancellation_reason = ? "
            "WHERE id = ? AND version = ?",
            (
                order.status.value,
                format_timestamp(order.updated_at),
                order.version,
                None if order.cancellation_reason is None else order.cancellation_reason.value,
                order.id,
                expected_version,
            ),
        )
        if cursor.rowcount != 1:
            raise ConcurrentOrderUpdateError(order.id)
        self._connection.executemany(
            "UPDATE order_line_parts SET shipped = ? WHERE order_id = ? AND line_no = ? AND sku = ?",
            [(part.shipped, order.id, line.line_no, part.sku) for line in order.lines for part in line.parts],
        )

    def list(self, status: OrderStatus | None = None) -> list[Order]:
        """Orders in the order they were placed, optionally only those in one status."""
        if status is None:
            rows = self._connection.execute(f"SELECT {_ORDER_COLUMNS} FROM orders ORDER BY placed_at, id").fetchall()
        else:
            rows = self._connection.execute(
                f"SELECT {_ORDER_COLUMNS} FROM orders WHERE status = ? ORDER BY placed_at, id", (status.value,)
            ).fetchall()
        return [self._to_order(row) for row in rows]

    def _to_order(self, row: sqlite3.Row) -> Order:
        currency = row["currency"]
        line_rows = self._connection.execute(
            "SELECT line_no, sku, quantity, unit_price_cents, line_discount_cents, order_discount_cents, tax_rate_bp, "
            "tax_cents FROM order_lines WHERE order_id = ? ORDER BY line_no",
            (row["id"],),
        )
        parts: dict[int, list[LinePart]] = {}
        for part in self._connection.execute(
            "SELECT line_no, sku, quantity, shipped FROM order_line_parts WHERE order_id = ? ORDER BY line_no, sku",
            (row["id"],),
        ):
            parts.setdefault(part["line_no"], []).append(LinePart(part["sku"], part["quantity"], part["shipped"]))
        lines = tuple(
            OrderLine(
                line_no=line["line_no"],
                sku=line["sku"],
                quantity=line["quantity"],
                unit_price=Money(line["unit_price_cents"], currency),
                line_discount=Money(line["line_discount_cents"], currency),
                order_discount=Money(line["order_discount_cents"], currency),
                tax_rate_bp=line["tax_rate_bp"],
                tax=Money(line["tax_cents"], currency),
                parts=tuple(parts.get(line["line_no"], ())),
            )
            for line in line_rows
        )
        reason = row["cancellation_reason"]
        return Order(
            id=row["id"],
            status=OrderStatus(row["status"]),
            currency=currency,
            coupon_code=row["coupon_code"],
            lines=lines,
            reservation_id=row["reservation_id"],
            destination=row["destination"],
            placed_at=parse_timestamp(row["placed_at"]),
            updated_at=parse_timestamp(row["updated_at"]),
            version=row["version"],
            cancellation_reason=None if reason is None else CancellationReason(reason),
        )
