from __future__ import annotations

import sqlite3
from datetime import date

from order_fulfillment.domain.common import Money
from order_fulfillment.domain.shipping import ParcelWeight, Shipment, ShipmentLine, ShipmentStatus
from order_fulfillment.persistence.database import format_timestamp, parse_timestamp

_SHIPMENT_COLUMNS = (
    "id, order_id, warehouse_code, zone_code, status, actual_grams, volumetric_grams, cost_cents, currency, "
    "dispatched_at, dispatch_date, promised_date, delivered_at"
)


class ShipmentRepository:
    """Shipments with their lines and route. Lines and route never change; only the delivery is recorded later."""

    def __init__(self, connection: sqlite3.Connection) -> None:
        self._connection = connection

    def add(self, shipment: Shipment) -> None:
        self._connection.execute(
            f"INSERT INTO shipments ({_SHIPMENT_COLUMNS}) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                shipment.id,
                shipment.order_id,
                shipment.warehouse_code,
                shipment.zone_code,
                shipment.status.value,
                shipment.weight.actual_grams,
                shipment.weight.volumetric_grams,
                shipment.cost.cents,
                shipment.cost.currency,
                format_timestamp(shipment.dispatched_at),
                shipment.dispatch_date.isoformat(),
                shipment.promised_date.isoformat(),
                None if shipment.delivered_at is None else format_timestamp(shipment.delivered_at),
            ),
        )
        self._connection.executemany(
            "INSERT INTO shipment_lines (shipment_id, line_no, sku, quantity) VALUES (?, ?, ?, ?)",
            [(shipment.id, line_no, line.sku, line.quantity) for line_no, line in enumerate(shipment.lines, start=1)],
        )
        self._connection.executemany(
            "INSERT INTO shipment_route (shipment_id, position, hub_code) VALUES (?, ?, ?)",
            [(shipment.id, position, hub) for position, hub in enumerate(shipment.route, start=1)],
        )

    def get(self, shipment_id: str) -> Shipment | None:
        row = self._connection.execute(
            f"SELECT {_SHIPMENT_COLUMNS} FROM shipments WHERE id = ?", (shipment_id,)
        ).fetchone()
        return None if row is None else self._to_shipment(row)

    def for_order(self, order_id: str) -> list[Shipment]:
        """The order's shipments in the order they were dispatched."""
        rows = self._connection.execute(
            f"SELECT {_SHIPMENT_COLUMNS} FROM shipments WHERE order_id = ? ORDER BY dispatched_at, id", (order_id,)
        ).fetchall()
        return [self._to_shipment(row) for row in rows]

    def update(self, shipment: Shipment) -> None:
        self._connection.execute(
            "UPDATE shipments SET status = ?, delivered_at = ? WHERE id = ?",
            (
                shipment.status.value,
                None if shipment.delivered_at is None else format_timestamp(shipment.delivered_at),
                shipment.id,
            ),
        )

    def _to_shipment(self, row: sqlite3.Row) -> Shipment:
        lines = self._connection.execute(
            "SELECT sku, quantity FROM shipment_lines WHERE shipment_id = ? ORDER BY line_no", (row["id"],)
        )
        route = self._connection.execute(
            "SELECT hub_code FROM shipment_route WHERE shipment_id = ? ORDER BY position", (row["id"],)
        )
        delivered_at = row["delivered_at"]
        return Shipment(
            id=row["id"],
            order_id=row["order_id"],
            warehouse_code=row["warehouse_code"],
            zone_code=row["zone_code"],
            status=ShipmentStatus(row["status"]),
            lines=tuple(ShipmentLine(line["sku"], line["quantity"]) for line in lines),
            weight=ParcelWeight(row["actual_grams"], row["volumetric_grams"]),
            route=tuple(hub["hub_code"] for hub in route),
            cost=Money(row["cost_cents"], row["currency"]),
            dispatched_at=parse_timestamp(row["dispatched_at"]),
            dispatch_date=date.fromisoformat(row["dispatch_date"]),
            promised_date=date.fromisoformat(row["promised_date"]),
            delivered_at=None if delivered_at is None else parse_timestamp(delivered_at),
        )
