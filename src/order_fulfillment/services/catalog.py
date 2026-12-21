from __future__ import annotations

import sqlite3
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from order_fulfillment.domain.catalog import (
    Bundle,
    BundleComponent,
    CatalogItem,
    Category,
    ComponentGraph,
    Dimensions,
    DuplicateCategoryError,
    DuplicateProductError,
    DuplicateSkuError,
    DuplicateVariantError,
    InvalidItemRequestError,
    ItemNotSellableError,
    Product,
    UnknownCategoryError,
    UnknownItemError,
    UnknownProductError,
    Variant,
    check_composition,
    expand,
    explode,
    inactive_parts,
    reachable,
)
from order_fulfillment.domain.catalog import events as catalog_events
from order_fulfillment.domain.common import Clock, is_valid_sku
from order_fulfillment.persistence.catalog import (
    BundleRepository,
    CatalogItemRepository,
    CategoryRepository,
    ProductRepository,
    VariantRepository,
)
from order_fulfillment.persistence.database import transaction
from order_fulfillment.persistence.outbox import OutboxRepository


@dataclass(frozen=True, slots=True)
class Discontinuation:
    """A discontinued item and the bundles that could be sold until now but no longer can, because they contain it."""

    item: CatalogItem
    affected_bundles: tuple[str, ...]


