from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from enum import StrEnum

from order_fulfillment.domain.common.sku import is_valid_sku
from order_fulfillment.domain.inventory.errors import (
    InvalidQuantityError,
    InvalidReservationRequestError,
    InvalidReservationStateError,
    InvalidSkuError,
    InvalidWarehouseError,
    ReservationExpiredError,
)

_WAREHOUSE_CODE = re.compile(r"[A-Z0-9][A-Z0-9-]*")


def require_sku(sku: str) -> str:
    if not is_valid_sku(sku):
        raise InvalidSkuError(f"invalid sku: {sku!r}")
    return sku


def require_positive_quantity(quantity: int) -> int:
    if type(quantity) is not int or quantity <= 0:
        raise InvalidQuantityError(f"quantity must be a positive integer, got {quantity!r}")
    return quantity


@dataclass(frozen=True, slots=True)
class Warehouse:
    """A stock location. A lower priority value means the warehouse is preferred."""

    code: str
    name: str
    priority: int

    def __post_init__(self) -> None:
        if not _WAREHOUSE_CODE.fullmatch(self.code):
            raise InvalidWarehouseError(f"invalid warehouse code: {self.code!r}")
        if not self.name.strip():
            raise InvalidWarehouseError("warehouse name must not be empty")
        if type(self.priority) is not int or self.priority < 0:
            raise InvalidWarehouseError(f"priority must be a non-negative integer, got {self.priority!r}")


@dataclass(frozen=True, slots=True)
class StockLevel:
    """Physical stock of one SKU in one warehouse; ``reserved`` units are promised but not yet shipped."""

    warehouse_code: str
    sku: str
    on_hand: int
    reserved: int

    @property
    def available(self) -> int:
        return self.on_hand - self.reserved


@dataclass(frozen=True, slots=True)
class RequestedItem:
    sku: str
    quantity: int

    def __post_init__(self) -> None:
        require_sku(self.sku)
        require_positive_quantity(self.quantity)


def requested_quantities(items: Sequence[RequestedItem]) -> dict[str, int]:
    """Turns a list of requested items into quantities per SKU; every SKU may appear only once."""
    if not items:
        raise InvalidReservationRequestError("a reservation needs at least one item")
    quantities: dict[str, int] = {}
    for item in items:
        if item.sku in quantities:
            raise InvalidReservationRequestError(f"sku {item.sku!r} appears more than once")
        quantities[item.sku] = item.quantity
    return quantities


class ReservationStatus(StrEnum):
    ACTIVE = "ACTIVE"
    CONFIRMED = "CONFIRMED"
    RELEASED = "RELEASED"
    EXPIRED = "EXPIRED"
    FULFILLED = "FULFILLED"


@dataclass(frozen=True, slots=True)
class ReservationLine:
    sku: str
    warehouse_code: str
    quantity: int


@dataclass(frozen=True, slots=True)
class Reservation:
    """Stock held for one order until it is fulfilled, released or expires.

    An active reservation is valid up to, but not including, ``expires_at``. Confirming it, once the order is paid,
    holds the stock without a time limit; a confirmed reservation never expires.
    """

    id: str
    order_ref: str
    status: ReservationStatus
    lines: tuple[ReservationLine, ...]
    created_at: datetime
    expires_at: datetime

    @classmethod
    def create(
        cls,
        reservation_id: str,
        order_ref: str,
        lines: Sequence[ReservationLine],
        now: datetime,
        ttl: timedelta,
    ) -> Reservation:
        if not order_ref.strip():
            raise InvalidReservationRequestError("order_ref must not be empty")
        if not lines:
            raise InvalidReservationRequestError("a reservation needs at least one line")
        return cls(reservation_id, order_ref, ReservationStatus.ACTIVE, tuple(lines), now, now + ttl)

    @property
    def holds_stock(self) -> bool:
        """Whether the reserved units are still set aside, i.e. not yet given back or taken out of stock."""
        return self.status in (ReservationStatus.ACTIVE, ReservationStatus.CONFIRMED)

    def total_quantity(self, sku: str) -> int:
        return sum(line.quantity for line in self.lines if line.sku == sku)

    def is_due_for_expiry(self, now: datetime) -> bool:
        return self.status is ReservationStatus.ACTIVE and now >= self.expires_at

    def confirm(self, now: datetime) -> Reservation:
        self._require_status("confirm", ReservationStatus.ACTIVE)
        if now >= self.expires_at:
            raise ReservationExpiredError(self.id)
        return replace(self, status=ReservationStatus.CONFIRMED)

    def release(self) -> Reservation:
        self._require_status("release", ReservationStatus.ACTIVE, ReservationStatus.CONFIRMED)
        return replace(self, status=ReservationStatus.RELEASED)

    def expire(self, now: datetime) -> Reservation:
        self._require_status("expire", ReservationStatus.ACTIVE)
        if now < self.expires_at:
            raise InvalidReservationStateError(self.id, "ACTIVE (not yet due)", "expire")
        return replace(self, status=ReservationStatus.EXPIRED)

    def fulfill(self, now: datetime) -> Reservation:
        self._require_status("fulfill", ReservationStatus.ACTIVE, ReservationStatus.CONFIRMED)
        if self.status is ReservationStatus.ACTIVE and now >= self.expires_at:
            raise ReservationExpiredError(self.id)
        return replace(self, status=ReservationStatus.FULFILLED)

    def _require_status(self, action: str, *allowed: ReservationStatus) -> None:
        if self.status not in allowed:
            raise InvalidReservationStateError(self.id, self.status.value, action)
