from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from itertools import pairwise

from order_fulfillment.domain.common.money import Money
from order_fulfillment.domain.shipping.errors import InvalidShippingSetupError, ParcelTooHeavyError

VOLUMETRIC_DIVISOR_MM3_PER_GRAM = 5000
"""Carriers charge bulky parcels by volume: 5000 cm³ count as one kilogram, i.e. 5000 mm³ as one gram."""


@dataclass(frozen=True, slots=True)
class PackedUnit:
    """Weight and outer volume of one packed unit of a variant."""

    weight_grams: int
    volume_mm3: int


@dataclass(frozen=True, slots=True)
class ParcelWeight:
    """The actual and the volumetric weight of a parcel; the carrier charges whichever is higher."""

    actual_grams: int
    volumetric_grams: int

    @property
    def chargeable_grams(self) -> int:
        return max(self.actual_grams, self.volumetric_grams)


def weigh(items: Mapping[str, int], units: Mapping[str, PackedUnit]) -> ParcelWeight:
    """Weighs a parcel with the given quantities per SKU.

    The units are packed together, so the volumetric weight is taken from the total volume and rounded up to the next
    whole gram once for the parcel, not per unit.
    """
    actual = sum(units[sku].weight_grams * quantity for sku, quantity in items.items())
    volume = sum(units[sku].volume_mm3 * quantity for sku, quantity in items.items())
    return ParcelWeight(actual, -(-volume // VOLUMETRIC_DIVISOR_MM3_PER_GRAM))


@dataclass(frozen=True, slots=True)
class WeightBracket:
    """Parcels up to and including ``max_grams`` chargeable weight cost ``price``."""

    max_grams: int
    price: Money


@dataclass(frozen=True, slots=True)
class Tariff:
    """The carrier's price list per parcel, as brackets ordered by weight."""

    brackets: tuple[WeightBracket, ...]

    @property
    def currency(self) -> str:
        return self.brackets[0].price.currency

    @property
    def max_grams(self) -> int:
        return self.brackets[-1].max_grams

    def price_for(self, chargeable_grams: int) -> Money:
        """The price of the lightest bracket the weight fits into; the bracket limit itself still fits."""
        for bracket in self.brackets:
            if chargeable_grams <= bracket.max_grams:
                return bracket.price
        raise ParcelTooHeavyError(chargeable_grams, self.max_grams)


def parse_tariff(brackets: Sequence[WeightBracket], currency: str) -> Tariff:
    """Checks a new price list and orders its brackets by weight.

    There must be at least one bracket, weight limits must be positive and distinct, prices must be in ``currency``
    and not negative, and a heavier bracket must not be cheaper than a lighter one.
    """
    if not brackets:
        raise InvalidShippingSetupError("a tariff needs at least one weight bracket")
    ordered = sorted(brackets, key=lambda bracket: bracket.max_grams)
    for bracket in ordered:
        if type(bracket.max_grams) is not int or bracket.max_grams <= 0:
            raise InvalidShippingSetupError(f"weight limits must be positive integers, got {bracket.max_grams!r}")
        if bracket.price.currency != currency:
            raise InvalidShippingSetupError(f"tariff prices must be in {currency}, got {bracket.price.currency}")
        if bracket.price.is_negative():
            raise InvalidShippingSetupError(f"tariff prices must not be negative, got {bracket.price.cents} cents")
    for lighter, heavier in pairwise(ordered):
        if lighter.max_grams == heavier.max_grams:
            raise InvalidShippingSetupError(f"weight limit {lighter.max_grams} g appears more than once")
        if heavier.price < lighter.price:
            raise InvalidShippingSetupError(f"the bracket up to {heavier.max_grams} g is cheaper than a lighter one")
    return Tariff(tuple(ordered))
