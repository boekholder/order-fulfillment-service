import sqlite3
from collections.abc import Callable
from datetime import timedelta

import pytest

from order_fulfillment.domain.common import ConflictError, DomainEvent, FixedClock
from order_fulfillment.events.dispatcher import DispatchReport, OutboxDispatcher, Subscription
from order_fulfillment.events.errors import OutboxEntryNotDeadError, OutboxEntryNotFoundError
from order_fulfillment.persistence.database import transaction
from order_fulfillment.persistence.outbox import OutboxEntry, OutboxRepository
from tests.conftest import START


def event(event_type: str, aggregate_id: str, **payload: str) -> DomainEvent:
    return DomainEvent(event_type, aggregate_id, START, dict(payload))


class Recorder:
    """Subscribers that write down what they saw and fail on request."""

    def __init__(self) -> None:
        self.seen: list[tuple[str, str]] = []
        self.failures: dict[str, list[Exception]] = {}

    def handler(self, name: str) -> Callable[[DomainEvent], None]:
        def handle(received: DomainEvent) -> None:
            pending = self.failures.get(name)
            if pending:
                raise pending.pop(0)
            self.seen.append((name, received.aggregate_id))

        return handle

    def fail(self, name: str, *errors: Exception) -> None:
        self.failures[name] = list(errors)


def make_dispatcher(
    connection: sqlite3.Connection, clock: FixedClock, recorder: Recorder, max_attempts: int = 5
) -> OutboxDispatcher:
    subscriptions = [
        Subscription("orders.order_cancelled", "first", recorder.handler("first")),
        Subscription("orders.order_paid", "paid", recorder.handler("paid")),
        Subscription("orders.order_cancelled", "second", recorder.handler("second")),
    ]
    return OutboxDispatcher(connection, clock, subscriptions, max_attempts, timedelta(minutes=1))


def append(connection: sqlite3.Connection, *events: DomainEvent) -> list[int]:
    outbox = OutboxRepository(connection)
    with transaction(connection):
        return [outbox.append(e) for e in events]


def entry(connection: sqlite3.Connection, entry_id: int) -> OutboxEntry:
    found = OutboxRepository(connection).get(entry_id)
    assert found is not None
    return found


def pending_ids(connection: sqlite3.Connection) -> list[int]:
    return [e.id for e in OutboxRepository(connection).pending()]


