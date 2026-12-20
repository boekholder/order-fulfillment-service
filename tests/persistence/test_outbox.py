import sqlite3
from datetime import UTC, datetime, timedelta

from order_fulfillment.domain.common import DomainEvent
from order_fulfillment.persistence.outbox import OutboxRepository

NOW = datetime(2026, 3, 2, 9, 30, tzinfo=UTC)


def event(aggregate_id: str, minutes: int = 0) -> DomainEvent:
    return DomainEvent(
        "inventory.stock_reserved",
        aggregate_id,
        NOW + timedelta(minutes=minutes),
        {"lines": [{"sku": "CHAIR", "quantity": 3}], "order_ref": "ord-9"},
    )


def test_append_returns_increasing_ids(connection: sqlite3.Connection) -> None:
    outbox = OutboxRepository(connection)

    first = outbox.append(event("res-1"))
    second = outbox.append(event("res-2"))

    assert second > first


def test_pending_returns_appended_event_with_all_fields_restored(connection: sqlite3.Connection) -> None:
    outbox = OutboxRepository(connection)
    original = event("res-1", minutes=7)
    entry_id = outbox.append(original)

    [entry] = outbox.pending()

    assert entry.id == entry_id
    assert entry.event == original


def test_pending_lists_events_in_append_order_not_by_occurrence_time(connection: sqlite3.Connection) -> None:
    outbox = OutboxRepository(connection)
    outbox.append(event("res-late", minutes=9))
    outbox.append(event("res-early", minutes=2))
    outbox.append(event("res-mid", minutes=5))

    assert [entry.event.aggregate_id for entry in outbox.pending()] == ["res-late", "res-early", "res-mid"]


def test_pending_honours_limit_and_skips_dispatched_entries(connection: sqlite3.Connection) -> None:
    outbox = OutboxRepository(connection)
    first = outbox.append(event("res-1"))
    for name in ("res-2", "res-3", "res-4"):
        outbox.append(event(name))
    connection.execute("UPDATE outbox SET dispatched_at = '2026-03-02T09:31:00.000000Z' WHERE id = ?", (first,))

    assert [entry.event.aggregate_id for entry in outbox.pending(limit=2)] == ["res-2", "res-3"]
