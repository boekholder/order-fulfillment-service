import sqlite3
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from order_fulfillment.domain.common import Money
from order_fulfillment.domain.inventory import Reservation, ReservationLine, Warehouse
from order_fulfillment.domain.orders import (
    CancellationReason,
    ConcurrentOrderUpdateError,
    LinePart,
    Order,
    OrderLine,
    OrderStatus,
)
from order_fulfillment.domain.shipping import DeliveryZone, Hub
from order_fulfillment.persistence.inventory import ReservationRepository, WarehouseRepository
from order_fulfillment.persistence.orders import OrderRepository
from order_fulfillment.persistence.shipping import HubRepository, ZoneRepository

NOW = datetime(2026, 3, 2, 9, 30, tzinfo=UTC)
LATER = NOW + timedelta(hours=2)


def usd(cents: int) -> Money:
    return Money(cents, "USD")


def make_order(order_id: str, reservation_id: str, placed_at: datetime = NOW) -> Order:
    lines = (
        OrderLine(1, "LAMP-BRASS", 2, usd(1390), usd(139), usd(0), 700, usd(176), (LinePart("LAMP-BRASS", 2),)),
        OrderLine(2, "CHAIR-OAK-L", 1, usd(5390), usd(0), usd(250), 1900, usd(977), (LinePart("CHAIR-OAK-L", 1),)),
    )
    return Order(order_id, OrderStatus.PLACED, "USD", "WELCOME", lines, reservation_id, "DE-EAST", placed_at, placed_at)


@pytest.fixture
def repository(connection: sqlite3.Connection) -> OrderRepository:
    WarehouseRepository(connection).add(Warehouse("BER", "Berlin", 1))
    HubRepository(connection).add(Hub("H-BER", "Berlin"))
    ZoneRepository(connection).add(DeliveryZone("DE-EAST", "East", "H-BER", 1))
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


def test_add_and_get_keep_the_parts_of_a_bundle_line_in_sku_order(repository: OrderRepository) -> None:
    parts = (LinePart("CHAIR-OAK-L", 4), LinePart("LAMP-BRASS", 2))
    bundle = OrderLine(1, "SET-PAIR", 2, usd(11270), usd(0), usd(0), 1900, usd(4283), parts)
    order = replace(make_order("ord-1", "res-1"), lines=(bundle,))
    repository.add(order)

    stored = repository.get("ord-1")

    assert stored is not None
    assert stored.lines[0].parts == parts


def test_update_stores_the_shipped_units_of_every_line_part(repository: OrderRepository) -> None:
    order = make_order("ord-1", "res-1").mark_paid(NOW)
    repository.add(make_order("ord-1", "res-1"))
    repository.add(make_order("ord-2", "res-2"))
    shipped = order.record_shipment({"LAMP-BRASS": 1, "CHAIR-OAK-L": 1}, LATER)

    repository.update(shipped, expected_version=1)

    stored = repository.get("ord-1")
    assert stored == shipped
    assert stored is not None
    assert [line.parts for line in stored.lines] == [
        (LinePart("LAMP-BRASS", 2, 1),),
        (LinePart("CHAIR-OAK-L", 1, 1),),
    ]
    assert repository.get("ord-2") == make_order("ord-2", "res-2")


def test_update_leaves_shipped_units_unchanged_when_version_is_stale(repository: OrderRepository) -> None:
    repository.add(make_order("ord-1", "res-1"))
    shipped = make_order("ord-1", "res-1").mark_paid(NOW).record_shipment({"LAMP-BRASS": 2}, LATER)

    with pytest.raises(ConcurrentOrderUpdateError):
        repository.update(shipped, expected_version=2)

    assert repository.get("ord-1") == make_order("ord-1", "res-1")


def test_schema_rejects_more_shipped_units_than_the_part_holds(
    repository: OrderRepository, connection: sqlite3.Connection
) -> None:
    repository.add(make_order("ord-1", "res-1"))

    with pytest.raises(sqlite3.IntegrityError, match="CHECK"):
        connection.execute("UPDATE order_line_parts SET shipped = 3 WHERE order_id = 'ord-1' AND line_no = 1")


def test_add_rejects_order_whose_destination_zone_does_not_exist(repository: OrderRepository) -> None:
    with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"):
        repository.add(replace(make_order("ord-1", "res-1"), destination="DE-WEST"))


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
