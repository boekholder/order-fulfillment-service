from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from enum import StrEnum

from order_fulfillment.domain.catalog.errors import (
    BundleCycleError,
    InvalidBundleError,
    InvalidCategoryError,
    InvalidProductError,
    InvalidVariantError,
    ItemDiscontinuedError,
)
from order_fulfillment.domain.common.sku import is_valid_sku

_CODE = re.compile(r"[A-Z0-9][A-Z0-9-]*")
_ATTRIBUTE_NAME = re.compile(r"[a-z][a-z0-9_]*")


class ItemKind(StrEnum):
    VARIANT = "VARIANT"
    BUNDLE = "BUNDLE"


@dataclass(frozen=True, slots=True)
class Category:
    """A node in the category tree; root categories have no parent."""

    code: str
    name: str
    parent_code: str | None = None

    def __post_init__(self) -> None:
        if not _CODE.fullmatch(self.code):
            raise InvalidCategoryError(f"invalid category code: {self.code!r}")
        if not self.name.strip():
            raise InvalidCategoryError("category name must not be empty")
        if self.parent_code == self.code:
            raise InvalidCategoryError("a category cannot be its own parent")


@dataclass(frozen=True, slots=True)
class Product:
    """An article in the catalog. Its variants differ in the values of ``attribute_names``, e.g. colour and size."""

    code: str
    name: str
    category_code: str
    attribute_names: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not _CODE.fullmatch(self.code):
            raise InvalidProductError(f"invalid product code: {self.code!r}")
        if not self.name.strip():
            raise InvalidProductError("product name must not be empty")
        for name in self.attribute_names:
            if not _ATTRIBUTE_NAME.fullmatch(name):
                raise InvalidProductError(f"invalid attribute name: {name!r}")
        if len(set(self.attribute_names)) != len(self.attribute_names):
            raise InvalidProductError("attribute names must be unique")

    def attribute_key(self, attributes: Mapping[str, str]) -> tuple[tuple[str, str], ...]:
        """Checks a variant's attributes against the product's attribute names and orders them like those."""
        if set(attributes) != set(self.attribute_names):
            expected = ", ".join(self.attribute_names) or "none"
            given = ", ".join(sorted(attributes)) or "none"
            raise InvalidVariantError(f"product {self.code!r} expects attributes {expected}, got {given}")
        for name in self.attribute_names:
            if not attributes[name].strip():
                raise InvalidVariantError(f"attribute {name!r} must not be empty")
        return tuple((name, attributes[name]) for name in self.attribute_names)


@dataclass(frozen=True, slots=True)
class Dimensions:
    """Outer dimensions of a packed unit in millimetres."""

    length_mm: int
    width_mm: int
    height_mm: int

    def __post_init__(self) -> None:
        for value in (self.length_mm, self.width_mm, self.height_mm):
            if type(value) is not int or value <= 0:
                raise InvalidVariantError(f"dimensions must be positive integers, got {value!r}")

    @property
    def volume_mm3(self) -> int:
        return self.length_mm * self.width_mm * self.height_mm


@dataclass(frozen=True, slots=True)
class Variant:
    """A physical, stockable version of a product, identified by its SKU."""

    sku: str
    product_code: str
    attributes: tuple[tuple[str, str], ...]
    weight_grams: int
    dimensions: Dimensions
    active: bool = True

    def __post_init__(self) -> None:
        if not is_valid_sku(self.sku):
            raise InvalidVariantError(f"invalid sku: {self.sku!r}")
        if type(self.weight_grams) is not int or self.weight_grams <= 0:
            raise InvalidVariantError(f"weight must be a positive integer, got {self.weight_grams!r}")

    @property
    def kind(self) -> ItemKind:
        return ItemKind.VARIANT

    def attribute(self, name: str) -> str:
        for key, value in self.attributes:
            if key == name:
                return value
        raise KeyError(name)

    def discontinue(self) -> Variant:
        if not self.active:
            raise ItemDiscontinuedError(self.sku)
        return replace(self, active=False)


@dataclass(frozen=True, slots=True)
class BundleComponent:
    """``quantity`` units of a variant or of another bundle inside a bundle."""

    sku: str
    quantity: int

    def __post_init__(self) -> None:
        if not is_valid_sku(self.sku):
            raise InvalidBundleError(f"invalid component sku: {self.sku!r}")
        if type(self.quantity) is not int or self.quantity <= 0:
            raise InvalidBundleError(f"component quantity must be a positive integer, got {self.quantity!r}")


@dataclass(frozen=True, slots=True)
class Bundle:
    """Variants or other bundles sold together under one SKU. Bundles are not stocked; their variants are."""

    sku: str
    name: str
    category_code: str
    components: tuple[BundleComponent, ...]
    active: bool = True

    def __post_init__(self) -> None:
        if not is_valid_sku(self.sku):
            raise InvalidBundleError(f"invalid sku: {self.sku!r}")
        if not self.name.strip():
            raise InvalidBundleError("bundle name must not be empty")
        validate_components(self.sku, self.components)

    @property
    def kind(self) -> ItemKind:
        return ItemKind.BUNDLE

    def with_components(self, components: Sequence[BundleComponent]) -> Bundle:
        if not self.active:
            raise ItemDiscontinuedError(self.sku)
        return replace(self, components=tuple(components))

    def discontinue(self) -> Bundle:
        if not self.active:
            raise ItemDiscontinuedError(self.sku)
        return replace(self, active=False)


type CatalogItem = Variant | Bundle


def validate_components(bundle_sku: str, components: Sequence[BundleComponent]) -> None:
    if not components:
        raise InvalidBundleError("a bundle needs at least one component")
    seen: set[str] = set()
    for component in components:
        if component.sku == bundle_sku:
            raise BundleCycleError([bundle_sku, bundle_sku])
        if component.sku in seen:
            raise InvalidBundleError(f"component {component.sku!r} appears more than once")
        seen.add(component.sku)
