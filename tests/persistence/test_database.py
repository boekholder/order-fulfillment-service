import sqlite3
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path

import pytest

from order_fulfillment.persistence.database import (
    connect,
    create_schema,
    format_timestamp,
    parse_timestamp,
    read_snapshot,
    transaction,
)


def count_warehouses(connection: sqlite3.Connection) -> int:
    count: int = connection.execute("SELECT COUNT(*) FROM warehouses").fetchone()[0]
    return count


def insert_warehouse(connection: sqlite3.Connection, code: str) -> None:
    connection.execute("INSERT INTO warehouses (code, name, priority) VALUES (?, ?, 3)", (code, code))


class TestConnection:
    def test_connect_enforces_foreign_keys(self, connection: sqlite3.Connection) -> None:
        with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"):
            connection.execute("INSERT INTO stock_levels (warehouse_code, sku, on_hand) VALUES ('NOPE', 'CHAIR', 4)")

    def test_connect_returns_rows_addressable_by_column_name(self, connection: sqlite3.Connection) -> None:
        insert_warehouse(connection, "BER")

        row = connection.execute("SELECT code, priority FROM warehouses").fetchone()

        assert (row["code"], row["priority"]) == ("BER", 3)

    def test_create_schema_can_run_twice_without_losing_data(self, connection: sqlite3.Connection) -> None:
        insert_warehouse(connection, "BER")

        create_schema(connection)

        assert count_warehouses(connection) == 1

    def test_connections_to_same_file_see_each_others_committed_changes(self, tmp_path: Path) -> None:
        first = connect(tmp_path / "shop.db")
        second = connect(tmp_path / "shop.db")
        try:
            create_schema(first)
            with transaction(first):
                insert_warehouse(first, "BER")

            assert count_warehouses(second) == 1
        finally:
            first.close()
            second.close()


class TestReadSnapshot:
    def test_read_snapshot_keeps_seeing_the_state_it_started_with_while_others_commit(self, tmp_path: Path) -> None:
        reader = connect(tmp_path / "shop.db")
        writer = connect(tmp_path / "shop.db")
        try:
            reader.execute("PRAGMA journal_mode = WAL")
            create_schema(reader)
            insert_warehouse(reader, "BER")
            with read_snapshot(reader):
                assert count_warehouses(reader) == 1
                insert_warehouse(writer, "HAM")
                assert count_warehouses(writer) == 2
                assert count_warehouses(reader) == 1
            assert count_warehouses(reader) == 2
        finally:
            reader.close()
            writer.close()

    def test_read_snapshot_discards_anything_written_inside_it(self, connection: sqlite3.Connection) -> None:
        with read_snapshot(connection):
            insert_warehouse(connection, "BER")

        assert count_warehouses(connection) == 0
        assert not connection.in_transaction

    def test_read_snapshot_ends_its_transaction_when_block_raises(self, connection: sqlite3.Connection) -> None:
        with pytest.raises(LookupError), read_snapshot(connection):
            raise LookupError("report failed")

        assert not connection.in_transaction

    def test_read_snapshot_raises_runtime_error_when_a_transaction_is_active(
        self, connection: sqlite3.Connection
    ) -> None:
        with transaction(connection):
            insert_warehouse(connection, "BER")
            with pytest.raises(RuntimeError, match="already active"), read_snapshot(connection):
                pass  # pragma: no cover

        assert count_warehouses(connection) == 1


class TestTransaction:
    def test_transaction_commits_all_statements_when_block_succeeds(self, connection: sqlite3.Connection) -> None:
        with transaction(connection):
            insert_warehouse(connection, "BER")
            insert_warehouse(connection, "HAM")

        assert count_warehouses(connection) == 2
        assert not connection.in_transaction

    def test_transaction_rolls_back_every_statement_when_block_raises(self, connection: sqlite3.Connection) -> None:
        insert_warehouse(connection, "MUC")

        with pytest.raises(LookupError), transaction(connection):
            insert_warehouse(connection, "BER")
            insert_warehouse(connection, "HAM")
            raise LookupError("abort")

        assert count_warehouses(connection) == 1
        assert not connection.in_transaction

    def test_transaction_rolls_back_when_a_statement_fails(self, connection: sqlite3.Connection) -> None:
        with pytest.raises(sqlite3.IntegrityError), transaction(connection):
            insert_warehouse(connection, "BER")
            insert_warehouse(connection, "BER")

        assert count_warehouses(connection) == 0

    def test_transaction_raises_runtime_error_when_nested(self, connection: sqlite3.Connection) -> None:
        with transaction(connection):
            insert_warehouse(connection, "BER")
            with pytest.raises(RuntimeError, match="already active"), transaction(connection):
                pass  # pragma: no cover

        assert count_warehouses(connection) == 1

    def test_transaction_blocks_writers_on_other_connections_until_it_ends(self, tmp_path: Path) -> None:
        first = connect(tmp_path / "shop.db")
        second = sqlite3.connect(tmp_path / "shop.db", autocommit=True, timeout=0.05)
        try:
            create_schema(first)
            with transaction(first):
                with pytest.raises(sqlite3.OperationalError, match="locked"):
                    second.execute("BEGIN IMMEDIATE")
                insert_warehouse(first, "BER")
            second.execute("BEGIN IMMEDIATE")
            second.execute("ROLLBACK")
        finally:
            first.close()
            second.close()


class TestTimestamps:
    def test_format_timestamp_writes_utc_with_fixed_microsecond_width(self) -> None:
        berlin = timezone(timedelta(hours=1))

        assert format_timestamp(datetime(2026, 3, 2, 10, 30, tzinfo=berlin)) == "2026-03-02T09:30:00.000000Z"
        assert format_timestamp(datetime(2026, 3, 2, 9, 30, 0, 250, tzinfo=UTC)) == "2026-03-02T09:30:00.000250Z"

    def test_format_timestamp_preserves_time_order_in_string_order(self) -> None:
        earlier = datetime(2026, 3, 2, 9, 30, 0, tzinfo=UTC)
        later = earlier + timedelta(microseconds=1)

        assert format_timestamp(earlier) < format_timestamp(later)

    def test_format_timestamp_raises_value_error_when_instant_is_naive(self) -> None:
        with pytest.raises(ValueError, match="timezone-aware"):
            format_timestamp(datetime(2026, 3, 2, 9, 30))

    def test_parse_timestamp_restores_the_formatted_utc_instant(self) -> None:
        instant = datetime(2026, 11, 30, 23, 59, 58, 123456, tzinfo=UTC)

        parsed = parse_timestamp(format_timestamp(instant))

        assert parsed == instant
        assert parsed.tzinfo is UTC
