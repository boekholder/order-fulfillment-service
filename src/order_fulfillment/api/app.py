from __future__ import annotations

import sqlite3
from dataclasses import dataclass

from fastapi import FastAPI

from order_fulfillment.api import catalog, inventory, orders, pricing
from order_fulfillment.api.errors import register_error_handlers
from order_fulfillment.domain.common import Clock, IdGenerator, SequentialIdGenerator
from order_fulfillment.services.catalog import CatalogService
from order_fulfillment.services.inventory import InventoryService
from order_fulfillment.services.orders import OrderService
from order_fulfillment.services.pricing import PricingService


@dataclass(frozen=True, slots=True)
class Services:
    catalog: CatalogService
    inventory: InventoryService
    pricing: PricingService
    orders: OrderService


def build_services(
    connection: sqlite3.Connection,
    clock: Clock,
    reservation_ids: IdGenerator,
    base_currency: str = "EUR",
    order_ids: IdGenerator | None = None,
) -> Services:
    catalog_service = CatalogService(connection, clock)
    inventory_service = InventoryService(connection, clock, reservation_ids)
    pricing_service = PricingService(connection, clock, catalog_service, base_currency)
    order_service = OrderService(
        connection,
        clock,
        SequentialIdGenerator("ord") if order_ids is None else order_ids,
        catalog_service,
        pricing_service,
        inventory_service,
    )
    return Services(
        catalog=catalog_service,
        inventory=inventory_service,
        pricing=pricing_service,
        orders=order_service,
    )


def create_app(services: Services) -> FastAPI:
    app = FastAPI(title="Order Fulfillment Service")
    app.state.services = services
    register_error_handlers(app)
    app.include_router(catalog.router)
    app.include_router(inventory.router)
    app.include_router(orders.router)
    app.include_router(pricing.router)
    return app
