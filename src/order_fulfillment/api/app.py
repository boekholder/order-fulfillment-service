from __future__ import annotations

from dataclasses import dataclass

from fastapi import FastAPI

from order_fulfillment.api import catalog, inventory, orders, outbox, payments, pricing, reporting, shipments, shipping
from order_fulfillment.api.errors import register_error_handlers
from order_fulfillment.domain.common import Clock, IdGenerator, SequentialIdGenerator
from order_fulfillment.domain.payments import PaymentGateway, SimulatedPaymentGateway
from order_fulfillment.events.dispatcher import OutboxDispatcher
from order_fulfillment.events.handlers import subscriptions
from order_fulfillment.persistence.database import Connection
from order_fulfillment.services.catalog import CatalogService
from order_fulfillment.services.inventory import InventoryService
from order_fulfillment.services.orders import OrderService
from order_fulfillment.services.payments import PaymentService
from order_fulfillment.services.pricing import PricingService
from order_fulfillment.services.reporting import ReportingService
from order_fulfillment.services.shipments import ShipmentService
from order_fulfillment.services.shipping import ShippingService


@dataclass(frozen=True, slots=True)
class Services:
    catalog: CatalogService
    inventory: InventoryService
    pricing: PricingService
    orders: OrderService
    payments: PaymentService
    shipping: ShippingService
    shipments: ShipmentService
    reporting: ReportingService
    dispatcher: OutboxDispatcher


def build_services(
    connection: Connection,
    clock: Clock,
    reservation_ids: IdGenerator,
    base_currency: str = "EUR",
    order_ids: IdGenerator | None = None,
    payment_gateway: PaymentGateway | None = None,
) -> Services:
    catalog_service = CatalogService(connection, clock)
    inventory_service = InventoryService(connection, clock, reservation_ids)
    pricing_service = PricingService(connection, clock, catalog_service, base_currency)
    shipping_service = ShippingService(connection, clock, catalog_service, inventory_service, base_currency)
    order_service = OrderService(
        connection,
        clock,
        SequentialIdGenerator("ord") if order_ids is None else order_ids,
        catalog_service,
        pricing_service,
        inventory_service,
        shipping_service,
    )
    payment_service = PaymentService(
        connection,
        clock,
        SequentialIdGenerator("pay"),
        SequentialIdGenerator("rfd"),
        SimulatedPaymentGateway(SequentialIdGenerator("ch")) if payment_gateway is None else payment_gateway,
        order_service,
    )
    return Services(
        catalog=catalog_service,
        inventory=inventory_service,
        pricing=pricing_service,
        orders=order_service,
        payments=payment_service,
        shipping=shipping_service,
        shipments=ShipmentService(
            connection, clock, SequentialIdGenerator("shp"), shipping_service, inventory_service, order_service
        ),
        reporting=ReportingService(connection, catalog_service, base_currency),
        dispatcher=OutboxDispatcher(connection, clock, subscriptions(pricing_service, order_service, payment_service)),
    )


def create_app(services: Services) -> FastAPI:
    app = FastAPI(title="Order Fulfillment Service")
    app.state.services = services
    register_error_handlers(app)
    app.include_router(catalog.router)
    app.include_router(inventory.router)
    app.include_router(orders.router)
    app.include_router(outbox.router)
    app.include_router(payments.router)
    app.include_router(pricing.router)
    app.include_router(reporting.router)
    app.include_router(shipping.router)
    app.include_router(shipments.router)
    return app
