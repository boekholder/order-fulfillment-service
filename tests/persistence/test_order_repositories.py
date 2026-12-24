import sqlite3
from datetime import UTC, datetime, timedelta

import pytest

from order_fulfillment.domain.common import Money
from order_fulfillment.domain.inventory import Reservation, ReservationLine, Warehouse
from order_fulfillment.domain.orders import (
    CancellationReason,
    ConcurrentOrderUpdateError,
    Order,
    OrderLine,
    OrderStatus,
)
from order_fulfillment.persistence.inventory import ReservationRepository, WarehouseRepository
from order_fulfillment.persistence.orders import OrderRepository

NOW = datetime(2026, 3, 2, 9, 30, tzinfo=UTC)
LATER = NOW + timedelta(hours=2)


def usd(cents: int) -> Money:
    return Money(cents, "USD")


def make_order(order_id: str, reservation_id: str, placed_at: datetime = NOW) -> Order:
    lines = (
        OrderLine(1, "LAMP-BRASS", 2, usd(1390), usd(139), usd(0), 700, usd(176)),
        OrderLine(2, "CHAIR-OAK-L", 1, usd(5390), usd(0), usd(250), 1900, usd(977)),
    )
    return Order(order_id, OrderStatus.PLACED, "USD", "WELCOME", lines, reservation_id, placed_at, placed_at)


@pytest.fixture
def repository(connection: sqlite3.Connection) -> OrderRepository:
    WarehouseRepository(connection).add(Warehouse("BER", "Berlin", 1))
    reservations = ReservationRepository(connection)
    for number in range(1, 5):
        line = ReservationLine("LAMP-BRASS", "BER", 2)
        reservations.add(Reservation.create(f"res-{number}", f"ord-{number}", [line], NOW, timedelta(minutes=15)))
    return OrderRepository(connection)


def test_get_returns_added_order_with_header_and_lines_in_line_order(repository: OrderRepository) -> None:
    order = make_order("ord-1", "res-1")
    repository.add(order)

    assert repository.get("ord-1") == order


def test_get_returns_none_when_order_id_is_unknown(repository: OrderRepository) -> None:
    repository.add(make_order("ord-1", "res-1"))

    assert repository.get("ord-2") is None


def test_add_rejects_order_whose_reservation_does_not_exist(repository: OrderRepository) -> None:
    with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"):
        repository.add(make_order("ord-1", "res-999"))


def test_update_stores_status_version_timestamp_and_reason_but_keeps_lines(repository: OrderRepository) -> None:
    order = make_order("ord-1", "res-1")
    repository.add(order)
    cancelled = order.mark_paid(NOW + timedelta(minutes=5)).cancel(CancellationReason.PAYMENT_DECLINED, LATER)

    repository.update(cancelled, expected_version=1)

    stored = repository.get("ord-1")
    assert stored == cancelled
    assert stored is not None
    assert (stored.status, stored.version, stored.updated_at, stored.cancellation_reason) == (
        OrderStatus.CANCELLED,
        3,
        LATER,
        CancellationReason.PAYMENT_DECLINED,
    )
    assert stored.lines == order.lines


def test_update_raises_concurrent_update_and_changes_nothing_when_stored_version_moved_on(
    repository: OrderRepository,
) -> None:
    order = make_order("ord-1", "res-1")
    repository.add(order)
    paid = order.mark_paid(NOW + timedelta(minutes=5))
    repository.update(paid, expected_version=1)
    stale = order.cancel(CancellationReason.CUSTOMER_REQUEST, LATER)

    with pytest.raises(ConcurrentOrderUpdateError) as raised:
        repository.update(stale, expected_version=1)

    assert raised.value.order_id == "ord-1"
    assert repository.get("ord-1") == paid


def test_update_raises_concurrent_update_when_order_does_not_exist(repository: OrderRepository) -> None:
    with pytest.raises(ConcurrentOrderUpdateError):
        repository.update(make_order("ord-1", "res-1").mark_paid(LATER), expected_version=1)


def test_list_returns_orders_by_placement_time_then_id(repository: OrderRepository) -> None:
    repository.add(make_order("ord-3", "res-3", NOW + timedelta(minutes=1)))
    repository.add(make_order("ord-2", "res-2", NOW))
    repository.add(make_order("ord-4", "res-4", NOW - timedelta(minutes=1)))
    repository.add(make_order("ord-1", "res-1", NOW))

    assert [order.id for order in repository.list()] == ["ord-4", "ord-1", "ord-2", "ord-3"]


def test_list_returns_only_orders_in_the_given_status(repository: OrderRepository) -> None:
    for number in range(1, 5):
        repository.add(make_order(f"ord-{number}", f"res-{number}", NOW + timedelta(minutes=number)))
    for order_id in ("ord-3", "ord-1"):
        order = repository.get(order_id)
        assert order is not None
        repository.update(order.mark_paid(LATER), expected_version=1)

    assert [order.id for order in repository.list(OrderStatus.PAID)] == ["ord-1", "ord-3"]
    assert [order.id for order in repository.list(OrderStatus.PLACED)] == ["ord-2", "ord-4"]
    assert repository.list(OrderStatus.SHIPPED) == []