class TestDelivery:
    def test_dispatch_hands_each_event_to_its_subscribers_in_subscription_order(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        recorder = Recorder()
        dispatcher = make_dispatcher(connection, clock, recorder)
        append(
            connection,
            event("orders.order_paid", "ord-1"),
            event("orders.order_cancelled", "ord-2"),
            event("inventory.stock_received", "BER/CHAIR"),
        )

        report = dispatcher.dispatch()

        assert report == DispatchReport(dispatched=3)
        assert recorder.seen == [("paid", "ord-1"), ("first", "ord-2"), ("second", "ord-2")]
        assert pending_ids(connection) == []

    def test_dispatch_does_nothing_when_everything_is_already_dispatched(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        recorder = Recorder()
        dispatcher = make_dispatcher(connection, clock, recorder)
        append(connection, event("orders.order_cancelled", "ord-1"))
        dispatcher.dispatch()

        assert dispatcher.dispatch() == DispatchReport()
        assert recorder.seen == [("first", "ord-1"), ("second", "ord-1")]

    def test_dispatch_also_delivers_events_that_subscribers_write_during_the_run(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        recorder = Recorder()
        outbox = OutboxRepository(connection)

        def cancel_after_payment(received: DomainEvent) -> None:
            with transaction(connection):
                outbox.append(event("orders.order_cancelled", received.aggregate_id))

        subscriptions = [
            Subscription("orders.order_paid", "cancel", cancel_after_payment),
            Subscription("orders.order_cancelled", "first", recorder.handler("first")),
        ]
        dispatcher = OutboxDispatcher(connection, clock, subscriptions)
        append(connection, event("orders.order_paid", "ord-7"))

        assert dispatcher.dispatch() == DispatchReport(dispatched=2)
        assert recorder.seen == [("first", "ord-7")]


class TestRetry:
    def test_failed_entry_waits_one_retry_delay_and_keeps_the_error(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        recorder = Recorder()
        dispatcher = make_dispatcher(connection, clock, recorder)
        [entry_id] = append(connection, event("orders.order_cancelled", "ord-1"))
        recorder.fail("second", ConnectionError("provider down"))

        report = dispatcher.dispatch()

        assert report == DispatchReport(retrying=1)
        failed = entry(connection, entry_id)
        assert (failed.attempts, failed.last_error, failed.next_attempt_at, failed.dead_at) == (
            1,
            "second: ConnectionError: provider down",
            START + timedelta(minutes=1),
            None,
        )
        assert pending_ids(connection) == [entry_id]

    def test_retry_runs_only_the_subscribers_that_have_not_succeeded_yet(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        recorder = Recorder()
        dispatcher = make_dispatcher(connection, clock, recorder)
        append(connection, event("orders.order_cancelled", "ord-1"))
        recorder.fail("first", ConnectionError("down"))
        dispatcher.dispatch()
        assert recorder.seen == []
        recorder.fail("second", ConnectionError("down"))
        clock.advance(timedelta(minutes=1))
        dispatcher.dispatch()
        assert recorder.seen == [("first", "ord-1")]
        clock.advance(timedelta(minutes=2))

        assert dispatcher.dispatch() == DispatchReport(dispatched=1)
        assert recorder.seen == [("first", "ord-1"), ("second", "ord-1")]

    def test_failed_entry_is_not_retried_before_its_retry_time(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        recorder = Recorder()
        dispatcher = make_dispatcher(connection, clock, recorder)
        append(connection, event("orders.order_paid", "ord-1"))
        recorder.fail("paid", ConnectionError("down"))
        dispatcher.dispatch()
        clock.advance(timedelta(minutes=1) - timedelta(microseconds=1))

        assert dispatcher.dispatch() == DispatchReport()
        clock.advance(timedelta(microseconds=1))
        assert dispatcher.dispatch() == DispatchReport(dispatched=1)
        assert recorder.seen == [("paid", "ord-1")]

    def test_retry_delay_doubles_with_every_failure_until_the_last_attempt_is_dead(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        recorder = Recorder()
        dispatcher = make_dispatcher(connection, clock, recorder, max_attempts=4)
        [entry_id] = append(connection, event("orders.order_paid", "ord-1"))
        recorder.fail("paid", *(TimeoutError(f"try {n}") for n in range(1, 5)))
        delays = []

        for _ in range(3):
            assert dispatcher.dispatch() == DispatchReport(retrying=1)
            waiting = entry(connection, entry_id)
            assert waiting.next_attempt_at is not None
            delays.append(waiting.next_attempt_at - clock.now())
            clock.set(waiting.next_attempt_at)
        report = dispatcher.dispatch()

        assert delays == [timedelta(minutes=1), timedelta(minutes=2), timedelta(minutes=4)]
        assert report == DispatchReport(dead=1)
        dead = entry(connection, entry_id)
        assert (dead.attempts, dead.last_error, dead.next_attempt_at, dead.dead_at) == (
            4,
            "paid: TimeoutError: try 4",
            None,
            START + timedelta(minutes=7),
        )
        assert dispatcher.dead_entries() == [dead]
        clock.advance(timedelta(days=1))
        assert dispatcher.dispatch() == DispatchReport()

    def test_domain_error_makes_the_entry_dead_at_once(self, connection: sqlite3.Connection, clock: FixedClock) -> None:
        recorder = Recorder()
        dispatcher = make_dispatcher(connection, clock, recorder)
        [entry_id] = append(connection, event("orders.order_cancelled", "ord-1"))
        recorder.fail("second", ConflictError("order is in the wrong state"))

        assert dispatcher.dispatch() == DispatchReport(dead=1)
        dead = entry(connection, entry_id)
        assert (dead.attempts, dead.dead_at, dead.last_error) == (
            1,
            START,
            "second: ConflictError: order is in the wrong state",
        )


class TestOrderPerAggregate:
    def test_later_event_of_an_aggregate_waits_while_an_earlier_one_is_retrying(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        recorder = Recorder()
        dispatcher = make_dispatcher(connection, clock, recorder)
        paid, other, cancelled = append(
            connection,
            event("orders.order_paid", "ord-1"),
            event("orders.order_cancelled", "ord-2"),
            event("orders.order_cancelled", "ord-1"),
        )
        recorder.fail("paid", ConnectionError("down"))

        assert dispatcher.dispatch() == DispatchReport(dispatched=1, retrying=1, deferred=1)
        assert recorder.seen == [("first", "ord-2"), ("second", "ord-2")]
        assert pending_ids(connection) == [paid, cancelled]
        assert entry(connection, cancelled).attempts == 0
        clock.advance(timedelta(minutes=1))

        assert dispatcher.dispatch() == DispatchReport(dispatched=2)
        assert recorder.seen[2:] == [("paid", "ord-1"), ("first", "ord-1"), ("second", "ord-1")]
        assert other not in pending_ids(connection)

    def test_dead_event_holds_back_later_events_of_its_aggregate_until_it_is_requeued(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        recorder = Recorder()
        dispatcher = make_dispatcher(connection, clock, recorder)
        paid, _ = append(connection, event("orders.order_paid", "ord-1"), event("orders.order_cancelled", "ord-1"))
        recorder.fail("paid", ConflictError("cannot pay"))
        dispatcher.dispatch()
        clock.advance(timedelta(hours=5))

        assert dispatcher.dispatch() == DispatchReport(deferred=1)
        requeued = dispatcher.requeue(paid)

        assert (requeued.attempts, requeued.dead_at, requeued.next_attempt_at) == (0, None, None)
        assert requeued.last_error == "paid: ConflictError: cannot pay"
        assert dispatcher.dead_entries() == []
        assert dispatcher.dispatch() == DispatchReport(dispatched=2)
        assert recorder.seen == [("paid", "ord-1"), ("first", "ord-1"), ("second", "ord-1")]
        assert pending_ids(connection) == []


class TestRequeue:
    def test_requeue_raises_not_found_when_entry_is_unknown(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        with pytest.raises(OutboxEntryNotFoundError) as raised:
            make_dispatcher(connection, clock, Recorder()).requeue(42)

        assert raised.value.entry_id == 42

    def test_requeue_is_rejected_when_entry_is_only_waiting_for_a_retry(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        recorder = Recorder()
        dispatcher = make_dispatcher(connection, clock, recorder)
        [entry_id] = append(connection, event("orders.order_paid", "ord-1"))
        recorder.fail("paid", ConnectionError("down"))
        dispatcher.dispatch()
        before = entry(connection, entry_id)

        with pytest.raises(OutboxEntryNotDeadError):
            dispatcher.requeue(entry_id)

        assert entry(connection, entry_id) == before


class TestConfiguration:
    @pytest.mark.parametrize(
        ("max_attempts", "retry_delay"), [(0, timedelta(minutes=1)), (3, timedelta(0)), (3, timedelta(seconds=-1))]
    )
    def test_dispatcher_rejects_attempt_limit_below_one_and_non_positive_delay(
        self, connection: sqlite3.Connection, clock: FixedClock, max_attempts: int, retry_delay: timedelta
    ) -> None:
        with pytest.raises(ValueError):
            OutboxDispatcher(connection, clock, [], max_attempts, retry_delay)

    def test_dispatcher_rejects_two_subscriptions_with_the_same_name(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        recorder = Recorder()
        twice = [
            Subscription("orders.order_paid", "same", recorder.handler("a")),
            Subscription("orders.order_cancelled", "same", recorder.handler("b")),
        ]

        with pytest.raises(ValueError):
            OutboxDispatcher(connection, clock, twice)

    def test_dispatcher_with_a_single_attempt_makes_the_first_failure_dead(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        recorder = Recorder()
        dispatcher = make_dispatcher(connection, clock, recorder, max_attempts=1)
        append(connection, event("orders.order_paid", "ord-1"))
        recorder.fail("paid", ConnectionError("down"))

        assert dispatcher.dispatch() == DispatchReport(dead=1)
