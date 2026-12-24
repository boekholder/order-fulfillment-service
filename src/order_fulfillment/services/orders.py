from __future__ import annotations

import sqlite3
from collections.abc import Sequence

from order_fulfillment.domain.common import Clock, IdGenerator
from order_fulfillment.domain.inventory import RequestedItem, ReservationStatus
from order_fulfillment.domain.orders import (
    CancellationReason,
    InvalidOrderRequestError,
    Order,
    OrderAction,
    OrderNotFoundError,
    OrderStatus,
)
from order_fulfillment.domain.orders import events as order_events
from order_fulfillment.persistence.database import transaction
from order_fulfillment.persistence.orders import OrderRepository
from order_fulfillment.persistence.outbox import OutboxRepository
from order_fulfillment.services.catalog import CatalogService
from order_fulfillment.services.inventory import InventoryService
from order_fulfillment.services.pricing import PricingService


class OrderService:
    """Use cases around orders. Every writing method is one transaction, including the stock it reserves or frees."""

    def __init__(
        self,
        connection: sqlite3.Connection,
        clock: Clock,
        ids: IdGenerator,
        catalog: CatalogService,
        pricing: PricingService,
        inventory: InventoryService,
    ) -> None:
        self._connection = connection
        self._clock = clock
        self._ids = ids
        self._catalog = catalog
        self._pricing = pricing
        self._inventory = inventory
        self._orders = OrderRepository(connection)
        self._outbox = OutboxRepository(connection)

    def place_order(self, items: Sequence[tuple[str, int]], currency: str, coupon_code: str | None = None) -> Order:
        """Prices the items, reserves the variants they consist of and records the order, all or nothing.

        Items are given as SKU and quantity; bundles are reserved as their contained variants. The order keeps the
        prices of the quote, so later price changes do not affect it.
        """
        if not items:
            raise InvalidOrderRequestError("an order needs at least one item")
        with transaction(self._connection):
            order_id = self._ids.new_id()
            quote = self._pricing.quote(items, currency, coupon_code)
            picks = self._catalog.explode(items)
            reservation = self._inventory.reserve_within_transaction(
                order_id, [RequestedItem(sku, quantity) for sku, quantity in sorted(picks.items())]
            )
            order = Order.place(order_id, quote, reservation.id, self._clock.now())
            self._orders.add(order)
            self._outbox.append(order_events.order_placed(order))
        return order

    def get_order(self, order_id: str) -> Order:
        order = self._orders.get(order_id)
        if order is None:
            raise OrderNotFoundError(order_id)
        return order

    def list_orders(self, status: OrderStatus | None = None) -> list[Order]:
        return self._orders.list(status)

    def mark_paid(self, order_id: str) -> Order:
        """Records that the order's gross total has been paid."""
        with transaction(self._connection):
            current = self.get_order(order_id)
            paid = current.mark_paid(self._clock.now())
            self._store(current, paid, OrderAction.PAY)
        return paid

    def cancel_order(self, order_id: str, reason: CancellationReason = CancellationReason.CUSTOMER_REQUEST) -> Order:
        """Cancels the order and gives its reserved stock back.

        Stock is only released while the reservation is still active; an expired reservation has already freed it.
        Refunding a paid order is up to the payments module, which reacts to the cancellation event.
        """
        with transaction(self._connection):
            current = self.get_order(order_id)
            cancelled = current.cancel(reason, self._clock.now())
            reservation = self._inventory.get_reservation(current.reservation_id)
            if reservation.status is ReservationStatus.ACTIVE:
                self._inventory.release_within_transaction(reservation.id)
            self._store(current, cancelled, OrderAction.CANCEL)
        return cancelled

    def _store(self, current: Order, changed: Order, action: OrderAction) -> None:
        self._orders.update(changed, expected_version=current.version)
        self._outbox.append(order_events.order_transitioned(current, changed, action))
