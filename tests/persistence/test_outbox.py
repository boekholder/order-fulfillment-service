import sqlite3
from datetime import UTC, datetime, timedelta

import pytest

from order_fulfillment.domain.common import DomainEvent
from order_fulfillment.persistence.outbox import OutboxEntry, OutboxRepository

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


def stored(outbox: OutboxRepository, entry_id: int) -> OutboxEntry:
    entry = outbox.get(entry_id)
    assert entry is not None
    return entry


def test_get_returns_entry_with_no_attempts_after_append(connection: sqlite3.Connection) -> None:
    outbox = OutboxRepository(connection)
    entry_id = outbox.append(event("res-1", minutes=3))

    assert outbox.get(entry_id) == OutboxEntry(entry_id, event("res-1", minutes=3))
    assert outbox.get(entry_id + 1) is None


def test_due_skips_dispatched_dead_and_waiting_entries(connection: sqlite3.Connection) -> None:
    outbox = OutboxRepository(connection)
    dispatched = outbox.append(event("res-1"))
    dead = outbox.append(event("res-2"))
    waiting = outbox.append(event("res-3"))
    fresh = outbox.append(event("res-4"))
    outbox.mark_dispatched(dispatched, NOW)
    outbox.record_failure(dead, "boom", None, NOW)
    outbox.record_failure(waiting, "boom", NOW + timedelta(minutes=2), None)

    assert [e.id for e in outbox.due(NOW + timedelta(minutes=2) - timedelta(microseconds=1), 0, 10)] == [fresh]
    assert [e.id for e in outbox.due(NOW + timedelta(minutes=2), 0, 10)] == [waiting, fresh]


def test_due_starts_after_the_given_id_and_honours_limit(connection: sqlite3.Connection) -> None:
    outbox = OutboxRepository(connection)
    ids = [outbox.append(event(f"res-{n}")) for n in range(5)]

    assert [e.id for e in outbox.due(NOW, ids[1], 2)] == [ids[2], ids[3]]


def test_has_open_before_sees_only_earlier_undispatched_events_of_the_same_aggregate(
    connection: sqlite3.Connection,
) -> None:
    outbox = OutboxRepository(connection)
    first = outbox.append(event("ord-1"))
    other = outbox.append(event("ord-2"))
    second = outbox.append(event("ord-1"))
    third = outbox.append(event("ord-1"))

    assert not outbox.has_open_before(stored(outbox, first))
    assert not outbox.has_open_before(stored(outbox, other))
    assert outbox.has_open_before(stored(outbox, second))
    outbox.mark_dispatched(first, NOW)
    assert not outbox.has_open_before(stored(outbox, second))
    assert outbox.has_open_before(stored(outbox, third))


def test_has_open_before_counts_dead_earlier_event_as_open(connection: sqlite3.Connection) -> None:
    outbox = OutboxRepository(connection)
    first = outbox.append(event("ord-1"))
    second = outbox.append(event("ord-1"))
    outbox.record_failure(first, "boom", None, NOW)

    assert outbox.has_open_before(stored(outbox, second))


def test_record_failure_counts_attempts_and_keeps_latest_error(connection: sqlite3.Connection) -> None:
    outbox = OutboxRepository(connection)
    entry_id = outbox.append(event("res-1"))

    outbox.record_failure(entry_id, "first", NOW + timedelta(minutes=1), None)
    outbox.record_failure(entry_id, "second", NOW + timedelta(minutes=3), None)

    entry = stored(outbox, entry_id)
    assert (entry.attempts, entry.last_error, entry.next_attempt_at, entry.dead_at) == (
        2,
        "second",
        NOW + timedelta(minutes=3),
        None,
    )


def test_dead_lists_dead_entries_in_id_order_and_requeue_gives_fresh_attempts(connection: sqlite3.Connection) -> None:
    outbox = OutboxRepository(connection)
    first = outbox.append(event("res-1"))
    alive = outbox.append(event("res-2"))
    second = outbox.append(event("res-3"))
    outbox.record_failure(second, "late", None, NOW + timedelta(minutes=5))
    outbox.record_failure(first, "early", None, NOW)
    outbox.record_failure(alive, "retry", NOW + timedelta(minutes=1), None)

    assert [e.id for e in outbox.dead()] == [first, second]
    assert stored(outbox, first).dead_at == NOW

    outbox.requeue(first)

    entry = stored(outbox, first)
    assert (entry.attempts, entry.last_error, entry.next_attempt_at, entry.dead_at) == (0, "early", None, None)
    assert [e.id for e in outbox.dead()] == [second]
    assert first in [e.id for e in outbox.due(NOW, 0, 10)]


def test_record_delivery_is_listed_per_entry(connection: sqlite3.Connection) -> None:
    outbox = OutboxRepository(connection)
    first = outbox.append(event("res-1"))
    second = outbox.append(event("res-2"))

    outbox.record_delivery(first, "orders.cancel_unpaid_order", NOW)
    outbox.record_delivery(first, "payments.refund_cancelled_order", NOW)

    assert outbox.delivered_handlers(first) == {"orders.cancel_unpaid_order", "payments.refund_cancelled_order"}
    assert outbox.delivered_handlers(second) == set()
    with pytest.raises(sqlite3.IntegrityError):
        outbox.record_delivery(first, "orders.cancel_unpaid_order", NOW)


def test_mark_dispatched_removes_entry_from_pending(connection: sqlite3.Connection) -> None:
    outbox = OutboxRepository(connection)
    first = outbox.append(event("res-1"))
    second = outbox.append(event("res-2"))

    outbox.mark_dispatched(first, NOW)

    assert [e.id for e in outbox.pending()] == [second]
