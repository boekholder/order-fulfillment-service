import itertools
from datetime import UTC, date, datetime, timedelta

import pytest
from hypothesis import given
from hypothesis import strategies as st

from order_fulfillment.domain.reporting import (
    MAX_WINDOW_DAYS,
    Bucket,
    Granularity,
    InvalidReportRequestError,
    ReportWindow,
    period_end,
    period_start,
)

BERLIN = "Europe/Berlin"
ZONES = ["UTC", BERLIN, "America/New_York", "Asia/Kolkata", "Australia/Lord_Howe", "Pacific/Chatham"]


def utc(year: int, month: int, day: int, hour: int, minute: int = 0) -> datetime:
    return datetime(year, month, day, hour, minute, tzinfo=UTC)


class TestPeriods:
    @pytest.mark.parametrize(
        ("day", "granularity", "start", "end"),
        [
            (date(2026, 3, 4), Granularity.DAY, date(2026, 3, 4), date(2026, 3, 4)),
            (date(2026, 3, 4), Granularity.WEEK, date(2026, 3, 2), date(2026, 3, 8)),
            (date(2026, 3, 2), Granularity.WEEK, date(2026, 3, 2), date(2026, 3, 8)),
            (date(2026, 3, 8), Granularity.WEEK, date(2026, 3, 2), date(2026, 3, 8)),
            (date(2026, 1, 1), Granularity.WEEK, date(2025, 12, 29), date(2026, 1, 4)),
            (date(2026, 3, 17), Granularity.MONTH, date(2026, 3, 1), date(2026, 3, 31)),
            (date(2026, 4, 30), Granularity.MONTH, date(2026, 4, 1), date(2026, 4, 30)),
            (date(2026, 2, 1), Granularity.MONTH, date(2026, 2, 1), date(2026, 2, 28)),
            (date(2028, 2, 10), Granularity.MONTH, date(2028, 2, 1), date(2028, 2, 29)),
            (date(2026, 12, 31), Granularity.MONTH, date(2026, 12, 1), date(2026, 12, 31)),
        ],
    )
    def test_period_start_and_end_enclose_the_calendar_day_week_or_month_of_the_day(
        self, day: date, granularity: Granularity, start: date, end: date
    ) -> None:
        assert (period_start(day, granularity), period_end(day, granularity)) == (start, end)

    @given(st.dates(date(2000, 1, 1), date(2100, 12, 31)), st.sampled_from(Granularity))
    def test_period_contains_the_day_and_the_next_period_starts_the_day_after_it_ends(
        self, day: date, granularity: Granularity
    ) -> None:
        start, end = period_start(day, granularity), period_end(day, granularity)

        assert start <= day <= end
        assert period_start(end, granularity) == start
        assert period_start(end + timedelta(days=1), granularity) == end + timedelta(days=1)


class TestWindowValidation:
    def test_window_accepts_a_single_day(self) -> None:
        assert ReportWindow(date(2026, 3, 2), date(2026, 3, 2), BERLIN).days == 1

    def test_window_raises_invalid_report_request_when_it_ends_before_it_starts(self) -> None:
        with pytest.raises(InvalidReportRequestError, match="before it starts"):
            ReportWindow(date(2026, 3, 2), date(2026, 3, 1), BERLIN)

    def test_window_accepts_exactly_the_maximum_number_of_days(self) -> None:
        window = ReportWindow(date(2026, 1, 1), date(2027, 1, 1), BERLIN)

        assert window.days == MAX_WINDOW_DAYS == 366

    def test_window_raises_invalid_report_request_when_it_is_one_day_longer_than_allowed(self) -> None:
        with pytest.raises(InvalidReportRequestError, match="at most 366 days, got 367"):
            ReportWindow(date(2026, 1, 1), date(2027, 1, 2), BERLIN)

    @pytest.mark.parametrize("time_zone", ["Mars/Olympus", "", "../etc/passwd", "CET+1"])
    def test_window_raises_invalid_report_request_when_time_zone_is_unknown(self, time_zone: str) -> None:
        with pytest.raises(InvalidReportRequestError, match="unknown time zone"):
            ReportWindow(date(2026, 3, 2), date(2026, 3, 2), time_zone)


