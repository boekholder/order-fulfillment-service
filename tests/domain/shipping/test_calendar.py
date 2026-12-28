from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

import pytest
from hypothesis import given
from hypothesis import strategies as st

from order_fulfillment.domain.shipping import BusinessCalendar, Holiday, InvalidShippingSetupError

BERLIN = ZoneInfo("Europe/Berlin")
NEW_YORK = ZoneInfo("America/New_York")
HONOLULU = ZoneInfo("Pacific/Honolulu")
CUTOFF = time(15, 0)
GOOD_FRIDAY = date(2026, 4, 3)
EASTER_MONDAY = date(2026, 4, 6)
CALENDAR = BusinessCalendar([GOOD_FRIDAY, EASTER_MONDAY])


def utc(day: date, hour: int, minute: int = 0, microsecond: int = 0) -> datetime:
    return datetime(day.year, day.month, day.day, hour, minute, 0, microsecond, tzinfo=UTC)


class TestBusinessDays:
    @pytest.mark.parametrize(
        ("day", "expected"),
        [
            (date(2026, 3, 2), True),
            (date(2026, 3, 6), True),
            (date(2026, 3, 7), False),
            (date(2026, 3, 8), False),
            (GOOD_FRIDAY, False),
            (date(2026, 4, 2), True),
        ],
    )
    def test_is_business_day_is_true_from_monday_to_friday_except_holidays(self, day: date, expected: bool) -> None:
        assert CALENDAR.is_business_day(day) is expected

    def test_next_business_day_moves_from_friday_over_the_weekend_to_monday(self) -> None:
        assert CALENDAR.next_business_day(date(2026, 3, 6)) == date(2026, 3, 9)

    def test_next_business_day_skips_holidays_and_the_weekend_between_them(self) -> None:
        assert CALENDAR.next_business_day(date(2026, 4, 2)) == date(2026, 4, 7)

    def test_next_business_day_is_the_following_day_within_the_week(self) -> None:
        assert CALENDAR.next_business_day(date(2026, 3, 3)) == date(2026, 3, 4)

    def test_add_business_days_returns_the_day_itself_for_zero(self) -> None:
        assert CALENDAR.add_business_days(date(2026, 3, 7), 0) == date(2026, 3, 7)

    def test_add_business_days_counts_only_working_days(self) -> None:
        assert CALENDAR.add_business_days(date(2026, 3, 5), 3) == date(2026, 3, 10)

    def test_add_business_days_skips_easter_holidays(self) -> None:
        assert CALENDAR.add_business_days(date(2026, 4, 1), 2) == date(2026, 4, 7)

    def test_add_business_days_rejects_a_negative_count(self) -> None:
        with pytest.raises(ValueError, match="must not be negative"):
            CALENDAR.add_business_days(date(2026, 3, 2), -1)

    def test_holiday_raises_invalid_setup_when_name_is_blank(self) -> None:
        with pytest.raises(InvalidShippingSetupError, match="holiday name"):
            Holiday(GOOD_FRIDAY, " ")


class TestDispatchDate:
    def test_dispatch_date_is_today_when_parcel_is_ready_before_the_local_cutoff(self) -> None:
        assert CALENDAR.dispatch_date(utc(date(2026, 3, 2), 13, 59), BERLIN, CUTOFF) == date(2026, 3, 2)

    def test_dispatch_date_is_today_one_microsecond_before_the_cutoff(self) -> None:
        ready = utc(date(2026, 3, 2), 13, 59, 999_999)

        assert CALENDAR.dispatch_date(ready, BERLIN, CUTOFF) == date(2026, 3, 2)

    def test_dispatch_date_is_the_next_business_day_when_parcel_is_ready_exactly_at_the_cutoff(self) -> None:
        assert CALENDAR.dispatch_date(utc(date(2026, 3, 2), 14, 0), BERLIN, CUTOFF) == date(2026, 3, 3)

    def test_dispatch_date_compares_the_cutoff_with_local_winter_time(self) -> None:
        assert CALENDAR.dispatch_date(utc(date(2026, 3, 27), 13, 30), BERLIN, CUTOFF) == date(2026, 3, 27)

    def test_dispatch_date_compares_the_cutoff_with_local_summer_time(self) -> None:
        assert CALENDAR.dispatch_date(utc(date(2026, 3, 30), 13, 30), BERLIN, CUTOFF) == date(2026, 3, 31)

    def test_dispatch_date_uses_the_local_date_when_it_is_already_tomorrow_there(self) -> None:
        assert CALENDAR.dispatch_date(utc(date(2026, 3, 2), 23, 30), BERLIN, CUTOFF) == date(2026, 3, 3)

    def test_dispatch_date_uses_the_local_date_when_it_is_still_yesterday_there(self) -> None:
        ready = utc(date(2026, 3, 3), 0, 30)

        assert CALENDAR.dispatch_date(ready, HONOLULU, CUTOFF) == date(2026, 3, 2)

    def test_dispatch_date_applies_the_cutoff_in_the_warehouse_time_zone(self) -> None:
        ready = utc(date(2026, 3, 2), 19, 30)

        assert CALENDAR.dispatch_date(ready, BERLIN, CUTOFF) == date(2026, 3, 3)
        assert CALENDAR.dispatch_date(ready, NEW_YORK, CUTOFF) == date(2026, 3, 2)

    def test_dispatch_date_moves_a_friday_afternoon_parcel_to_monday(self) -> None:
        assert CALENDAR.dispatch_date(utc(date(2026, 3, 6), 15, 0), BERLIN, CUTOFF) == date(2026, 3, 9)

    def test_dispatch_date_moves_a_saturday_morning_parcel_to_monday(self) -> None:
        assert CALENDAR.dispatch_date(utc(date(2026, 3, 7), 8, 0), BERLIN, CUTOFF) == date(2026, 3, 9)

    def test_dispatch_date_moves_a_parcel_ready_on_a_holiday_to_the_next_business_day(self) -> None:
        assert CALENDAR.dispatch_date(utc(GOOD_FRIDAY, 8, 0), BERLIN, CUTOFF) == date(2026, 4, 7)


@given(start=st.dates(date(2026, 1, 1), date(2026, 12, 31)), count=st.integers(1, 30))
def test_add_business_days_lands_on_a_business_day_after_exactly_count_business_days(start: date, count: int) -> None:
    result = CALENDAR.add_business_days(start, count)

    days = [start + timedelta(days=offset) for offset in range(1, (result - start).days + 1)]
    assert CALENDAR.is_business_day(result)
    assert sum(CALENDAR.is_business_day(day) for day in days) == count


@given(instant=st.datetimes(datetime(2026, 1, 1), datetime(2026, 12, 31), timezones=st.just(UTC)))
def test_dispatch_date_is_a_business_day_not_before_the_local_day(instant: datetime) -> None:
    dispatch = CALENDAR.dispatch_date(instant, BERLIN, CUTOFF)

    local = instant.astimezone(BERLIN)
    assert CALENDAR.is_business_day(dispatch)
    assert dispatch >= local.date()
    assert (dispatch == local.date()) == (CALENDAR.is_business_day(local.date()) and local.time() < CUTOFF)
