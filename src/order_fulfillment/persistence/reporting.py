from __future__ import annotations

import sqlite3
from datetime import date, datetime

from order_fulfillment.domain.common import Money
from order_fulfillment.domain.reporting import Booking, CategoryFigures, CouponSales, Delivery
from order_fulfillment.persistence.database import format_timestamp, parse_timestamp

_CAPTURED_IN_WINDOW = "pay.status <> 'DECLINED' AND pay.currency = ? AND pay.created_at >= ? AND pay.created_at < ?"
"""Payments that took money in the window, whether or not it has been given back since."""

_LINE_CATEGORY = (
    "LEFT JOIN variants v ON v.sku = l.sku "
    "LEFT JOIN products p ON p.code = v.product_code "
    "LEFT JOIN bundles b ON b.sku = l.sku"
)
"""Finds the category of an order line ``l``: a variant is filed under its product's, a bundle under its own."""


class ReportingQueries:
    """Read-only aggregations over orders, payments and shipments.

    Every query covers the instants from ``start`` (included) to ``end`` (excluded) and the orders in one currency.
    """

    def __init__(self, connection: sqlite3.Connection) -> None:
        self._connection = connection

    def captured_payments(self, currency: str, start: datetime, end: datetime) -> list[Booking]:
        """Every payment captured in the window with its full amount, oldest first."""
        rows = self._connection.execute(
            f"SELECT pay.created_at, pay.amount_cents FROM payments pay WHERE {_CAPTURED_IN_WINDOW} "
            "ORDER BY pay.created_at, pay.id",
            (currency, *_bounds(start, end)),
        ).fetchall()
        return [Booking(parse_timestamp(row["created_at"]), Money(row["amount_cents"], currency)) for row in rows]

    def refunds(self, currency: str, start: datetime, end: datetime) -> list[Booking]:
        """Every refund made in the window, oldest first, whenever its payment was captured."""
        rows = self._connection.execute(
            "SELECT r.created_at, r.amount_cents FROM refunds r JOIN payments pay ON pay.id = r.payment_id "
            "WHERE pay.currency = ? AND r.created_at >= ? AND r.created_at < ? ORDER BY r.created_at, r.id",
            (currency, *_bounds(start, end)),
        ).fetchall()
        return [Booking(parse_timestamp(row["created_at"]), Money(row["amount_cents"], currency)) for row in rows]

    def payment_totals(self, currency: str, start: datetime, end: datetime) -> tuple[int, Money]:
        """How many payments were captured in the window, and their amount."""
        row = self._connection.execute(
            f"SELECT COUNT(*) AS payments, COALESCE(SUM(pay.amount_cents), 0) AS amount_cents "
            f"FROM payments pay WHERE {_CAPTURED_IN_WINDOW}",
            (currency, *_bounds(start, end)),
        ).fetchone()
        return row["payments"], Money(row["amount_cents"], currency)

    def category_figures(self, currency: str, start: datetime, end: datetime) -> dict[str, CategoryFigures]:
        """Per category, the items filed directly under it: sold with payments captured, or refunded, in the window.

        Units and sales come from the paid order lines, refunds from the refund lines; both are added up separately,
        so an order line that was refunded several times still counts its units and its price once.
        """
        sold = self._connection.execute(
            "SELECT COALESCE(p.category_code, b.category_code) AS category_code, "
            "SUM(l.quantity) AS units, SUM(pl.amount_cents) AS sales_cents "
            "FROM payments pay "
            "JOIN payment_lines pl ON pl.payment_id = pay.id "
            "JOIN order_lines l ON l.order_id = pay.order_id AND l.line_no = pl.line_no "
            f"{_LINE_CATEGORY} WHERE {_CAPTURED_IN_WINDOW} GROUP BY 1",
            (currency, *_bounds(start, end)),
        ).fetchall()
        refunded = self._connection.execute(
            "SELECT COALESCE(p.category_code, b.category_code) AS category_code, SUM(rl.amount_cents) AS refund_cents "
            "FROM refunds r "
            "JOIN payments pay ON pay.id = r.payment_id "
            "JOIN refund_lines rl ON rl.refund_id = r.id "
            "JOIN order_lines l ON l.order_id = pay.order_id AND l.line_no = rl.line_no "
            f"{_LINE_CATEGORY} WHERE pay.currency = ? AND r.created_at >= ? AND r.created_at < ? GROUP BY 1",
            (currency, *_bounds(start, end)),
        ).fetchall()

        figures: dict[str, CategoryFigures] = {}
        for row in sold:
            figures[row["category_code"]] = CategoryFigures(
                row["units"], Money(row["sales_cents"], currency), Money.zero(currency)
            )
        for row in refunded:
            refunds = CategoryFigures(0, Money.zero(currency), Money(row["refund_cents"], currency))
            figures[row["category_code"]] = figures.get(row["category_code"], CategoryFigures.zero(currency)) + refunds
        return figures

    def coupon_sales(self, currency: str, start: datetime, end: datetime) -> list[CouponSales]:
        """Payments captured in the window grouped by the coupon of their order; orders without a coupon come last."""
        rows = self._connection.execute(
            "SELECT o.coupon_code, COUNT(*) AS orders, SUM(pay.amount_cents) AS sales_cents, "
            "SUM(d.discount_cents) AS discount_cents "
            "FROM payments pay "
            "JOIN orders o ON o.id = pay.order_id "
            "JOIN (SELECT order_id, SUM(line_discount_cents + order_discount_cents) AS discount_cents "
            "      FROM order_lines GROUP BY order_id) d ON d.order_id = o.id "
            f"WHERE {_CAPTURED_IN_WINDOW} "
            "GROUP BY o.coupon_code ORDER BY o.coupon_code IS NULL, o.coupon_code",
            (currency, *_bounds(start, end)),
        ).fetchall()
        return [
            CouponSales(
                coupon_code=row["coupon_code"],
                orders=row["orders"],
                sales=Money(row["sales_cents"], currency),
                discount=Money(row["discount_cents"], currency),
            )
            for row in rows
        ]

    def order_counts(self, currency: str, start: datetime, end: datetime) -> tuple[int, int]:
        """How many orders were placed in the window, and how many of them have been cancelled since."""
        row = self._connection.execute(
            "SELECT COUNT(*) AS placed, COALESCE(SUM(status = 'CANCELLED'), 0) AS cancelled FROM orders "
            "WHERE currency = ? AND placed_at >= ? AND placed_at < ?",
            (currency, *_bounds(start, end)),
        ).fetchone()
        return row["placed"], row["cancelled"]

    def dispatched_shipments(self, currency: str, start: datetime, end: datetime) -> int:
        row = self._connection.execute(
            "SELECT COUNT(*) AS shipments FROM shipments s JOIN orders o ON o.id = s.order_id "
            "WHERE o.currency = ? AND s.dispatched_at >= ? AND s.dispatched_at < ?",
            (currency, *_bounds(start, end)),
        ).fetchone()
        shipments: int = row["shipments"]
        return shipments

    def deliveries(self, currency: str, start: datetime, end: datetime) -> list[Delivery]:
        """The parcels that left in the window and have arrived, with the time zone of the warehouse they left from."""
        rows = self._connection.execute(
            "SELECT s.promised_date, s.delivered_at, d.time_zone FROM shipments s "
            "JOIN orders o ON o.id = s.order_id "
            "JOIN dispatch_points d ON d.warehouse_code = s.warehouse_code "
            "WHERE o.currency = ? AND s.dispatched_at >= ? AND s.dispatched_at < ? AND s.status = 'DELIVERED' "
            "ORDER BY s.dispatched_at, s.id",
            (currency, *_bounds(start, end)),
        ).fetchall()
        return [
            Delivery(date.fromisoformat(row["promised_date"]), parse_timestamp(row["delivered_at"]), row["time_zone"])
            for row in rows
        ]


def _bounds(start: datetime, end: datetime) -> tuple[str, str]:
    return format_timestamp(start), format_timestamp(end)
