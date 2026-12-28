from datetime import date, time

from order_fulfillment.domain.common import Money
from order_fulfillment.domain.shipping import WeightBracket
from order_fulfillment.services.shipping import ShippingService

GOOD_FRIDAY = date(2026, 4, 3)
EASTER_MONDAY = date(2026, 4, 6)


def eur(cents: int) -> Money:
    return Money(cents, "EUR")


TARIFF = [
    WeightBracket(2000, eur(490)),
    WeightBracket(10000, eur(890)),
    WeightBracket(31500, eur(1590)),
    WeightBracket(100000, eur(3900)),
]


def build_network(shipping: ShippingService) -> None:
    """A carrier network for warehouses BER and HAM, which must exist already.

    Lanes (cost, days): H-BER→H-LEJ 2.50/1, H-LEJ→H-MUC 3.00/1, H-BER→H-MUC 6.90/1, H-BER→H-HAM 4.00/1,
    H-HAM→H-BER 4.00/1, H-HAM→H-FRA 3.50/1, H-FRA→H-MUC 2.80/1.
    The cheapest way from H-BER to H-MUC is via H-LEJ (5.50, 2 days), from H-HAM to H-MUC via H-FRA (6.30, 2 days).

    Zones: DE-EAST at H-BER (1 delivery day), DE-NORTH at H-HAM (1), DE-SOUTH at H-MUC (2).
    BER hands over to H-BER until 15:00, HAM to H-HAM until 14:00, both Berlin time.
    Tariff: up to 2 kg 4.90, 10 kg 8.90, 31.5 kg 15.90, 100 kg 39.00. Good Friday and Easter Monday 2026 are holidays.
    """
    for code, name in (("H-BER", "Berlin"), ("H-FRA", "Frankfurt"), ("H-HAM", "Hamburg"), ("H-LEJ", "Leipzig")):
        shipping.add_hub(code, name)
    shipping.add_hub("H-MUC", "München")
    for origin, destination, cents, days in (
        ("H-BER", "H-LEJ", 250, 1),
        ("H-LEJ", "H-MUC", 300, 1),
        ("H-BER", "H-MUC", 690, 1),
        ("H-BER", "H-HAM", 400, 1),
        ("H-HAM", "H-BER", 400, 1),
        ("H-HAM", "H-FRA", 350, 1),
        ("H-FRA", "H-MUC", 280, 1),
    ):
        shipping.set_lane(origin, destination, eur(cents), days)
    shipping.add_zone("DE-EAST", "East", "H-BER", 1)
    shipping.add_zone("DE-NORTH", "North", "H-HAM", 1)
    shipping.add_zone("DE-SOUTH", "South", "H-MUC", 2)
    shipping.connect_warehouse("BER", "H-BER", "Europe/Berlin", time(15, 0))
    shipping.connect_warehouse("HAM", "H-HAM", "Europe/Berlin", time(14, 0))
    shipping.set_tariff(TARIFF)
    shipping.add_holiday(GOOD_FRIDAY, "Good Friday")
    shipping.add_holiday(EASTER_MONDAY, "Easter Monday")
