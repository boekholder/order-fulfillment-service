import sqlite3
from dataclasses import dataclass
from datetime import date, timedelta

from order_fulfillment.domain.common import FixedClock, SequentialIdGenerator
from order_fulfillment.domain.shipping import ParcelPlan, ParcelWeight, Route
from order_fulfillment.services.inventory import InventoryService
from order_fulfillment.services.orders import OrderService
from order_fulfillment.services.shipments import ShipmentService
from order_fulfillment.services.shipping import ShippingService
from tests.conftest import START
from tests.services.orders_support import order_shop
from tests.services.shipping_support import eur

PAID_AT = START + timedelta(minutes=6)
SHIP_AT = START + timedelta(hours=1)
ORDER_ITEMS = [("SET-PAIR", 1), ("LAMP-BRASS", 9)]
LINE_GROSS_CENTS = (13411, 12423)

HAM_PLAN = ParcelPlan(
    warehouse_code="HAM",
    zone_code="DE-SOUTH",
    items=(("CHAIR-OAK-L", 2), ("LAMP-BRASS", 9)),
    weight=ParcelWeight(actual_grams=22900, volumetric_grams=64080),
    route=Route(("H-HAM", "H-FRA", "H-MUC"), eur(630), 2),
    cost=eur(4530),
    dispatch_date=date(2026, 3, 2),
    delivery_date=date(2026, 3, 6),
)
BER_PLAN = ParcelPlan(
    warehouse_code="BER",
    zone_code="DE-SOUTH",
    items=(("LAMP-BRASS", 1),),
    weight=ParcelWeight(actual_grams=900, volumetric_grams=3280),
    route=Route(("H-BER", "H-LEJ", "H-MUC"), eur(550), 2),
    cost=eur(1440),
    dispatch_date=date(2026, 3, 2),
    delivery_date=date(2026, 3, 6),
)


@dataclass(frozen=True)
class ShipmentShop:
    inventory: InventoryService
    shipping: ShippingService
    orders: OrderService
    shipments: ShipmentService


def shipment_shop(connection: sqlite3.Connection, clock: FixedClock, paid: bool = True) -> ShipmentShop:
    """The shop of ``order_shop`` with order ``ord-000001`` to DE-SOUTH, paid at ``PAID_AT``; the clock at ``SHIP_AT``.

    The order has 1 SET-PAIR (gross 134.11) and 9 LAMP-BRASS (gross 124.23). Its variants are reserved in two
    warehouses: HAM holds 2 CHAIR-OAK-L and 9 LAMP-BRASS (``HAM_PLAN``), BER the 10th LAMP-BRASS (``BER_PLAN``).
    """
    shop = order_shop(connection, clock)
    shop.orders.place_order(ORDER_ITEMS, "EUR", "DE-SOUTH")
    clock.set(PAID_AT)
    if paid:
        shop.orders.mark_paid("ord-000001")
    clock.set(SHIP_AT)
    shipments = ShipmentService(
        connection, clock, SequentialIdGenerator("shp"), shop.shipping, shop.inventory, shop.orders
    )
    return ShipmentShop(shop.inventory, shop.shipping, shop.orders, shipments)
