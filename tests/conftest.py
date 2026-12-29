import sqlite3
from collections.abc import Iterator
from datetime import UTC, datetime

import pytest
from hypothesis import HealthCheck, settings

from order_fulfillment.domain.common import FixedClock
from order_fulfillment.persistence.database import connect, create_schema

# Test classes hold no state, so a property test may run on several instances of its class, as test runners that
# repeat the suite in one process do.
settings.register_profile(
    "default", derandomize=True, deadline=None, suppress_health_check=[HealthCheck.differing_executors]
)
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
