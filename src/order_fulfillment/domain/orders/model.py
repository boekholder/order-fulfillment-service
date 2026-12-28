from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, replace
from datetime import datetime
from enum import StrEnum

from order_fulfillment.domain.common.money import Money, sum_money
from order_fulfillment.domain.orders.errors import (
    InvalidOrderError,
    InvalidOrderTransitionError,
    ShipmentExceedsOrderError,
)
from order_fulfillment.domain.pricing.quote import Quote


class OrderStatus(StrEnum):
    PLACED = "PLACED"
    PAID = "PAID"
    PARTIALLY_SHIPPED = "PARTIALLY_SHIPPED"
    SHIPPED = "SHIPPED"
    DELIVERED = "DELIVERED"
    CANCELLED = "CANCELLED"


class OrderAction(StrEnum):
    PAY = "PAY"
    SHIP_PARTIALLY = "SHIP_PARTIALLY"
    SHIP = "SHIP"
    DELIVER = "DELIVER"
    CANCEL = "CANCEL"


class CancellationReason(StrEnum):
    CUSTOMER_REQUEST = "CUSTOMER_REQUEST"
    PAYMENT_DECLINED = "PAYMENT_DECLINED"
    RESERVATION_EXPIRED = "RESERVATION_EXPIRED"


TRANSITIONS: Mapping[tuple[OrderStatus, OrderAction], OrderStatus] = {
    (OrderStatus.PLACED, OrderAction.PAY): OrderStatus.PAID,
    (OrderStatus.PLACED, OrderAction.CANCEL): OrderStatus.CANCELLED,
    (OrderStatus.PAID, OrderAction.SHIP_PARTIALLY): OrderStatus.PARTIALLY_SHIPPED,
    (OrderStatus.PAID, OrderAction.SHIP): OrderStatus.SHIPPED,
    (OrderStatus.PAID, OrderAction.CANCEL): OrderStatus.CANCELLED,
    (OrderStatus.PARTIALLY_SHIPPED, OrderAction.SHIP_PARTIALLY): OrderStatus.PARTIALLY_SHIPPED,
    (OrderStatus.PARTIALLY_SHIPPED, OrderAction.SHIP): OrderStatus.SHIPPED,
    (OrderStatus.PARTIALLY_SHIPPED, OrderAction.CANCEL): OrderStatus.CANCELLED,
    (OrderStatus.SHIPPED, OrderAction.DELIVER): OrderStatus.DELIVERED,
}
"""The order life cycle. Every pair not listed is forbidden; DELIVERED and CANCELLED are final.

Shipping is recorded per shipment: SHIP_PARTIALLY when items remain, SHIP for the shipment that completes the order.
Cancelling a partially shipped order cancels what has not been shipped yet.
"""


def next_status(status: OrderStatus, action: OrderAction) -> OrderStatus | None:
    """The status an action leads to, or ``None`` if the action is not allowed in the status."""
    return TRANSITIONS.get((status, action))


def allowed_actions(status: OrderStatus) -> list[OrderAction]:
    """The actions allowed in a status, in the order in which ``OrderAction`` declares them."""
    return [action for action in OrderAction if (status, action) in TRANSITIONS]


@dataclass(frozen=True, slots=True)
class LinePart:
    """The units of one variant an order line consists of, and how many of them have been shipped.

    A variant line has a single part, the variant itself; a bundle line has one part per contained variant. The parts
    are frozen when the order is placed, so later changes to a bundle do not affect it.
    """

    sku: str
    quantity: int
    shipped: int = 0

    @property
    def unshipped(self) -> int:
        return self.quantity - self.shipped


@dataclass(frozen=True, slots=True)
class OrderLine:
    """An ordered item with the prices that were agreed when the order was placed.

    ``line_discount`` comes from item and category discounts, ``order_discount`` is the line's share of the order
    discounts. Tax is charged on ``net``. ``parts`` lists the variants to ship, ordered by SKU.
    """

    line_no: int
    sku: str
    quantity: int
    unit_price: Money
    line_discount: Money
    order_discount: Money
    tax_rate_bp: int
    tax: Money
    parts: tuple[LinePart, ...]

    @property
    def subtotal(self) -> Money:
        return self.unit_price.times(self.quantity)

    @property
    def discount(self) -> Money:
        return self.line_discount + self.order_discount

    @property
    def net(self) -> Money:
        return self.subtotal - self.discount

    @property
    def gross(self) -> Money:
        return self.net + self.tax

    @property
    def units(self) -> int:
        return sum(part.quantity for part in self.parts)

    @property
    def shipped_units(self) -> int:
        return sum(part.shipped for part in self.parts)

    @property
    def unshipped_value(self) -> Money:
        """The part of the gross amount that pays for units not shipped yet.

        Every unit of the line counts the same, whatever variant it is; the cents are split with ``Money.allocate``, so
        the shipped and the unshipped value add up to the gross amount.
        """
        return self.gross.allocate([self.shipped_units, self.units - self.shipped_units])[1]


