import sqlite3
from datetime import timedelta

import pytest

from order_fulfillment.api.app import Services, build_services
from order_fulfillment.domain.common import FixedClock, Money, SequentialIdGenerator
from order_fulfillment.domain.inventory import ReservationStatus, StockLevel
from order_fulfillment.domain.orders import CancellationReason, OrderStatus
from order_fulfillment.domain.payments import PaymentStatus, RefundReason
from order_fulfillment.events.dispatcher import DispatchReport
from order_fulfillment.events.handlers import subscriptions
from order_fulfillment.persistence.outbox import OutboxRepository
from order_fulfillment.services.inventory import DEFAULT_RESERVATION_TTL
from order_fulfillment.services.pricing import PricingService
from tests.conftest import START
from tests.services.inventory_support import outbox_events
from tests.services.orders_support import count_rows, order_shop


def eur(cents: int) -> Money:
    return Money(cents, "EUR")


@pytest.fixture
def services(connection: sqlite3.Connection, clock: FixedClock) -> Services:
    """The stocked shop of ``order_shop`` with one placed order ``ord-000001`` (205.75 EUR), events dispatched."""
    order_shop(connection, clock)
    built = build_services(connection, clock, SequentialIdGenerator("res"))
    built.orders.place_order([("CHAIR-OAK-L", 3), ("LAMP-BRASS", 2)], "EUR")
    built.dispatcher.dispatch()
    clock.advance(timedelta(minutes=5))
    return built


def stock(services: Services, warehouse_code: str, sku: str) -> StockLevel:
    return next(lv for lv in services.inventory.stock_levels(sku) if lv.warehouse_code == warehouse_code)


def test_subscriptions_name_each_reaction_once_in_the_order_they_run(services: Services) -> None:
    wired = subscriptions(services.pricing, services.orders, services.payments)

    assert [(s.event_type, s.name) for s in wired] == [
        ("catalog.bundle_changed", "pricing.forget_cached_components"),
        ("pricing.price_changed", "pricing.forget_cached_prices"),
        ("inventory.reservation_expired", "orders.cancel_unpaid_order"),
        ("orders.order_cancelled", "payments.refund_cancelled_order"),
    ]


class TestCancelledOrderRefund:
    def test_cancelling_a_paid_order_refunds_the_whole_payment_once_events_are_dispatched(
        self, services: Services, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        services.payments.capture("ord-000001", "tok_visa", "key-1")
        services.orders.cancel_order("ord-000001")
        assert services.payments.get_payment("pay-000001").status is PaymentStatus.CAPTURED
        clock.advance(timedelta(minutes=1))

        report = services.dispatcher.dispatch()

        payment = services.payments.get_payment("pay-000001")
        assert (payment.status, payment.refunded_total) == (PaymentStatus.REFUNDED, eur(20575))
        assert payment.refunds[0].reason is RefundReason.ORDER_CANCELLED
        assert report.dead == report.retrying == report.deferred == 0
        assert OutboxRepository(connection).pending() == []

    def test_cancellation_delivered_twice_refunds_only_once(
        self, services: Services, connection: sqlite3.Connection
    ) -> None:
        services.payments.capture("ord-000001", "tok_visa", "key-1")
        services.orders.cancel_order("ord-000001")
        cancelled = next(e for e in outbox_events(connection) if e.event_type == "orders.order_cancelled")
        wired = subscriptions(services.pricing, services.orders, services.payments)
        [refund] = [s for s in wired if s.name == "payments.refund_cancelled_order"]

        refund.handle(cancelled)
        refund.handle(cancelled)

        assert count_rows(connection, "refunds") == 1
        assert services.payments.get_payment("pay-000001").refunded_total == eur(20575)

    def test_partially_refunded_order_gets_only_the_rest_back_when_cancelled(self, services: Services) -> None:
        services.payments.capture("ord-000001", "tok_visa", "key-1")
        services.payments.refund("pay-000001", eur(4000), RefundReason.GOODWILL, "key-r1")
        services.orders.cancel_order("ord-000001")

        services.dispatcher.dispatch()

        payment = services.payments.get_payment("pay-000001")
        assert [refund.amount for refund in payment.refunds] == [eur(4000), eur(16575)]

    def test_cancelling_an_unpaid_order_refunds_nothing(
        self, services: Services, connection: sqlite3.Connection
    ) -> None:
        services.orders.cancel_order("ord-000001")

        assert services.dispatcher.dispatch() == DispatchReport(dispatched=2)
        assert count_rows(connection, "refunds") == 0


class TestExpiredReservation:
    def test_expired_reservation_cancels_the_unpaid_order_once_events_are_dispatched(
        self, services: Services, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        clock.set(START + DEFAULT_RESERVATION_TTL)
        services.inventory.expire_due_reservations()
        assert services.orders.get_order("ord-000001").status is OrderStatus.PLACED

        services.dispatcher.dispatch()

        order = services.orders.get_order("ord-000001")
        assert (order.status, order.cancellation_reason) == (
            OrderStatus.CANCELLED,
            CancellationReason.RESERVATION_EXPIRED,
        )
        assert services.inventory.get_reservation("res-000001").status is ReservationStatus.EXPIRED
        assert stock(services, "BER", "CHAIR-OAK-L") == StockLevel("BER", "CHAIR-OAK-L", on_hand=5, reserved=0)
        assert count_rows(connection, "refunds") == 0

    def test_expiry_event_for_an_order_cancelled_meanwhile_leaves_the_order_as_it_is(
        self, services: Services, clock: FixedClock
    ) -> None:
        clock.set(START + DEFAULT_RESERVATION_TTL)
        services.inventory.expire_due_reservations()
        cancelled = services.orders.cancel_order("ord-000001", CancellationReason.CUSTOMER_REQUEST)

        report = services.dispatcher.dispatch()

        assert report.dead == report.retrying == 0
        assert services.orders.get_order("ord-000001") == cancelled

    def test_paid_order_is_not_cancelled_however_long_shipping_takes(
        self, services: Services, clock: FixedClock
    ) -> None:
        services.payments.capture("ord-000001", "tok_visa", "key-1")
        clock.set(START + DEFAULT_RESERVATION_TTL + timedelta(days=10))

        assert services.inventory.expire_due_reservations() == []
        services.dispatcher.dispatch()

        assert services.orders.get_order("ord-000001").status is OrderStatus.PAID
        assert stock(services, "BER", "CHAIR-OAK-L") == StockLevel("BER", "CHAIR-OAK-L", on_hand=5, reserved=3)


class TestPriceCache:
    def test_price_change_by_another_instance_reaches_the_cache_once_events_are_dispatched(
        self, services: Services, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        other = PricingService(connection, clock, services.catalog)
        services.pricing.price_of("CHAIR-OAK-L", "EUR")
        other.set_price("BASE", "CHAIR-OAK-L", eur(5190))
        stale = services.pricing.price_of("CHAIR-OAK-L", "EUR")

        services.dispatcher.dispatch()

        assert (stale, services.pricing.price_of("CHAIR-OAK-L", "EUR")) == (eur(4990), eur(5190))