class TestWindowInstants:
    def test_start_and_end_are_local_midnights_in_utc(self) -> None:
        window = ReportWindow(date(2026, 3, 2), date(2026, 3, 4), BERLIN)

        assert (window.start, window.end) == (utc(2026, 3, 1, 23), utc(2026, 3, 4, 23))

    def test_start_lies_after_utc_midnight_in_time_zones_west_of_utc(self) -> None:
        window = ReportWindow(date(2026, 3, 2), date(2026, 3, 2), "America/New_York")

        assert (window.start, window.end) == (utc(2026, 3, 2, 5), utc(2026, 3, 3, 5))

    def test_start_honours_offsets_of_half_an_hour(self) -> None:
        window = ReportWindow(date(2026, 3, 2), date(2026, 3, 2), "Asia/Kolkata")

        assert (window.start, window.end) == (utc(2026, 3, 1, 18, 30), utc(2026, 3, 2, 18, 30))

    def test_day_on_which_clocks_go_forward_lasts_23_hours(self) -> None:
        window = ReportWindow(date(2026, 3, 29), date(2026, 3, 29), BERLIN)

        assert (window.start, window.end) == (utc(2026, 3, 28, 23), utc(2026, 3, 29, 22))

    def test_day_on_which_clocks_go_back_lasts_25_hours(self) -> None:
        window = ReportWindow(date(2026, 10, 25), date(2026, 10, 25), BERLIN)

        assert (window.start, window.end) == (utc(2026, 10, 24, 22), utc(2026, 10, 25, 23))

    def test_contains_includes_the_start_and_excludes_the_end(self) -> None:
        window = ReportWindow(date(2026, 3, 2), date(2026, 3, 2), BERLIN)
        tick = timedelta(microseconds=1)

        assert window.contains(window.start)
        assert window.contains(window.end - tick)
        assert not window.contains(window.start - tick)
        assert not window.contains(window.end)

    def test_local_day_of_a_late_evening_instant_is_the_next_day_east_of_utc(self) -> None:
        window = ReportWindow(date(2026, 3, 1), date(2026, 3, 31), BERLIN)

        assert window.local_day(utc(2026, 3, 2, 23, 30)) == date(2026, 3, 3)
        assert window.local_day(utc(2026, 3, 2, 22, 59)) == date(2026, 3, 2)

    def test_local_day_uses_summer_time_after_the_clocks_went_forward(self) -> None:
        window = ReportWindow(date(2026, 3, 1), date(2026, 4, 30), BERLIN)

        assert window.local_day(utc(2026, 3, 28, 23, 30)) == date(2026, 3, 29)
        assert window.local_day(utc(2026, 3, 29, 22, 30)) == date(2026, 3, 30)
        assert window.local_day(utc(2026, 3, 29, 21, 59)) == date(2026, 3, 29)

    @given(
        st.sampled_from(ZONES),
        st.dates(date(2026, 1, 1), date(2026, 12, 31)),
        st.integers(0, 40),
        st.datetimes(datetime(2025, 12, 1), datetime(2027, 2, 1), timezones=st.just(UTC)),
    )
    def test_instant_lies_in_the_window_exactly_when_its_local_day_does(
        self, time_zone: str, first_day: date, length: int, instant: datetime
    ) -> None:
        window = ReportWindow(first_day, first_day + timedelta(days=length), time_zone)

        local_day = window.local_day(instant)

        assert window.contains(instant) == (window.first_day <= local_day <= window.last_day)


