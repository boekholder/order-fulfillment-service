from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from datetime import datetime

from order_fulfillment.domain.common.events import DomainEvent
from order_fulfillment.persistence.database import format_timestamp, parse_timestamp

_ENTRY_COLUMNS = "id, event_type, aggregate_id, occurred_at, payload, attempts, last_error, next_attempt_at, dead_at"


@dataclass(frozen=True, slots=True)
class OutboxEntry:
    """An event in the outbox and how its dispatch went so far.

    ``attempts`` counts failed dispatch attempts. A dead entry has failed for good and waits to be requeued by hand.
    """

    id: int
    event: DomainEvent
    attempts: int = 0
    last_error: str | None = None
    next_attempt_at: datetime | None = None
    dead_at: datetime | None = None


class OutboxRepository:
    """Events waiting to be dispatched. ``id`` is assigned on append and defines the dispatch order."""

    def __init__(self, connection: sqlite3.Connection) -> None:
        self._connection = connection

    def append(self, event: DomainEvent) -> int:
        cursor = self._connection.execute(
            "INSERT INTO outbox (event_type, aggregate_id, occurred_at, payload) VALUES (?, ?, ?, ?)",
            (
                event.event_type,
                event.aggregate_id,
                format_timestamp(event.occurred_at),
                json.dumps(event.payload, sort_keys=True),
            ),
        )
        assert cursor.lastrowid is not None
        return cursor.lastrowid

    def get(self, entry_id: int) -> OutboxEntry | None:
        row = self._connection.execute(f"SELECT {_ENTRY_COLUMNS} FROM outbox WHERE id = ?", (entry_id,)).fetchone()
        return None if row is None else _to_entry(row)

    def pending(self, limit: int = 100) -> list[OutboxEntry]:
        """Entries not dispatched yet, including those waiting for a retry and dead ones."""
        rows = self._connection.execute(
            f"SELECT {_ENTRY_COLUMNS} FROM outbox WHERE dispatched_at IS NULL ORDER BY id LIMIT ?",
            (limit,),
        ).fetchall()
        return [_to_entry(row) for row in rows]

    def due(self, now: datetime, after_id: int, limit: int) -> list[OutboxEntry]:
        """Entries after ``after_id`` that may be dispatched now: neither dispatched nor dead, and not waiting."""
        rows = self._connection.execute(
            f"SELECT {_ENTRY_COLUMNS} FROM outbox "
            "WHERE dispatched_at IS NULL AND dead_at IS NULL AND (next_attempt_at IS NULL OR next_attempt_at <= ?) "
            "AND id > ? ORDER BY id LIMIT ?",
            (format_timestamp(now), after_id, limit),
        ).fetchall()
        return [_to_entry(row) for row in rows]

    def has_open_before(self, entry: OutboxEntry) -> bool:
        """Whether an earlier event of the same aggregate has not been dispatched yet, whatever the reason."""
        row = self._connection.execute(
            "SELECT 1 FROM outbox WHERE aggregate_id = ? AND id < ? AND dispatched_at IS NULL LIMIT 1",
            (entry.event.aggregate_id, entry.id),
        ).fetchone()
        return row is not None

    def dead(self) -> list[OutboxEntry]:
        rows = self._connection.execute(
            f"SELECT {_ENTRY_COLUMNS} FROM outbox WHERE dead_at IS NOT NULL ORDER BY id"
        ).fetchall()
        return [_to_entry(row) for row in rows]

    def delivered_handlers(self, entry_id: int) -> set[str]:
        rows = self._connection.execute(
            "SELECT handler FROM outbox_deliveries WHERE outbox_id = ?", (entry_id,)
        ).fetchall()
        return {row["handler"] for row in rows}

    def record_delivery(self, entry_id: int, handler: str, now: datetime) -> None:
        self._connection.execute(
            "INSERT INTO outbox_deliveries (outbox_id, handler, delivered_at) VALUES (?, ?, ?)",
            (entry_id, handler, format_timestamp(now)),
        )

    def mark_dispatched(self, entry_id: int, now: datetime) -> None:
        self._connection.execute(
            "UPDATE outbox SET dispatched_at = ?, next_attempt_at = NULL WHERE id = ?",
            (format_timestamp(now), entry_id),
        )

    def record_failure(
        self, entry_id: int, error: str, next_attempt_at: datetime | None, dead_at: datetime | None
    ) -> None:
        """Counts a failed attempt; the entry either waits until ``next_attempt_at`` or is dead from ``dead_at``."""
        self._connection.execute(
            "UPDATE outbox SET attempts = attempts + 1, last_error = ?, next_attempt_at = ?, dead_at = ? WHERE id = ?",
            (
                error,
                None if next_attempt_at is None else format_timestamp(next_attempt_at),
                None if dead_at is None else format_timestamp(dead_at),
                entry_id,
            ),
        )

    def requeue(self, entry_id: int) -> None:
        """Gives a dead entry a fresh set of attempts; the last error is kept for reference."""
        self._connection.execute(
            "UPDATE outbox SET attempts = 0, next_attempt_at = NULL, dead_at = NULL WHERE id = ?", (entry_id,)
        )


def _to_entry(row: sqlite3.Row) -> OutboxEntry:
    event = DomainEvent(
        event_type=row["event_type"],
        aggregate_id=row["aggregate_id"],
        occurred_at=parse_timestamp(row["occurred_at"]),
        payload=json.loads(row["payload"]),
    )
    next_attempt_at = row["next_attempt_at"]
    dead_at = row["dead_at"]
    return OutboxEntry(
        id=row["id"],
        event=event,
        attempts=row["attempts"],
        last_error=row["last_error"],
        next_attempt_at=None if next_attempt_at is None else parse_timestamp(next_attempt_at),
        dead_at=None if dead_at is None else parse_timestamp(dead_at),
    )
