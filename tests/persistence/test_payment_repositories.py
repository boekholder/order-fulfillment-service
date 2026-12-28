import sqlite3
from datetime import UTC, datetime, timedelta

import pytest

from order_fulfillment.domain.common import Money
from order_fulfillment.domain.inventory import Reservation, ReservationLine, Warehouse
from order_fulfillment.domain.orders import LinePart, Order, OrderLine, OrderStatus
from order_fulfillment.domain.payments import ConcurrentPaymentUpdateError, Payment, PaymentStatus, RefundReason
from order_fulfillment.domain.shipping import DeliveryZone, Hub
from order_fulfillment.persistence.inventory import ReservationRepository, WarehouseRepository
from order_fulfillment.persistence.orders import OrderRepository
from order_fulfillment.persistence.payments import PaymentRepository
from order_fulfillment.persistence.shipping import HubRepository, ZoneRepository

NOW = datetime(2026, 3, 2, 9, 30, tzinfo=UTC)
LATER = NOW + timedelta(minutes=40)
LATEST = LATER + timedelta(days=2)


def usd(cents: int) -> Money:
    return Money(cents, "USD")


def make_order(order_id: str, reservation_id: str) -> Order:
    lines = (
        OrderLine(1, "LAMP-BRASS", 2, usd(1390), usd(139), usd(0), 700, usd(176), (LinePart("LAMP-BRASS", 2),)),
        OrderLine(2, "CHAIR-OAK-L", 1, usd(5390), usd(0), usd(250), 1900, usd(977), (LinePart("CHAIR-OAK-L", 1),)),
    )
    return Order(order_id, OrderStatus.PLACED, "USD", None, lines, reservation_id, "DE-EAST", NOW, NOW)


@pytest.fixture
def repository(connection: sqlite3.Connection) -> PaymentRepository:
    WarehouseRepository(connection).add(Warehouse("BER", "Berlin", 1))
    HubRepository(connection).add(Hub("H-BER", "Berlin"))
    ZoneRepository(connection).add(DeliveryZone("DE-EAST", "East", "H-BER", 1))
    reservations = ReservationRepository(connection)
    orders = OrderRepository(connection)
    for number in range(1, 4):
        line = ReservationLine("LAMP-BRASS", "BER", 2)
        reservations.add(Reservation.create(f"res-{number}", f"ord-{number}", [line], NOW, timedelta(minutes=15)))
        orders.add(make_order(f"ord-{number}", f"res-{number}"))
    return PaymentRepository(connection)


def captured(payment_id: str = "pay-1", order_id: str = "ord-1", key: str = "key-1", ref: str = "ch-1") -> Payment:
    return Payment.captured(payment_id, make_order(order_id, "res-1"), key, ref, NOW)


def declined(payment_id: str, order_id: str, key: str, created_at: datetime = NOW) -> Payment:
    return Payment.declined(payment_id, make_order(order_id, "res-1"), key, "card_declined", created_at)


def test_get_returns_added_payment_with_lines(repository: PaymentRepository) -> None:
    payment = captured()
    repository.add(payment)

    assert repository.get("pay-1") == payment
    assert repository.get("pay-2") is None


def test_get_returns_declined_payment_with_reason_and_without_reference(repository: PaymentRepository) -> None:
    payment = declined("pay-2", "ord-2", "key-2")
    repository.add(payment)

    assert repository.get("pay-2") == payment


def test_get_returns_refunds_in_the_order_they_were_made(repository: PaymentRepository) -> None:
    payment = captured()
    repository.add(payment)
    first, refund_1 = payment.refund("rfd-9", usd(2000), RefundReason.GOODWILL, "key-r1", LATER)
    second, refund_2 = first.refund("rfd-1", usd(1500), RefundReason.RETURNED_GOODS, "key-r2", LATEST)
    repository.update(first, expected_version=1)
    repository.add_refund("pay-1", refund_1)
    repository.update(second, expected_version=2)
    repository.add_refund("pay-1", refund_2)

    assert repository.get("pay-1") == second


def test_add_stores_refunds_the_payment_already_carries(repository: PaymentRepository) -> None:
    refunded, _ = captured().refund("rfd-1", usd(3000), RefundReason.GOODWILL, "key-r1", LATER)

    repository.add(refunded)

    assert repository.get("pay-1") == refunded


