from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from enum import StrEnum
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from order_fulfillment.domain.reporting.errors import InvalidReportRequestError

MAX_WINDOW_DAYS = 366
"""The longest window a report may cover, in days: a full leap year."""


class Granularity(StrEnum):
    """How a report groups days. Weeks start on Monday (ISO 8601), months on their first day."""

    DAY = "DAY"
    WEEK = "WEEK"
    MONTH = "MONTH"


def period_start(day: date, granularity: Granularity) -> date:
    """The first day of the calendar day, week or month that contains ``day``."""
    match granularity:
        case Granularity.DAY:
            return day
        case Granularity.WEEK:
            return day - timedelta(days=day.weekday())
        case Granularity.MONTH:
            return day.replace(day=1)


def period_end(day: date, granularity: Granularity) -> date:
    """The last day of the calendar day, week or month that contains ``day``."""
    match granularity:
        case Granularity.DAY:
            return day
        case Granularity.WEEK:
            return period_start(day, granularity) + timedelta(days=6)
        case Granularity.MONTH:
            first_of_next = (day.replace(day=28) + timedelta(days=4)).replace(day=1)
            return first_of_next - timedelta(days=1)


@dataclass(frozen=True, slots=True)
class Bucket:
    """One period of a report: the local days ``first_day`` to ``last_day``, both included."""

    first_day: date
    last_day: date


@dataclass(frozen=True, slots=True)
class ReportWindow:
    """The local calendar days ``first_day`` to ``last_day``, both included, as seen in ``time_zone``.

    Everything that happens in the window is reported on the local day it happened on: an order paid at 23:30 UTC
    counts for the next day in Berlin. Days are whole local days, so a day on which the clocks change is 23 or 25
    hours long.
    """

    first_day: date
    last_day: date
    time_zone: str

    def __post_init__(self) -> None:
        try:
            ZoneInfo(self.time_zone)
        except (ZoneInfoNotFoundError, ValueError) as error:
            raise InvalidReportRequestError(f"unknown time zone: {self.time_zone!r}") from error
        if self.last_day < self.first_day:
            raise InvalidReportRequestError(f"the window ends on {self.last_day}, before it starts on {self.first_day}")
        if self.days > MAX_WINDOW_DAYS:
            raise InvalidReportRequestError(f"a report covers at most {MAX_WINDOW_DAYS} days, got {self.days}")

    @property
    def zone_info(self) -> ZoneInfo:
        return ZoneInfo(self.time_zone)

    @property
    def days(self) -> int:
        return (self.last_day - self.first_day).days + 1

    @property
    def start(self) -> datetime:
        """The first instant of the window, in UTC."""
        return self._midnight(self.first_day)

    @property
    def end(self) -> datetime:
        """The first instant after the window, in UTC."""
        return self._midnight(self.last_day + timedelta(days=1))

    def local_day(self, instant: datetime) -> date:
        return instant.astimezone(self.zone_info).date()

    def contains(self, instant: datetime) -> bool:
        return self.start <= instant < self.end

    def buckets(self, granularity: Granularity) -> list[Bucket]:
        """The periods of the window in calendar order.

        The first and the last period are cut off at the window's edges, so every day of the window lies in exactly
        one period and no period reaches outside the window.
        """
        buckets: list[Bucket] = []
        day = self.first_day
        while day <= self.last_day:
            last = min(period_end(day, granularity), self.last_day)
            buckets.append(Bucket(day, last))
            day = last + timedelta(days=1)
        return buckets

    def bucket_start(self, instant: datetime, granularity: Granularity) -> date:
        """The first day of the period of the window that the instant falls into."""
        return max(period_start(self.local_day(instant), granularity), self.first_day)

    def _midnight(self, day: date) -> datetime:
        return datetime.combine(day, time.min, tzinfo=self.zone_info).astimezone(UTC)
