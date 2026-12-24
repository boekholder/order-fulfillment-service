from __future__ import annotations

import sqlite3

from order_fulfillment.domain.common import Money
from order_fulfillment.domain.payments import (
    ConcurrentPaymentUpdateError,
    Payment,
    PaymentLine,
    PaymentStatus,
    Refund,
    RefundLine,
    RefundReason,
)
from order_fulfillment.persistence.database import format_timestamp, parse_timestamp

_PAYMENT_COLUMNS = (
    "id, order_id, status, currency, amount_cents, idempotency_key, gateway_reference, decline_reason, "
    "created_at, updated_at, version"
)


class PaymentRepository:
    """Payments with their lines and refunds. Lines and refunds are never changed once written."""

    def __init__(self, connection: sqlite3.Connection) -> None:
        self._connection = connection

    def add(self, payment: Payment) -> None:
        self._connection.execute(
            f"INSERT INTO payments ({_PAYMENT_COLUMNS}) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                payment.id,
                payment.order_id,
                payment.status.value,
                payment.currency,
                payment.amount.cents,
                payment.idempotency_key,
                payment.gateway_reference,
                payment.decline_reason,
                format_timestamp(payment.created_at),
                format_timestamp(payment.updated_at),
                payment.version,
            ),
        )
        self._connection.executemany(
            "INSERT INTO payment_lines (payment_id, line_no, amount_cents) VALUES (?, ?, ?)",
            [(payment.id, line.line_no, line.amount.cents) for line in payment.lines],
        )
        for refund in payment.refunds:
            self.add_refund(payment.id, refund)

    def add_refund(self, payment_id: str, refund: Refund) -> None:
        self._connection.execute(
            "INSERT INTO refunds (id, payment_id, amount_cents, reason, idempotency_key, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (
                refund.id,
                payment_id,
                refund.amount.cents,
                refund.reason.value,
                refund.idempotency_key,
                format_timestamp(refund.created_at),
            ),
        )
        self._connection.executemany(
            "INSERT INTO refund_lines (refund_id, line_no, amount_cents) VALUES (?, ?, ?)",
            [(refund.id, line.line_no, line.amount.cents) for line in refund.lines],
        )

    def update(self, payment: Payment, expected_version: int) -> None:
        """Stores a changed payment header, but only if the stored version is still the one the change was based on."""
        cursor = self._connection.execute(
            "UPDATE payments SET status = ?, updated_at = ?, version = ? WHERE id = ? AND version = ?",
            (
                payment.status.value,
                format_timestamp(payment.updated_at),
                payment.version,
                payment.id,
                expected_version,
            ),
        )
        if cursor.rowcount != 1:
            raise ConcurrentPaymentUpdateError(payment.id)

    def get(self, payment_id: str) -> Payment | None:
        row = self._connection.execute(
            f"SELECT {_PAYMENT_COLUMNS} FROM payments WHERE id = ?", (payment_id,)
        ).fetchone()
        return None if row is None else self._to_payment(row)

    def by_idempotency_key(self, idempotency_key: str) -> Payment | None:
        row = self._connection.execute(
            f"SELECT {_PAYMENT_COLUMNS} FROM payments WHERE idempotency_key = ?", (idempotency_key,)
        ).fetchone()
        return None if row is None else self._to_payment(row)

    def for_order(self, order_id: str) -> list[Payment]:
        """All attempts to pay the order, oldest first."""
        rows = self._connection.execute(
            f"SELECT {_PAYMENT_COLUMNS} FROM payments WHERE order_id = ? ORDER BY created_at, id", (order_id,)
        ).fetchall()
        return [self._to_payment(row) for row in rows]

    def captured_for_order(self, order_id: str) -> Payment | None:
        """The payment that took the order's money, whether or not it has been refunded since."""
        row = self._connection.execute(
            f"SELECT {_PAYMENT_COLUMNS} FROM payments WHERE order_id = ? AND status <> 'DECLINED'", (order_id,)
        ).fetchone()
        return None if row is None else self._to_payment(row)

    def refund_by_idempotency_key(self, idempotency_key: str) -> tuple[str, Refund] | None:
        """The refund made under the key and the id of the payment it belongs to."""
        row = self._connection.execute(
            "SELECT r.id, r.payment_id, r.amount_cents, r.reason, r.idempotency_key, r.created_at, p.currency "
            "FROM refunds r JOIN payments p ON p.id = r.payment_id WHERE r.idempotency_key = ?",
            (idempotency_key,),
        ).fetchone()
        return None if row is None else (row["payment_id"], self._to_refund(row, row["currency"]))

    def _to_payment(self, row: sqlite3.Row) -> Payment:
        currency = row["currency"]
        line_rows = self._connection.execute(
            "SELECT line_no, amount_cents FROM payment_lines WHERE payment_id = ? ORDER BY line_no", (row["id"],)
        ).fetchall()
        refund_rows = self._connection.execute(
            "SELECT id, amount_cents, reason, idempotency_key, created_at FROM refunds "
            "WHERE payment_id = ? ORDER BY created_at, id",
            (row["id"],),
        ).fetchall()
        return Payment(
            id=row["id"],
            order_id=row["order_id"],
            status=PaymentStatus(row["status"]),
            amount=Money(row["amount_cents"], currency),
            lines=tuple(PaymentLine(line["line_no"], Money(line["amount_cents"], currency)) for line in line_rows),
            idempotency_key=row["idempotency_key"],
            created_at=parse_timestamp(row["created_at"]),
            updated_at=parse_timestamp(row["updated_at"]),
            gateway_reference=row["gateway_reference"],
            decline_reason=row["decline_reason"],
            refunds=tuple(self._to_refund(refund, currency) for refund in refund_rows),
            version=row["version"],
        )

    def _to_refund(self, row: sqlite3.Row, currency: str) -> Refund:
        line_rows = self._connection.execute(
            "SELECT line_no, amount_cents FROM refund_lines WHERE refund_id = ? ORDER BY line_no", (row["id"],)
        ).fetchall()
        return Refund(
            id=row["id"],
            amount=Money(row["amount_cents"], currency),
            reason=RefundReason(row["reason"]),
            idempotency_key=row["idempotency_key"],
            created_at=parse_timestamp(row["created_at"]),
            lines=tuple(RefundLine(line["line_no"], Money(line["amount_cents"], currency)) for line in line_rows),
        )
