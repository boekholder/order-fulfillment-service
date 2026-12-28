import sqlite3
from dataclasses import dataclass

from order_fulfillment.domain.common import FixedClock, IdGenerator, SequentialIdGenerator
from order_fulfillment.services.catalog import CatalogService
from order_fulfillment.services.inventory import InventoryService
from order_fulfillment.services.orders import OrderService
from order_fulfillment.services.pricing import PricingService
from order_fulfillment.services.shipping import ShippingService
from tests.services.inventory_support import TTL
from tests.services.pricing_support import priced_shop
from tests.services.shipping_support import build_network


@dataclass(frozen=True)
class OrderShop:
    catalog: CatalogService
    pricing: PricingService
    inventory: InventoryService
    shipping: ShippingService
    orders: OrderService


def order_shop(connection: sqlite3.Connection, clock: FixedClock, order_ids: IdGenerator | None = None) -> OrderShop:
    """The priced catalog of ``priced_shop`` with stock in two warehouses; Berlin is preferred.

    BER: 5 CHAIR-OAK-L, 4 LAMP-BRASS. HAM: 8 CHAIR-OAK-L, 6 CHAIR-ASH-M, 9 LAMP-BRASS.
    The carrier network is the one of ``build_network``; orders in tests mostly go to DE-EAST, next to Berlin.
    """
    shop = priced_shop(connection, clock)
    inventory = InventoryService(connection, clock, SequentialIdGenerator("res"), reservation_ttl=TTL)
    inventory.add_warehouse("BER", "Berlin", 1)
    inventory.add_warehouse("HAM", "Hamburg", 2)
    for warehouse, sku, quantity in (
        ("BER", "CHAIR-OAK-L", 5),
        ("BER", "LAMP-BRASS", 4),
        ("HAM", "CHAIR-OAK-L", 8),
        ("HAM", "CHAIR-ASH-M", 6),
        ("HAM", "LAMP-BRASS", 9),
    ):
        inventory.receive_stock(warehouse, sku, quantity)
    shipping = ShippingService(connection, clock, shop.catalog, inventory)
    build_network(shipping)
    ids = SequentialIdGenerator("ord") if order_ids is None else order_ids
    orders = OrderService(connection, clock, ids, shop.catalog, shop.pricing, inventory, shipping)
    return OrderShop(shop.catalog, shop.pricing, inventory, shipping, orders)


class RepeatingIdGenerator:
    """Hands out the same id every time."""

    def __init__(self, value: str) -> None:
        self._value = value

    def new_id(self) -> str:
        return self._value


def count_rows(connection: sqlite3.Connection, table: str) -> int:
    count: int = connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
    return count