class CatalogService:
    """Use cases around categories, products, variants and bundles. Every writing method is one transaction."""

    def __init__(self, connection: sqlite3.Connection, clock: Clock) -> None:
        self._connection = connection
        self._clock = clock
        self._categories = CategoryRepository(connection)
        self._products = ProductRepository(connection)
        self._variants = VariantRepository(connection)
        self._bundles = BundleRepository(connection)
        self._items = CatalogItemRepository(connection)
        self._outbox = OutboxRepository(connection)

    def add_category(self, code: str, name: str, parent_code: str | None = None) -> Category:
        category = Category(code, name, parent_code)
        with transaction(self._connection):
            if self._categories.get(code) is not None:
                raise DuplicateCategoryError(code)
            if parent_code is not None and self._categories.get(parent_code) is None:
                raise UnknownCategoryError(parent_code)
            self._categories.add(category)
        return category

    def list_categories(self) -> list[Category]:
        return self._categories.list_all()

    def category_path(self, code: str) -> list[Category]:
        """The category and its ancestors, starting at the root."""
        path = self._categories.lineage(code)
        if not path:
            raise UnknownCategoryError(code)
        return path

    def add_product(self, code: str, name: str, category_code: str, attribute_names: Sequence[str] = ()) -> Product:
        product = Product(code, name, category_code, tuple(attribute_names))
        with transaction(self._connection):
            if self._products.get(code) is not None:
                raise DuplicateProductError(code)
            if self._categories.get(category_code) is None:
                raise UnknownCategoryError(category_code)
            self._products.add(product)
        return product

    def get_product(self, code: str) -> Product:
        product = self._products.get(code)
        if product is None:
            raise UnknownProductError(code)
        return product

    def variants_of(self, product_code: str) -> list[Variant]:
        self.get_product(product_code)
        return self._variants.for_product(product_code)

    def add_variant(
        self,
        product_code: str,
        sku: str,
        attributes: Mapping[str, str],
        weight_grams: int,
        dimensions: Dimensions,
    ) -> Variant:
        with transaction(self._connection):
            product = self.get_product(product_code)
            key = product.attribute_key(attributes)
            variant = Variant(sku, product_code, key, weight_grams, dimensions)
            if self._items.exists(sku):
                raise DuplicateSkuError(sku)
            if any(existing.attributes == key for existing in self._variants.for_product(product_code)):
                raise DuplicateVariantError(product_code, key)
            self._variants.add(variant)
            self._outbox.append(catalog_events.variant_added(variant, product.category_code, self._clock.now()))
        return variant

    def define_bundle(self, sku: str, name: str, category_code: str, components: Sequence[BundleComponent]) -> Bundle:
        bundle = Bundle(sku, name, category_code, tuple(components))
        with transaction(self._connection):
            if self._items.exists(sku):
                raise DuplicateSkuError(sku)
            if self._categories.get(category_code) is None:
                raise UnknownCategoryError(category_code)
            self._check_components(bundle)
            self._bundles.add(bundle)
            self._outbox.append(catalog_events.bundle_defined(bundle, self._clock.now()))
        return bundle

    def change_bundle_components(self, sku: str, components: Sequence[BundleComponent]) -> Bundle:
        with transaction(self._connection):
            bundle = self.get_bundle(sku)
            changed = bundle.with_components(components)
            self._check_components(changed)
            self._bundles.replace_components(changed)
            self._outbox.append(catalog_events.bundle_changed(changed, bundle.components, self._clock.now()))
        return changed

    def get_item(self, sku: str) -> CatalogItem:
        item: CatalogItem | None = self._variants.get(sku) or self._bundles.get(sku)
        if item is None:
            raise UnknownItemError(sku)
        return item

    def get_variant(self, sku: str) -> Variant:
        variant = self._variants.get(sku)
        if variant is None:
            raise UnknownItemError(sku)
        return variant

    def get_bundle(self, sku: str) -> Bundle:
        bundle = self._bundles.get(sku)
        if bundle is None:
            raise UnknownItemError(sku)
        return bundle

    def category_of(self, sku: str) -> str:
        """The category of a variant's product, or the category of a bundle."""
        category = self._variants.category_of(sku)
        if category is not None:
            return category
        return self.get_bundle(sku).category_code

    def contents(self, sku: str) -> dict[str, int]:
        """The variants contained in one unit of the item; for a variant that is the variant itself."""
        self.get_item(sku)
        return expand(sku, 1, self._bundles.component_graph_from([sku]))

    def is_sellable(self, sku: str) -> bool:
        """An item can be sold if neither it nor anything it contains is discontinued."""
        self.get_item(sku)
        graph = self._bundles.component_graph_from([sku])
        flags = self._items.active_flags(reachable(sku, graph))
        return not inactive_parts(sku, graph, flags)

    def discontinue(self, sku: str) -> Discontinuation:
        now = self._clock.now()
        with transaction(self._connection):
            ended = self.get_item(sku).discontinue()
            affected = self._sellable_bundles_containing(sku)
            if isinstance(ended, Variant):
                self._variants.update_active(ended)
            else:
                self._bundles.update_active(ended)
            self._outbox.append(catalog_events.item_discontinued(ended, affected, now))
        return Discontinuation(ended, affected)

    def explode(self, items: Sequence[tuple[str, int]]) -> dict[str, int]:
        """Resolves ordered items into the variants that have to be picked, summed per variant.

        Every SKU may be given only once. Every item must exist and be sellable; unknown or unsellable items are
        reported in SKU order.
        """
        if not items:
            raise InvalidItemRequestError("at least one item is required")
        quantities: dict[str, int] = {}
        for sku, quantity in items:
            if not is_valid_sku(sku):
                raise InvalidItemRequestError(f"invalid sku: {sku!r}")
            if type(quantity) is not int or quantity <= 0:
                raise InvalidItemRequestError(f"quantity must be a positive integer, got {quantity!r}")
            if sku in quantities:
                raise InvalidItemRequestError(f"sku {sku!r} appears more than once")
            quantities[sku] = quantity
        graph = self._bundles.component_graph_from(quantities.keys())
        flags = self._require_known(sorted(quantities), graph)
        for sku in sorted(quantities):
            inactive = inactive_parts(sku, graph, flags)
            if inactive:
                raise ItemNotSellableError(sku, inactive)
        return explode(quantities, graph)

    def _sellable_bundles_containing(self, sku: str) -> tuple[str, ...]:
        """Bundles that contain the item and are sellable in the current state, sorted by SKU."""
        containing = self._bundles.containing(sku)
        graph = self._bundles.component_graph_from(containing)
        flags = self._items.active_flags({part for bundle_sku in containing for part in reachable(bundle_sku, graph)})
        return tuple(bundle_sku for bundle_sku in containing if not inactive_parts(bundle_sku, graph, flags))

    def _check_components(self, bundle: Bundle) -> None:
        """Components must exist, keep the structure valid and be sellable; checked in that order."""
        graph = self._bundles.component_graph()
        flags = self._require_known([component.sku for component in bundle.components], graph)
        check_composition(bundle.sku, bundle.components, graph)
        for component in bundle.components:
            inactive = inactive_parts(component.sku, graph, flags)
            if inactive:
                raise ItemNotSellableError(component.sku, inactive)

    def _require_known(self, skus: Sequence[str], graph: ComponentGraph) -> dict[str, bool]:
        """Active flags of the items and everything they contain; raises for the first unknown item."""
        for sku in skus:
            if not self._items.exists(sku):
                raise UnknownItemError(sku)
        parts = {part for sku in skus for part in reachable(sku, graph)}
        return self._items.active_flags(parts)
