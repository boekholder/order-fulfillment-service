from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from order_fulfillment.domain.shipping.network import require_name

_SATURDAY = 5


@dataclass(frozen=True, slots=True)
class Holiday:
    """A day without pick-up or delivery."""

    day: date
    name: str

    def __post_init__(self) -> None:
        require_name(self.name, "holiday")


class BusinessCalendar:
    """Working days of the carrier: Monday to Friday, except holidays."""

    def __init__(self, holidays: Iterable[date] = ()) -> None:
        self._holidays = frozenset(holidays)

    def is_business_day(self, day: date) -> bool:
        return day.weekday() < _SATURDAY and day not in self._holidays

    def next_business_day(self, day: date) -> date:
        """The first business day after ``day``."""
        candidate = day + timedelta(days=1)
        while not self.is_business_day(candidate):
            candidate += timedelta(days=1)
        return candidate

    def add_business_days(self, day: date, count: int) -> date:
        """The day ``count`` business days after ``day``; ``day`` itself for zero."""
        if count < 0:
            raise ValueError("count must not be negative")
        for _ in range(count):
            day = self.next_business_day(day)
        return day

    def dispatch_date(self, now: datetime, time_zone: ZoneInfo, cutoff: time) -> date:
        """The local day on which a parcel handed over at ``now`` leaves the warehouse.

        The carrier collects on business days; a parcel ready before the warehouse's local cutoff goes the same day,
        one ready at or after the cutoff, or on a day without collection, goes on the next business day.
        """
        local = now.astimezone(time_zone)
        today = local.date()
        if self.is_business_day(today) and local.time() < cutoff:
            return today
        return self.next_business_day(today)
