from __future__ import annotations

import sqlite3
from dataclasses import dataclass

from fastapi import FastAPI

from order_fulfillment.api import catalog, inventory
from order_fulfillment.api.errors import register_error_handlers
from order_fulfillment.domain.common import Clock, IdGenerator
from order_fulfillment.services.catalog import CatalogService
from order_fulfillment.services.inventory import InventoryService


@dataclass(frozen=True, slots=True)
class Services:
    catalog: CatalogService
    inventory: InventoryService


def build_services(connection: sqlite3.Connection, clock: Clock, reservation_ids: IdGenerator) -> Services:
    return Services(
        catalog=CatalogService(connection, clock),
        inventory=InventoryService(connection, clock, reservation_ids),
    )


def create_app(services: Services) -> FastAPI:
    app = FastAPI(title="Order Fulfillment Service")
    app.state.services = services
    register_error_handlers(app)
    app.include_router(catalog.router)
    app.include_router(inventory.router)
    return app