@dataclass(frozen=True, slots=True)
class Order:
    """An order and where it stands in its life cycle.

    ``version`` counts the stored changes; it lets the repository detect that someone else changed the order between
    reading and writing it. ``cancellation_reason`` is set exactly when the order is cancelled. ``destination`` is the
    delivery zone the order is shipped to.
    """

    id: str
    status: OrderStatus
    currency: str
    coupon_code: str | None
    lines: tuple[OrderLine, ...]
    reservation_id: str
    destination: str
    placed_at: datetime
    updated_at: datetime
    version: int = 1
    cancellation_reason: CancellationReason | None = None

    def __post_init__(self) -> None:
        if not self.lines:
            raise InvalidOrderError("an order needs at least one line")
        if (self.status is OrderStatus.CANCELLED) != (self.cancellation_reason is not None):
            raise InvalidOrderError("a cancellation reason is required for, and only for, cancelled orders")

    @classmethod
    def place(
        cls,
        order_id: str,
        quote: Quote,
        contents: Mapping[str, Mapping[str, int]],
        reservation_id: str,
        destination: str,
        now: datetime,
    ) -> Order:
        """Freezes the prices of a quote into a new order, keeping the quote's line order.

        ``contents`` gives, per ordered SKU, the variants contained in one unit of it.
        """
        lines = tuple(
            OrderLine(
                line_no=line_no,
                sku=line.sku,
                quantity=line.quantity,
                unit_price=line.unit_price,
                line_discount=line.line_discount,
                order_discount=line.order_discount,
                tax_rate_bp=line.tax_rate_bp,
                tax=line.tax,
                parts=tuple(
                    LinePart(sku, per_unit * line.quantity) for sku, per_unit in sorted(contents[line.sku].items())
                ),
            )
            for line_no, line in enumerate(quote.lines, start=1)
        )
        return cls(
            order_id,
            OrderStatus.PLACED,
            quote.currency,
            quote.coupon_code,
            lines,
            reservation_id,
            destination,
            now,
            now,
        )

    @property
    def subtotal(self) -> Money:
        return self._sum(line.subtotal for line in self.lines)

    @property
    def discount_total(self) -> Money:
        return self._sum(line.discount for line in self.lines)

    @property
    def net_total(self) -> Money:
        return self._sum(line.net for line in self.lines)

    @property
    def tax_total(self) -> Money:
        return self._sum(line.tax for line in self.lines)

    @property
    def gross_total(self) -> Money:
        return self._sum(line.gross for line in self.lines)

    @property
    def unshipped_value_total(self) -> Money:
        return self._sum(line.unshipped_value for line in self.lines)

    def allowed_actions(self) -> list[OrderAction]:
        return allowed_actions(self.status)

    def mark_paid(self, now: datetime) -> Order:
        return self._apply(OrderAction.PAY, now)

    def record_shipment(self, items: Mapping[str, int], now: datetime) -> Order:
        """Records that the given units per variant have left for the customer.

        Units of a variant count towards the lines that contain it in line order, filling up each line before the
        next. The shipment completes the order once every unit of every line has been shipped. Raises
        ``ShipmentExceedsOrderError`` if more units of a variant are shipped than are still outstanding; an order that
        cannot ship at all is rejected first.
        """
        if next_status(self.status, OrderAction.SHIP) is None:
            raise InvalidOrderTransitionError(self.id, self.status.value, OrderAction.SHIP.value)
        remaining = dict(items)
        lines: list[OrderLine] = []
        for line in self.lines:
            parts: list[LinePart] = []
            for part in line.parts:
                taken = min(remaining.get(part.sku, 0), part.unshipped)
                if taken:
                    remaining[part.sku] -= taken
                    part = replace(part, shipped=part.shipped + taken)
                parts.append(part)
            lines.append(replace(line, parts=tuple(parts)))
        for sku in sorted(remaining):
            if remaining[sku] > 0:
                raise ShipmentExceedsOrderError(self.id, sku, items[sku], items[sku] - remaining[sku])
        complete = all(line.shipped_units == line.units for line in lines)
        shipped = self._apply(OrderAction.SHIP if complete else OrderAction.SHIP_PARTIALLY, now)
        return replace(shipped, lines=tuple(lines))

    def mark_delivered(self, now: datetime) -> Order:
        return self._apply(OrderAction.DELIVER, now)

    def cancel(self, reason: CancellationReason, now: datetime) -> Order:
        return self._apply(OrderAction.CANCEL, now, cancellation_reason=reason)

    def _apply(
        self, action: OrderAction, now: datetime, cancellation_reason: CancellationReason | None = None
    ) -> Order:
        target = next_status(self.status, action)
        if target is None:
            raise InvalidOrderTransitionError(self.id, self.status.value, action.value)
        return replace(
            self,
            status=target,
            updated_at=now,
            version=self.version + 1,
            cancellation_reason=cancellation_reason,
        )

    def _sum(self, amounts: Iterable[Money]) -> Money:
        return sum_money(list(amounts), self.currency)
