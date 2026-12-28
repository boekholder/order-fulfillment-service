from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime
from zoneinfo import ZoneInfo

from order_fulfillment.domain.common.money import Money
from order_fulfillment.domain.reporting.sales import average, ratio_bp
from order_fulfillment.domain.reporting.window import ReportWindow


@dataclass(frozen=True, slots=True)
class Delivery:
    """A delivered parcel: the day it was promised for and when it arrived.

    The promise was made in the time zone of the warehouse the parcel left from, so arrival is judged by the local day
    there.
    """

    promised_date: date
    delivered_at: datetime
    time_zone: str

    @property
    def is_on_time(self) -> bool:
        return self.delivered_at.astimezone(ZoneInfo(self.time_zone)).date() <= self.promised_date


@dataclass(frozen=True, slots=True)
class Kpis:
    """Key figures of the orders in one currency over a window.

    Orders count for the day they were placed, payments for the day they were captured and parcels for the day they
    left. Delivery figures cover the parcels that left in the window and have arrived by now.
    """

    window: ReportWindow
    currency: str
    orders_placed: int
    orders_cancelled: int
    orders_paid: int
    sales: Money
    shipments_dispatched: int
    shipments_delivered: int
    shipments_on_time: int

    @property
    def cancellation_rate_bp(self) -> int | None:
        """Cancelled orders as a share of the orders placed in the window."""
        return ratio_bp(self.orders_cancelled, self.orders_placed)

    @property
    def average_order_value(self) -> Money | None:
        return average(self.sales, self.orders_paid)

    @property
    def on_time_rate_bp(self) -> int | None:
        """Parcels that arrived by their promised day as a share of the delivered parcels."""
        return ratio_bp(self.shipments_on_time, self.shipments_delivered)


def build_kpis(
    window: ReportWindow,
    currency: str,
    orders_placed: int,
    orders_cancelled: int,
    orders_paid: int,
    sales: Money,
    shipments_dispatched: int,
    deliveries: Sequence[Delivery],
) -> Kpis:
    return Kpis(
        window=window,
        currency=currency,
        orders_placed=orders_placed,
        orders_cancelled=orders_cancelled,
        orders_paid=orders_paid,
        sales=sales,
        shipments_dispatched=shipments_dispatched,
        shipments_delivered=len(deliveries),
        shipments_on_time=sum(1 for delivery in deliveries if delivery.is_on_time),
    )
