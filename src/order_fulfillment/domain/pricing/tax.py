from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from fractions import Fraction

from order_fulfillment.domain.common.money import Money, Rounding
from order_fulfillment.domain.pricing.errors import InvalidTaxRateError, MissingTaxRateError

BASIS_POINTS = 10_000
"""Basis points in 100 %; rates and percentages are whole basis points, 1900 is 19 %."""

_CATEGORY_CODE = re.compile(r"[A-Z0-9][A-Z0-9-]*")


@dataclass(frozen=True, slots=True)
class TaxRate:
    """The tax rate of a category; it also applies to all subcategories that have no rate of their own."""

    category_code: str
    rate_bp: int

    def __post_init__(self) -> None:
        if not _CATEGORY_CODE.fullmatch(self.category_code):
            raise InvalidTaxRateError(f"invalid category code: {self.category_code!r}")
        if type(self.rate_bp) is not int or not 0 <= self.rate_bp <= BASIS_POINTS:
            raise InvalidTaxRateError(f"rate must be between 0 and {BASIS_POINTS} basis points, got {self.rate_bp!r}")


def tax_rate_for(category_path: Sequence[str], rates: Mapping[str, int]) -> int:
    """The rate of the nearest category with a rate, starting at the item's own category and going up.

    ``category_path`` runs from the root down to the item's own category.
    """
    if not category_path:
        raise ValueError("category_path must not be empty")
    for code in reversed(category_path):
        if code in rates:
            return rates[code]
    raise MissingTaxRateError(category_path[-1])


def tax_on(net: Money, rate_bp: int) -> Money:
    """Tax on a net amount; fractional cents are rounded half up."""
    return net.multiply(Fraction(rate_bp, BASIS_POINTS), Rounding.HALF_UP)
