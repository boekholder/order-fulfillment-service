from __future__ import annotations

import sqlite3
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Literal

from order_fulfillment.domain.common import Clock, DomainError, DomainEvent
from order_fulfillment.events.errors import OutboxEntryNotDeadError, OutboxEntryNotFoundError
from order_fulfillment.persistence.database import transaction
from order_fulfillment.persistence.outbox import OutboxEntry, OutboxRepository

DEFAULT_MAX_ATTEMPTS = 5
DEFAULT_RETRY_DELAY = timedelta(minutes=1)
_BATCH_SIZE = 50

type _Outcome = Literal["dispatched", "retrying", "dead", "deferred"]


@dataclass(frozen=True, slots=True)
class Subscription:
    """A handler for one event type. ``name`` identifies the handler in the delivery log and must stay stable."""

    event_type: str
    name: str
    handle: Callable[[DomainEvent], object]


@dataclass(frozen=True, slots=True)
class DispatchReport:
    """What one dispatch run did with the entries it looked at.

    ``deferred`` entries were not attempted because an earlier event of the same aggregate is still open.
    """

    dispatched: int = 0
    retrying: int = 0
    dead: int = 0
    deferred: int = 0


class OutboxDispatcher:
    """Hands outbox events to their subscribers, at least once and in order per aggregate.

    Subscribers of an event run in the order they were subscribed, each in its own transaction. Every successful
    delivery is logged, so a retry only runs the subscribers that have not succeeded yet; a subscriber may still see
    an event twice if the run stops between its transaction and the log entry, so subscribers must be idempotent.

    A failed entry is retried after ``retry_delay``, doubling the delay with every further failure, until
    ``max_attempts`` attempts have failed. A domain error means the event can never be handled as it is, so the entry
    is dead at once instead of being retried. Dead entries stay in the outbox until they are requeued, and while an
    entry is open, later events of the same aggregate wait behind it.
    """

    def __init__(
        self,
        connection: sqlite3.Connection,
        clock: Clock,
        subscriptions: Sequence[Subscription],
        max_attempts: int = DEFAULT_MAX_ATTEMPTS,
        retry_delay: timedelta = DEFAULT_RETRY_DELAY,
    ) -> None:
        if max_attempts < 1:
            raise ValueError("max_attempts must be at least 1")
        if retry_delay <= timedelta(0):
            raise ValueError("retry_delay must be positive")
        names = [subscription.name for subscription in subscriptions]
        if len(set(names)) != len(names):
            raise ValueError("subscription names must be unique")
        self._connection = connection
        self._clock = clock
        self._subscriptions = tuple(subscriptions)
        self._max_attempts = max_attempts
        self._retry_delay = retry_delay
        self._outbox = OutboxRepository(connection)

    def dispatch(self) -> DispatchReport:
        """Dispatches every entry that is due, including the events the subscribers write along the way."""
        now = self._clock.now()
        counts: dict[_Outcome, int] = {"dispatched": 0, "retrying": 0, "dead": 0, "deferred": 0}
        last_id = 0
        while batch := self._outbox.due(now, last_id, _BATCH_SIZE):
            for entry in batch:
                counts[self._dispatch_entry(entry, now)] += 1
                last_id = entry.id
        return DispatchReport(**counts)

    def dead_entries(self) -> list[OutboxEntry]:
        return self._outbox.dead()

    def requeue(self, entry_id: int) -> OutboxEntry:
        """Lets a dead entry be dispatched again with a fresh set of attempts."""
        with transaction(self._connection):
            entry = self._outbox.get(entry_id)
            if entry is None:
                raise OutboxEntryNotFoundError(entry_id)
            if entry.dead_at is None:
                raise OutboxEntryNotDeadError(entry_id)
            self._outbox.requeue(entry_id)
            requeued = self._outbox.get(entry_id)
        assert requeued is not None
        return requeued

    def _dispatch_entry(self, entry: OutboxEntry, now: datetime) -> _Outcome:
        if self._outbox.has_open_before(entry):
            return "deferred"
        delivered = self._outbox.delivered_handlers(entry.id)
        for subscription in self._subscriptions:
            if subscription.event_type != entry.event.event_type or subscription.name in delivered:
                continue
            try:
                subscription.handle(entry.event)
            except Exception as error:
                return self._record_failure(entry, subscription, error, now)
            with transaction(self._connection):
                self._outbox.record_delivery(entry.id, subscription.name, now)
        with transaction(self._connection):
            self._outbox.mark_dispatched(entry.id, now)
        return "dispatched"

    def _record_failure(
        self, entry: OutboxEntry, subscription: Subscription, error: Exception, now: datetime
    ) -> _Outcome:
        attempts = entry.attempts + 1
        message = f"{subscription.name}: {type(error).__name__}: {error}"
        is_dead = isinstance(error, DomainError) or attempts >= self._max_attempts
        next_attempt_at = None if is_dead else now + self._retry_delay * 2 ** (attempts - 1)
        with transaction(self._connection):
            self._outbox.record_failure(entry.id, message, next_attempt_at, now if is_dead else None)
        return "dead" if is_dead else "retrying"
