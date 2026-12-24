from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, replace
from datetime import datetime
from enum import StrEnum

from order_fulfillment.domain.common.money import Money, sum_money
from order_fulfillment.domain.common.sku import is_valid_sku
from order_fulfillment.domain.orders.errors import InvalidOrderError, InvalidOrderTransitionError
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
class OrderLine:
    """An ordered item with the prices that were agreed when the order was placed.

    ``line_discount`` comes from item and category discounts, ``order_discount`` is the line's share of the order
    discounts. Tax is charged on ``net``.
    """

    line_no: int
    sku: str
    quantity: int
    unit_price: Money
    line_discount: Money
    order_discount: Money
    tax_rate_bp: int
    tax: Money

    def __post_init__(self) -> None:
        if type(self.line_no) is not int or self.line_no < 1:
            raise InvalidOrderError(f"line_no must be a positive integer, got {self.line_no!r}")
        if not is_valid_sku(self.sku):
            raise InvalidOrderError(f"invalid sku: {self.sku!r}")
        if type(self.quantity) is not int or self.quantity <= 0:
            raise InvalidOrderError(f"quantity must be a positive integer, got {self.quantity!r}")
        currency = self.unit_price.currency
        for amount in (self.line_discount, self.order_discount, self.tax):
            if amount.currency != currency:
                raise InvalidOrderError(f"line {self.line_no} mixes {currency} and {amount.currency}")
        for amount in (self.unit_price, self.line_discount, self.order_discount, self.tax):
            if amount.is_negative():
                raise InvalidOrderError(f"line {self.line_no} has a negative amount")
        if self.discount > self.subtotal:
            raise InvalidOrderError(f"line {self.line_no} is discounted below zero")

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


@dataclass(frozen=True, slots=True)
class Order:
    """An order and where it stands in its life cycle.

    ``version`` counts the stored changes; it lets the repository detect that someone else changed the order between
    reading and writing it. ``cancellation_reason`` is set exactly when the order is cancelled.
    """

    id: str
    status: OrderStatus
    currency: str
    coupon_code: str | None
    lines: tuple[OrderLine, ...]
    reservation_id: str
    placed_at: datetime
    updated_at: datetime
    version: int = 1
    cancellation_reason: CancellationReason | None = None

    def __post_init__(self) -> None:
        if not self.id.strip():
            raise InvalidOrderError("order id must not be empty")
        if not self.reservation_id.strip():
            raise InvalidOrderError("reservation_id must not be empty")
        if not self.lines:
            raise InvalidOrderError("an order needs at least one line")
        if [line.line_no for line in self.lines] != list(range(1, len(self.lines) + 1)):
            raise InvalidOrderError("lines must be numbered 1, 2, 3, ... in order")
        if len({line.sku for line in self.lines}) != len(self.lines):
            raise InvalidOrderError("every sku may appear only once")
        for line in self.lines:
            if line.unit_price.currency != self.currency:
                raise InvalidOrderError(f"line {line.line_no} is in {line.unit_price.currency}, not {self.currency}")
        if self.placed_at.utcoffset() is None or self.updated_at.utcoffset() is None:
            raise InvalidOrderError("timestamps must be timezone-aware")
        if self.updated_at < self.placed_at:
            raise InvalidOrderError("updated_at must not be before placed_at")
        if type(self.version) is not int or self.version < 1:
            raise InvalidOrderError(f"version must be a positive integer, got {self.version!r}")
        if (self.status is OrderStatus.CANCELLED) != (self.cancellation_reason is not None):
            raise InvalidOrderError("a cancellation reason is required for, and only for, cancelled orders")

    @classmethod
    def place(cls, order_id: str, quote: Quote, reservation_id: str, now: datetime) -> Order:
        """Freezes the prices of a quote into a new order, keeping the quote's line order."""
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
            )
            for line_no, line in enumerate(quote.lines, start=1)
        )
        return cls(order_id, OrderStatus.PLACED, quote.currency, quote.coupon_code, lines, reservation_id, now, now)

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

    def allowed_actions(self) -> list[OrderAction]:
        return allowed_actions(self.status)

    def mark_paid(self, now: datetime) -> Order:
        return self._apply(OrderAction.PAY, now)

    def record_shipment(self, completes_order: bool, now: datetime) -> Order:
        return self._apply(OrderAction.SHIP if completes_order else OrderAction.SHIP_PARTIALLY, now)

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
