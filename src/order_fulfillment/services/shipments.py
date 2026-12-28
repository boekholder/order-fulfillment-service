from __future__ import annotations

import sqlite3
from collections.abc import Sequence

from order_fulfillment.domain.common import Clock, IdGenerator
from order_fulfillment.domain.inventory import ReservationLine
from order_fulfillment.domain.orders import OrderStatus
from order_fulfillment.domain.shipping import (
    NothingToShipError,
    ParcelPlan,
    Shipment,
    ShipmentNotFoundError,
    ShipmentStatus,
)
from order_fulfillment.domain.shipping import events as shipping_events
from order_fulfillment.persistence.database import transaction
from order_fulfillment.persistence.outbox import OutboxRepository
from order_fulfillment.persistence.shipments import ShipmentRepository
from order_fulfillment.services.inventory import InventoryService
from order_fulfillment.services.orders import OrderService
from order_fulfillment.services.shipping import ShippingService


class ShipmentService:
    """Use cases around parcels of orders. Each writing method is one transaction, including stock and order."""

    def __init__(
        self,
        connection: sqlite3.Connection,
        clock: Clock,
        ids: IdGenerator,
        shipping: ShippingService,
        inventory: InventoryService,
        orders: OrderService,
    ) -> None:
        self._connection = connection
        self._clock = clock
        self._ids = ids
        self._shipping = shipping
        self._inventory = inventory
        self._orders = orders
        self._shipments = ShipmentRepository(connection)
        self._outbox = OutboxRepository(connection)

    def plan_order(self, order_id: str) -> list[ParcelPlan]:
        """The parcels the order still needs, one per warehouse with reserved units, as if they left now.

        Orders whose stock is no longer held, because they were cancelled or their reservation ran out, need none.
        """
        order = self._orders.get_order(order_id)
        reservation = self._inventory.get_reservation(order.reservation_id)
        return [
            self._shipping.plan_parcel(warehouse, _quantities(reservation.open_lines_in(warehouse)), order.destination)
            for warehouse in reservation.open_warehouses
        ]

    def ship(self, order_id: str, warehouse_code: str) -> Shipment:
        """Sends everything reserved for the order in one warehouse as one parcel.

        The units leave the warehouse's stock, the order records them as shipped, and the parcel is priced and
        scheduled at the moment it is handed over.
        """
        with transaction(self._connection):
            order = self._orders.get_order(order_id)
            reservation = self._inventory.get_reservation(order.reservation_id)
            items = _quantities(reservation.open_lines_in(warehouse_code))
            if not items:
                raise NothingToShipError(order_id, warehouse_code)
            plan = self._shipping.plan_parcel(warehouse_code, items, order.destination)
            self._orders.record_shipment_within_transaction(order_id, items)
            self._inventory.fulfill_warehouse_within_transaction(reservation.id, warehouse_code)
            shipment = Shipment.dispatch(self._ids.new_id(), order_id, plan, self._clock.now())
            self._shipments.add(shipment)
            self._outbox.append(shipping_events.shipment_dispatched(shipment))
        return shipment

    def deliver(self, shipment_id: str) -> Shipment:
        """Records that a parcel has arrived; the order is delivered once it is fully shipped and every parcel is in.

        A cancelled order stays cancelled, even when the parcels that left before the cancellation arrive.
        """
        with transaction(self._connection):
            delivered = self.get_shipment(shipment_id).deliver(self._clock.now())
            self._shipments.update(delivered)
            self._outbox.append(shipping_events.shipment_delivered(delivered))
            order = self._orders.get_order(delivered.order_id)
            parcels = self._shipments.for_order(order.id)
            if order.status is OrderStatus.SHIPPED and all(p.status is ShipmentStatus.DELIVERED for p in parcels):
                self._orders.mark_delivered_within_transaction(order.id)
        return delivered

    def get_shipment(self, shipment_id: str) -> Shipment:
        shipment = self._shipments.get(shipment_id)
        if shipment is None:
            raise ShipmentNotFoundError(shipment_id)
        return shipment

    def shipments_for_order(self, order_id: str) -> list[Shipment]:
        """The order's parcels in the order they left; unknown orders raise ``OrderNotFoundError``."""
        self._orders.get_order(order_id)
        return self._shipments.for_order(order_id)


def _quantities(lines: Sequence[ReservationLine]) -> dict[str, int]:
    return {line.sku: line.quantity for line in lines}
