import contextlib
import sqlite3
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal

from order_fulfillment.domain.catalog import Dimensions
from order_fulfillment.domain.common import FixedClock, Money, SequentialIdGenerator
from order_fulfillment.domain.payments import PaymentDeclinedError, RefundReason, SimulatedPaymentGateway
from order_fulfillment.domain.pricing import DiscountScope
from order_fulfillment.services.orders import OrderService
from order_fulfillment.services.payments import PaymentService
from order_fulfillment.services.reporting import ReportingService
from order_fulfillment.services.shipments import ShipmentService
from order_fulfillment.services.shipping import ShippingService
from tests.services.orders_support import order_shop
from tests.services.pricing_support import discount

BERLIN = "Europe/Berlin"
FIRST_DAY = date(2026, 3, 2)
LAST_DAY = date(2026, 3, 4)


def utc(day: int, hour: int, minute: int = 0) -> datetime:
    return datetime(2026, 3, day, hour, minute, tzinfo=UTC)


@dataclass(frozen=True)
class ReportingShop:
    orders: OrderService
    payments: PaymentService
    shipments: ShipmentService
    shipping: ShippingService
    reporting: ReportingService


def reporting_shop(connection: sqlite3.Connection, clock: FixedClock) -> ReportingShop:
    """The stocked shop of ``order_shop`` after a few days of business, all times UTC (Berlin is one hour ahead).

    - ``ord-000001`` placed 03-01 23:30, paid 23:35 (Berlin: 03-02): 3 CHAIR-OAK-L, 2 LAMP-BRASS, gross 205.75.
      Shipped from BER 03-02 10:00, promised for 03-03, delivered 03-03 23:30, 00:30 on 03-04 in Berlin.
      Goodwill refund of 15.00 on 03-04 12:00, split 12.99 on the chairs and 2.01 on the lamps.
    - ``ord-000002`` placed 03-02 23:10, paid 23:20 (Berlin: 03-03): 1 CHAIR-ASH-M with coupon SPRING, gross 39.89.
      Shipped from HAM 03-04 11:00 and still in transit.
    - ``ord-000003`` placed 03-03 14:00, paid 14:05: 1 SET-PAIR, 1 CHAIR-ASH-M with coupon SPRING, gross 160.59
      (120.70 and 39.89). Shipped from HAM 03-03 14:30, promised for 03-06, delivered 03-04 10:00.
    - ``ord-000004`` placed 03-03 15:00 and cancelled unpaid at 15:10: 1 LAMP-BRASS.
    - ``ord-000005`` placed 03-04 08:00, paid 08:05, cancelled 09:00 and fully refunded: 2 CHAIR-OAK-L, gross 118.76.
    - ``ord-000006`` placed 03-04 13:00, payment declined 13:05, which cancels it: 1 LAMP-BRASS.
    - ``ord-000007`` placed 03-04 14:00 in USD, paid 14:05: 1 LAMP-BRASS, gross 15.18 USD. Shipped 03-04 14:30.
    - ``ord-000008`` placed 03-04 23:20, paid 23:30 (Berlin: 03-05): 1 CHAIR-ASH-M, gross 44.33.
    - ``ord-000009`` placed 03-04 23:40, paid 23:45 (Berlin: 03-05): 2 LAMP-BRASS, gross 27.61.

    SPRING takes 10 % off the order. The clock ends at 03-06 08:00.
    """
    shop = order_shop(connection, clock)
    shop.pricing.define_discount(discount("SPRING", DiscountScope.ORDER, percent_bp=1000, coupon_code="SPRING"))
    shop.pricing.set_exchange_rate("EUR", "USD", Decimal("1.1"))
    shop.catalog.add_product("TABLE", "Table", "FURNITURE")
    shop.catalog.add_variant("TABLE", "TABLE-PINE", {}, 15000, Dimensions(1200, 800, 90))
    shop.pricing.set_price("BASE", "TABLE-PINE", Money(15900, "EUR"))
    shop.inventory.receive_stock("HAM", "TABLE-PINE", 3)
    payments = PaymentService(
        connection,
        clock,
        SequentialIdGenerator("pay"),
        SequentialIdGenerator("rfd"),
        SimulatedPaymentGateway(SequentialIdGenerator("ch")),
        shop.orders,
    )
    shipments = ShipmentService(
        connection, clock, SequentialIdGenerator("shp"), shop.shipping, shop.inventory, shop.orders
    )
    orders = shop.orders

    def place(at: datetime, items: list[tuple[str, int]], currency: str = "EUR", coupon: str | None = None) -> str:
        clock.set(at)
        return orders.place_order(items, currency, "DE-EAST", coupon).id

    def pay(at: datetime, order_id: str, token: str = "tok_visa") -> None:
        clock.set(at)
        payments.capture(order_id, token, f"pay-{order_id}")

    first = place(utc(1, 23, 30), [("CHAIR-OAK-L", 3), ("LAMP-BRASS", 2)])
    pay(utc(1, 23, 35), first)
    clock.set(utc(2, 10))
    shipments.ship(first, "BER")

    second = place(utc(2, 23, 10), [("CHAIR-ASH-M", 1)], coupon="SPRING")
    pay(utc(2, 23, 20), second)

    third = place(utc(3, 14), [("SET-PAIR", 1), ("CHAIR-ASH-M", 1), ("TABLE-PINE", 1)], coupon="SPRING")
    pay(utc(3, 14, 5), third)
    clock.set(utc(3, 14, 30))
    parcels = [shipments.ship(third, plan.warehouse_code) for plan in shipments.plan_order(third)]

    fourth = place(utc(3, 15), [("LAMP-BRASS", 1)])
    clock.set(utc(3, 15, 10))
    orders.cancel_order(fourth)

    clock.set(utc(3, 23, 30))
    shipments.deliver("shp-000001")

    fifth = place(utc(4, 8), [("CHAIR-OAK-L", 2)])
    pay(utc(4, 8, 5), fifth)
    clock.set(utc(4, 9))
    orders.cancel_order(fifth)
    payments.refund_cancelled_order(fifth)

    clock.set(utc(4, 10))
    for parcel in parcels:
        shipments.deliver(parcel.id)

    clock.set(utc(4, 11))
    shipments.ship(second, "HAM")

    clock.set(utc(4, 12))
    payments.refund("pay-000001", Money(1500, "EUR"), RefundReason.GOODWILL, "goodwill-1")

    sixth = place(utc(4, 13), [("LAMP-BRASS", 1)])
    with contextlib.suppress(PaymentDeclinedError):
        pay(utc(4, 13, 5), sixth, "tok_card_declined")

    seventh = place(utc(4, 14), [("LAMP-BRASS", 1)], currency="USD")
    pay(utc(4, 14, 5), seventh)
    clock.set(utc(4, 14, 30))
    for plan in shipments.plan_order(seventh):
        shipments.ship(seventh, plan.warehouse_code)

    eighth = place(utc(4, 23, 20), [("CHAIR-ASH-M", 1)])
    pay(utc(4, 23, 30), eighth)

    ninth = place(utc(4, 23, 40), [("LAMP-BRASS", 2)])
    pay(utc(4, 23, 45), ninth)

    clock.set(utc(6, 8))
    reporting = ReportingService(connection, shop.catalog)
    return ReportingShop(orders, payments, shipments, shop.shipping, reporting)