def test_update_raises_concurrent_update_and_keeps_row_when_version_is_stale(repository: PaymentRepository) -> None:
    payment = captured()
    repository.add(payment)
    first, _ = payment.refund("rfd-1", usd(2000), RefundReason.GOODWILL, "key-r1", LATER)
    repository.update(first, expected_version=1)
    competing, _ = payment.refund("rfd-2", usd(8000), RefundReason.GOODWILL, "key-r2", LATER)

    with pytest.raises(ConcurrentPaymentUpdateError) as raised:
        repository.update(competing, expected_version=1)

    assert raised.value.payment_id == "pay-1"
    stored = repository.get("pay-1")
    assert stored is not None
    assert (stored.status, stored.version, stored.updated_at) == (PaymentStatus.PARTIALLY_REFUNDED, 2, LATER)


def test_update_raises_concurrent_update_when_payment_does_not_exist(repository: PaymentRepository) -> None:
    with pytest.raises(ConcurrentPaymentUpdateError):
        repository.update(captured(), expected_version=1)


def test_by_idempotency_key_finds_payment_made_under_the_key(repository: PaymentRepository) -> None:
    repository.add(captured("pay-1", "ord-1", "key-a"))
    repository.add(declined("pay-2", "ord-2", "key-b"))

    found_a = repository.by_idempotency_key("key-a")
    found_b = repository.by_idempotency_key("key-b")

    assert (found_a and found_a.id, found_b and found_b.id) == ("pay-1", "pay-2")
    assert repository.by_idempotency_key("key-c") is None


def test_for_order_lists_attempts_of_that_order_oldest_first(repository: PaymentRepository) -> None:
    repository.add(declined("pay-7", "ord-1", "key-1", NOW + timedelta(minutes=2)))
    repository.add(declined("pay-3", "ord-1", "key-2", NOW + timedelta(minutes=5)))
    repository.add(declined("pay-5", "ord-2", "key-3", NOW))
    repository.add(captured("pay-9", "ord-1", "key-4"))

    assert [p.id for p in repository.for_order("ord-1")] == ["pay-9", "pay-7", "pay-3"]
    assert repository.for_order("ord-3") == []


def test_captured_for_order_ignores_declined_attempts(repository: PaymentRepository) -> None:
    repository.add(declined("pay-1", "ord-1", "key-1"))
    repository.add(captured("pay-2", "ord-1", "key-2"))
    repository.add(declined("pay-3", "ord-2", "key-3"))

    found = repository.captured_for_order("ord-1")

    assert found is not None and found.id == "pay-2"
    assert repository.captured_for_order("ord-2") is None


def test_captured_for_order_finds_payment_that_was_fully_refunded(repository: PaymentRepository) -> None:
    payment = captured()
    repository.add(payment)
    refunded, refund = payment.refund("rfd-1", payment.amount, RefundReason.ORDER_CANCELLED, "key-r1", LATER)
    repository.update(refunded, expected_version=1)
    repository.add_refund("pay-1", refund)

    assert repository.captured_for_order("ord-1") == refunded


def test_refund_by_idempotency_key_returns_payment_id_and_refund(repository: PaymentRepository) -> None:
    payment = captured()
    repository.add(payment)
    _, refund = payment.refund("rfd-1", usd(2500), RefundReason.RETURNED_GOODS, "key-r1", LATER)
    repository.add_refund("pay-1", refund)

    assert repository.refund_by_idempotency_key("key-r1") == ("pay-1", refund)
    assert repository.refund_by_idempotency_key("key-1") is None


def test_schema_rejects_a_second_successful_payment_for_the_same_order(repository: PaymentRepository) -> None:
    repository.add(captured("pay-1", "ord-1", "key-1", "ch-1"))

    with pytest.raises(sqlite3.IntegrityError):
        repository.add(captured("pay-2", "ord-1", "key-2", "ch-2"))


def test_schema_rejects_reusing_an_idempotency_key(repository: PaymentRepository) -> None:
    repository.add(captured("pay-1", "ord-1", "key-1", "ch-1"))

    with pytest.raises(sqlite3.IntegrityError):
        repository.add(captured("pay-2", "ord-2", "key-1", "ch-2"))
