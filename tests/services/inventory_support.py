import sqlite3
from datetime import timedelta

from order_fulfillment.domain.common import DomainEvent, FixedClock, SequentialIdGenerator
from order_fulfillment.domain.inventory import RequestedItem, StockLevel
from order_fulfillment.persistence.outbox import OutboxRepository
from order_fulfillment.services.inventory import InventoryService

TTL = timedelta(minutes=20)


def make_service(connection: sqlite3.Connection, clock: FixedClock) -> InventoryService:
    return InventoryService(connection, clock, SequentialIdGenerator("res"), reservation_ttl=TTL)


def stocked_service(connection: sqlite3.Connection, clock: FixedClock) -> InventoryService:
    """Berlin is preferred over Hamburg, Hamburg over Munich."""
    service = make_service(connection, clock)
    service.add_warehouse("BER", "Berlin", 1)
    service.add_warehouse("HAM", "Hamburg", 2)
    service.add_warehouse("MUC", "München", 3)
    service.receive_stock("BER", "CHAIR", 6)
    service.receive_stock("HAM", "CHAIR", 9)
    service.receive_stock("HAM", "TABLE", 4)
    service.receive_stock("MUC", "LAMP", 11)
    return service


def items(**quantities: int) -> list[RequestedItem]:
    return [RequestedItem(sku, quantity) for sku, quantity in quantities.items()]


def level(service: InventoryService, warehouse_code: str, sku: str) -> StockLevel:
    return next(lv for lv in service.stock_levels(sku) if lv.warehouse_code == warehouse_code)


def outbox_events(connection: sqlite3.Connection) -> list[DomainEvent]:
    return [entry.event for entry in OutboxRepository(connection).pending(limit=1000)]


def outbox_types(connection: sqlite3.Connection) -> list[str]:
    return [event.event_type for event in outbox_events(connection)]
