import sqlite3
from dataclasses import dataclass
from datetime import timedelta

from order_fulfillment.domain.common import FixedClock, Money, SequentialIdGenerator
from order_fulfillment.domain.payments import ChargeResult, PaymentGateway, SimulatedPaymentGateway
from order_fulfillment.services.inventory import InventoryService
from order_fulfillment.services.orders import OrderService
from order_fulfillment.services.payments import PaymentService
from tests.conftest import START
from tests.services.orders_support import order_shop

LATER = START + timedelta(minutes=6)
ORDER_GROSS_CENTS = 20575
LINE_GROSS_CENTS = (17814, 2761)


@dataclass(frozen=True)
class PaymentShop:
    inventory: InventoryService
    orders: OrderService
    payments: PaymentService
    gateway: SimulatedPaymentGateway


def payment_shop(
    connection: sqlite3.Connection, clock: FixedClock, gateway: PaymentGateway | None = None
) -> PaymentShop:
    """The stocked shop of ``order_shop`` with one placed order ``ord-000001``, then the clock moved to ``LATER``.

    The order holds 3 CHAIR-OAK-L (gross 178.14 EUR) and 2 LAMP-BRASS (gross 27.61 EUR), 205.75 EUR in total, and its
    stock is reserved in Berlin as ``res-000001``. ``PaymentShop.gateway`` is only in use if no gateway is given.
    """
    shop = order_shop(connection, clock)
    shop.orders.place_order([("CHAIR-OAK-L", 3), ("LAMP-BRASS", 2)], "EUR", "DE-EAST")
    clock.set(LATER)
    simulated = SimulatedPaymentGateway(SequentialIdGenerator("ch"))
    payments = PaymentService(
        connection,
        clock,
        SequentialIdGenerator("pay"),
        SequentialIdGenerator("rfd"),
        simulated if gateway is None else gateway,
        shop.orders,
    )
    return PaymentShop(shop.inventory, shop.orders, payments, simulated)


def eur(cents: int) -> Money:
    return Money(cents, "EUR")


class FailingGateway:
    """Takes money like the simulated gateway, then fails the call, as when the provider's answer gets lost."""

    def __init__(self, fail_charge: bool = False, fail_refund: bool = False) -> None:
        self.inner = SimulatedPaymentGateway(SequentialIdGenerator("ch"))
        self.fail_charge = fail_charge
        self.fail_refund = fail_refund

    def charge(self, idempotency_key: str, amount: Money, payment_token: str) -> ChargeResult:
        result = self.inner.charge(idempotency_key, amount, payment_token)
        if self.fail_charge:
            raise ConnectionError("payment provider did not answer")
        return result

    def refund(self, idempotency_key: str, charge_reference: str, amount: Money) -> None:
        self.inner.refund(idempotency_key, charge_reference, amount)
        if self.fail_refund:
            raise ConnectionError("payment provider did not answer")
