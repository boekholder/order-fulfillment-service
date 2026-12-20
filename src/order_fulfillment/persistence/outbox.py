from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass

from order_fulfillment.domain.common.events import DomainEvent
from order_fulfillment.persistence.database import format_timestamp, parse_timestamp


@dataclass(frozen=True, slots=True)
class OutboxEntry:
    id: int
    event: DomainEvent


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

    def pending(self, limit: int = 100) -> list[OutboxEntry]:
        rows = self._connection.execute(
            "SELECT id, event_type, aggregate_id, occurred_at, payload FROM outbox "
            "WHERE dispatched_at IS NULL ORDER BY id LIMIT ?",
            (limit,),
        ).fetchall()
        return [_to_entry(row) for row in rows]


def _to_entry(row: sqlite3.Row) -> OutboxEntry:
    event = DomainEvent(
        event_type=row["event_type"],
        aggregate_id=row["aggregate_id"],
        occurred_at=parse_timestamp(row["occurred_at"]),
        payload=json.loads(row["payload"]),
    )
    return OutboxEntry(row["id"], event)
