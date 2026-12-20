import sqlite3
from collections.abc import Iterator
from pathlib import Path

import pytest

from order_fulfillment.domain.common import FixedClock, SequentialIdGenerator
from order_fulfillment.domain.inventory import InsufficientStockError, ReservationLine
from order_fulfillment.persistence.database import connect, create_schema
from order_fulfillment.services.inventory import InventoryService
from tests.services.inventory_support import TTL, items


@pytest.fixture
def worker_connections(tmp_path: Path) -> Iterator[tuple[sqlite3.Connection, sqlite3.Connection]]:
    """Two connections to one database file, like two worker processes of the service."""
    first = connect(tmp_path / "inventory.db")
    second = connect(tmp_path / "inventory.db")
    create_schema(first)
    yield first, second
    first.close()
    second.close()


def workers(
    connections: tuple[sqlite3.Connection, sqlite3.Connection], clock: FixedClock
) -> tuple[InventoryService, InventoryService]:
    first = InventoryService(connections[0], clock, SequentialIdGenerator("res-a"), reservation_ttl=TTL)
    second = InventoryService(connections[1], clock, SequentialIdGenerator("res-b"), reservation_ttl=TTL)
    first.add_warehouse("BER", "Berlin", 1)
    first.add_warehouse("HAM", "Hamburg", 2)
    first.receive_stock("BER", "CHAIR", 3)
    first.receive_stock("HAM", "CHAIR", 2)
    return first, second


def test_second_worker_cannot_reserve_units_that_first_worker_already_reserved(
    worker_connections: tuple[sqlite3.Connection, sqlite3.Connection], clock: FixedClock
) -> None:
    first, second = workers(worker_connections, clock)
    assert sum(lv.available for lv in second.stock_levels("CHAIR")) == 5

    first.reserve("ord-1", items(CHAIR=4))

    with pytest.raises(InsufficientStockError) as error:
        second.reserve("ord-2", items(CHAIR=2))
    assert error.value.available == 1
    assert [lv.reserved for lv in first.stock_levels("CHAIR")] == [3, 1]


def test_workers_together_reserve_exactly_the_stock_that_exists(
    worker_connections: tuple[sqlite3.Connection, sqlite3.Connection], clock: FixedClock
) -> None:
    first, second = workers(worker_connections, clock)

    a = first.reserve("ord-1", items(CHAIR=2))
    b = second.reserve("ord-2", items(CHAIR=3))

    assert a.lines == (ReservationLine("CHAIR", "BER", 2),)
    assert b.lines == (ReservationLine("CHAIR", "BER", 1), ReservationLine("CHAIR", "HAM", 2))
    assert sum(lv.available for lv in first.stock_levels("CHAIR")) == 0


def test_worker_sees_stock_released_by_other_worker(
    worker_connections: tuple[sqlite3.Connection, sqlite3.Connection], clock: FixedClock
) -> None:
    first, second = workers(worker_connections, clock)
    held = first.reserve("ord-1", items(CHAIR=5))

    second.release(held.id)
    again = first.reserve("ord-2", items(CHAIR=5))

    assert sum(line.quantity for line in again.lines) == 5
