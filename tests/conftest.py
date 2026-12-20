import sqlite3
from collections.abc import Iterator
from datetime import UTC, datetime

import pytest
from hypothesis import settings

from order_fulfillment.domain.common import FixedClock
from order_fulfillment.persistence.database import connect, create_schema

settings.register_profile("default", derandomize=True, deadline=None)
settings.load_profile("default")

START = datetime(2026, 3, 2, 9, 30, tzinfo=UTC)


@pytest.fixture
def connection() -> Iterator[sqlite3.Connection]:
    conn = connect()
    create_schema(conn)
    yield conn
    conn.close()


@pytest.fixture
def clock() -> FixedClock:
    return FixedClock(START)