class TestBuckets:
    def test_daily_buckets_list_every_day_of_the_window(self) -> None:
        window = ReportWindow(date(2026, 3, 30), date(2026, 4, 2), BERLIN)

        assert window.buckets(Granularity.DAY) == [
            Bucket(date(2026, 3, 30), date(2026, 3, 30)),
            Bucket(date(2026, 3, 31), date(2026, 3, 31)),
            Bucket(date(2026, 4, 1), date(2026, 4, 1)),
            Bucket(date(2026, 4, 2), date(2026, 4, 2)),
        ]

    def test_weekly_buckets_run_from_monday_to_sunday_and_are_cut_at_the_window_edges(self) -> None:
        window = ReportWindow(date(2026, 3, 4), date(2026, 3, 20), BERLIN)

        assert window.buckets(Granularity.WEEK) == [
            Bucket(date(2026, 3, 4), date(2026, 3, 8)),
            Bucket(date(2026, 3, 9), date(2026, 3, 15)),
            Bucket(date(2026, 3, 16), date(2026, 3, 20)),
        ]

    def test_weekly_buckets_are_whole_weeks_when_the_window_starts_on_monday_and_ends_on_sunday(self) -> None:
        window = ReportWindow(date(2026, 3, 2), date(2026, 3, 15), BERLIN)

        assert window.buckets(Granularity.WEEK) == [
            Bucket(date(2026, 3, 2), date(2026, 3, 8)),
            Bucket(date(2026, 3, 9), date(2026, 3, 15)),
        ]

    def test_monthly_buckets_follow_calendar_months_and_are_cut_at_the_window_edges(self) -> None:
        window = ReportWindow(date(2026, 1, 15), date(2026, 3, 10), BERLIN)

        assert window.buckets(Granularity.MONTH) == [
            Bucket(date(2026, 1, 15), date(2026, 1, 31)),
            Bucket(date(2026, 2, 1), date(2026, 2, 28)),
            Bucket(date(2026, 3, 1), date(2026, 3, 10)),
        ]

    def test_single_bucket_covers_a_window_inside_one_month(self) -> None:
        window = ReportWindow(date(2026, 3, 3), date(2026, 3, 5), BERLIN)

        assert window.buckets(Granularity.MONTH) == [Bucket(date(2026, 3, 3), date(2026, 3, 5))]

    def test_bucket_start_uses_the_local_day_of_the_instant(self) -> None:
        late_evening = utc(2026, 3, 2, 23, 30)

        in_berlin = ReportWindow(date(2026, 3, 1), date(2026, 3, 31), BERLIN)
        in_utc = ReportWindow(date(2026, 3, 1), date(2026, 3, 31), "UTC")

        assert in_berlin.bucket_start(late_evening, Granularity.DAY) == date(2026, 3, 3)
        assert in_utc.bucket_start(late_evening, Granularity.DAY) == date(2026, 3, 2)

    def test_bucket_start_is_the_window_start_when_the_period_began_before_the_window(self) -> None:
        window = ReportWindow(date(2026, 3, 4), date(2026, 3, 20), BERLIN)

        assert window.bucket_start(utc(2026, 3, 5, 12), Granularity.WEEK) == date(2026, 3, 4)
        assert window.bucket_start(utc(2026, 3, 9, 12), Granularity.WEEK) == date(2026, 3, 9)

    @given(
        st.sampled_from(ZONES),
        st.dates(date(2025, 1, 1), date(2028, 12, 31)),
        st.integers(1, MAX_WINDOW_DAYS),
        st.sampled_from(Granularity),
    )
    def test_buckets_cover_every_day_of_the_window_once_and_never_span_two_periods(
        self, time_zone: str, first_day: date, days: int, granularity: Granularity
    ) -> None:
        window = ReportWindow(first_day, first_day + timedelta(days=days - 1), time_zone)

        buckets = window.buckets(granularity)

        assert buckets[0].first_day == window.first_day
        assert buckets[-1].last_day == window.last_day
        for earlier, later in itertools.pairwise(buckets):
            assert later.first_day == earlier.last_day + timedelta(days=1)
        for bucket in buckets:
            assert bucket.first_day <= bucket.last_day
            assert period_start(bucket.first_day, granularity) == period_start(bucket.last_day, granularity)
        assert sum((b.last_day - b.first_day).days + 1 for b in buckets) == window.days

    @given(
        st.sampled_from(ZONES),
        st.sampled_from(Granularity),
        st.datetimes(datetime(2026, 1, 1), datetime(2026, 12, 18), timezones=st.just(UTC)),
    )
    def test_bucket_start_names_the_bucket_that_holds_the_local_day_of_the_instant(
        self, time_zone: str, granularity: Granularity, instant: datetime
    ) -> None:
        window = ReportWindow(date(2025, 12, 20), date(2026, 12, 20), time_zone)

        start = window.bucket_start(instant, granularity)

        bucket = next(b for b in window.buckets(granularity) if b.first_day == start)
        assert bucket.first_day <= window.local_day(instant) <= bucket.last_day
