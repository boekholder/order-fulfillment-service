from datetime import UTC, datetime, timedelta, timezone

import pytest

from order_fulfillment.domain.common import FixedClock, SystemClock

BERLIN_WINTER = timezone(timedelta(hours=1))


def test_fixed_clock_returns_given_instant_until_changed() -> None:
    clock = FixedClock(datetime(2026, 3, 1, 9, 30, tzinfo=UTC))

    assert clock.now() == datetime(2026, 3, 1, 9, 30, tzinfo=UTC)
    assert clock.now() == datetime(2026, 3, 1, 9, 30, tzinfo=UTC)


def test_fixed_clock_normalizes_offset_instant_to_utc() -> None:
    clock = FixedClock(datetime(2026, 1, 15, 0, 30, tzinfo=BERLIN_WINTER))

    now = clock.now()

    assert now == datetime(2026, 1, 14, 23, 30, tzinfo=UTC)
    assert now.tzinfo is UTC


def test_fixed_clock_raises_value_error_when_instant_is_naive() -> None:
    with pytest.raises(ValueError, match="timezone-aware"):
        FixedClock(datetime(2026, 1, 1, 12, 0))


def test_fixed_clock_set_moves_to_new_instant_in_utc() -> None:
    clock = FixedClock(datetime(2026, 1, 1, tzinfo=UTC))

    clock.set(datetime(2026, 6, 1, 8, 0, tzinfo=BERLIN_WINTER))

    assert clock.now() == datetime(2026, 6, 1, 7, 0, tzinfo=UTC)
    assert clock.now().tzinfo is UTC


def test_fixed_clock_set_raises_value_error_when_instant_is_naive() -> None:
    clock = FixedClock(datetime(2026, 1, 1, tzinfo=UTC))

    with pytest.raises(ValueError, match="timezone-aware"):
        clock.set(datetime(2026, 1, 2))

    assert clock.now() == datetime(2026, 1, 1, tzinfo=UTC)


def test_fixed_clock_advance_moves_forward_by_exact_delta() -> None:
    clock = FixedClock(datetime(2026, 12, 31, 23, 59, tzinfo=UTC))

    clock.advance(timedelta(minutes=2))

    assert clock.now() == datetime(2027, 1, 1, 0, 1, tzinfo=UTC)


def test_fixed_clock_advance_by_zero_keeps_instant() -> None:
    clock = FixedClock(datetime(2026, 5, 5, tzinfo=UTC))

    clock.advance(timedelta(0))

    assert clock.now() == datetime(2026, 5, 5, tzinfo=UTC)


def test_fixed_clock_advance_raises_value_error_and_keeps_instant_when_delta_is_negative() -> None:
    clock = FixedClock(datetime(2026, 5, 5, tzinfo=UTC))

    with pytest.raises(ValueError, match="backwards"):
        clock.advance(timedelta(microseconds=-1))

    assert clock.now() == datetime(2026, 5, 5, tzinfo=UTC)


def test_system_clock_returns_current_instant_in_utc() -> None:
    before = datetime.now(UTC)
    now = SystemClock().now()
    after = datetime.now(UTC)

    assert now.tzinfo is UTC
    assert before <= now <= after
