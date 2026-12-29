from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from importlib import resources
from pathlib import Path

_TIMESTAMP_FORMAT = "%Y-%m-%dT%H:%M:%S.%fZ"

# The database driver is chosen here and nowhere else: repositories and services work with these names and get
# their connection from ``connect``.
type Connection = sqlite3.Connection
type Row = sqlite3.Row


def connect(database: str | Path = ":memory:") -> Connection:
    """Opens a connection in autocommit mode; transactions are started explicitly with ``transaction``."""
    connection = sqlite3.connect(database, autocommit=True, check_same_thread=False, timeout=5.0)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    return connection


def create_schema(connection: Connection) -> None:
    script = resources.files("order_fulfillment.persistence").joinpath("schema.sql").read_text(encoding="utf-8")
    connection.executescript(script)


@contextmanager
def transaction(connection: Connection) -> Iterator[None]:
    """Runs the block in one write transaction: commit on success, rollback on any exception.

    Repositories never commit on their own; the use case that opens the transaction decides. The write lock is taken
    up front, so a second connection waits instead of working on data that is about to change.
    """
    if connection.in_transaction:
        raise RuntimeError("a transaction is already active on this connection")
    connection.execute("BEGIN IMMEDIATE")
    try:
        yield
    except BaseException:
        connection.execute("ROLLBACK")
        raise
    connection.execute("COMMIT")


@contextmanager
def read_snapshot(connection: Connection) -> Iterator[None]:
    """Runs the block in one read transaction, so that all its queries see the same state of the database.

    Nothing is written; the transaction is rolled back at the end, whether the block succeeds or not.
    """
    if connection.in_transaction:
        raise RuntimeError("a transaction is already active on this connection")
    connection.execute("BEGIN DEFERRED")
    try:
        yield
    finally:
        connection.execute("ROLLBACK")


def format_timestamp(instant: datetime) -> str:
    """Stores instants as UTC text with a fixed width, so that string order equals time order."""
    if instant.utcoffset() is None:
        raise ValueError("instant must be timezone-aware")
    return instant.astimezone(UTC).strftime(_TIMESTAMP_FORMAT)


def parse_timestamp(text: str) -> datetime:
    return datetime.strptime(text, _TIMESTAMP_FORMAT).replace(tzinfo=UTC)
