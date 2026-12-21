import sqlite3

from order_fulfillment.domain.catalog import BundleComponent, Dimensions
from order_fulfillment.domain.common import FixedClock
from order_fulfillment.services.catalog import CatalogService

BOX = Dimensions(600, 450, 320)


def make_service(connection: sqlite3.Connection, clock: FixedClock) -> CatalogService:
    return CatalogService(connection, clock)


def parts(**quantities: int) -> list[BundleComponent]:
    return [BundleComponent(sku.replace("_", "-"), quantity) for sku, quantity in quantities.items()]


def catalog_service(connection: sqlite3.Connection, clock: FixedClock) -> CatalogService:
    """HOME > FURNITURE > CHAIRS, HOME > LIGHT.

    SET-PAIR = 2 CHAIR-OAK-L + 1 LAMP-BRASS; SET-ROOM = 3 SET-PAIR + 4 CHAIR-ASH-M.
    """
    service = make_service(connection, clock)
    service.add_category("HOME", "Home")
    service.add_category("FURNITURE", "Furniture", "HOME")
    service.add_category("CHAIRS", "Chairs", "FURNITURE")
    service.add_category("LIGHT", "Lighting", "HOME")
    service.add_product("CHAIR", "Chair", "CHAIRS", ["size", "color"])
    service.add_product("LAMP", "Lamp", "LIGHT")
    service.add_variant("CHAIR", "CHAIR-OAK-L", {"color": "oak", "size": "L"}, 7400, BOX)
    service.add_variant("CHAIR", "CHAIR-ASH-M", {"color": "ash", "size": "M"}, 6900, Dimensions(550, 430, 300))
    service.add_variant("LAMP", "LAMP-BRASS", {}, 900, Dimensions(200, 200, 410))
    service.define_bundle("SET-PAIR", "Pair", "CHAIRS", parts(CHAIR_OAK_L=2, LAMP_BRASS=1))
    service.define_bundle("SET-ROOM", "Room", "HOME", parts(SET_PAIR=3, CHAIR_ASH_M=4))
    return service
