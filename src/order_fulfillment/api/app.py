from __future__ import annotations

import sqlite3
from dataclasses import dataclass

from fastapi import FastAPI

from order_fulfillment.api import catalog, inventory, pricing
from order_fulfillment.api.errors import register_error_handlers
from order_fulfillment.domain.common import Clock, IdGenerator
from order_fulfillment.services.catalog import CatalogService
from order_fulfillment.services.inventory import InventoryService
from order_fulfillment.services.pricing import PricingService


@dataclass(frozen=True, slots=True)
class Services:
    catalog: CatalogService
    inventory: InventoryService
    pricing: PricingService


def build_services(
    connection: sqlite3.Connection, clock: Clock, reservation_ids: IdGenerator, base_currency: str = "EUR"
) -> Services:
    catalog_service = CatalogService(connection, clock)
    return Services(
        catalog=catalog_service,
        inventory=InventoryService(connection, clock, reservation_ids),
        pricing=PricingService(connection, clock, catalog_service, base_currency),
    )


def create_app(services: Services) -> FastAPI:
    app = FastAPI(title="Order Fulfillment Service")
    app.state.services = services
    register_error_handlers(app)
    app.include_router(catalog.router)
    app.include_router(inventory.router)
    app.include_router(pricing.router)
    return app
