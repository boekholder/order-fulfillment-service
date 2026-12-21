from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime

from order_fulfillment.domain.catalog.model import Bundle, BundleComponent, CatalogItem, Variant
from order_fulfillment.domain.common.events import DomainEvent, JsonValue

VARIANT_ADDED = "catalog.variant_added"
BUNDLE_DEFINED = "catalog.bundle_defined"
BUNDLE_CHANGED = "catalog.bundle_changed"
ITEM_DISCONTINUED = "catalog.item_discontinued"


def variant_added(variant: Variant, category_code: str, occurred_at: datetime) -> DomainEvent:
    attributes: dict[str, JsonValue] = {name: value for name, value in variant.attributes}
    return DomainEvent(
        event_type=VARIANT_ADDED,
        aggregate_id=variant.sku,
        occurred_at=occurred_at,
        payload={
            "sku": variant.sku,
            "product_code": variant.product_code,
            "category_code": category_code,
            "attributes": attributes,
            "weight_grams": variant.weight_grams,
        },
    )


def bundle_defined(bundle: Bundle, occurred_at: datetime) -> DomainEvent:
    payload = _bundle_payload(bundle)
    payload["category_code"] = bundle.category_code
    return DomainEvent(BUNDLE_DEFINED, bundle.sku, occurred_at, payload)


def bundle_changed(bundle: Bundle, previous: Sequence[BundleComponent], occurred_at: datetime) -> DomainEvent:
    payload = _bundle_payload(bundle)
    payload["previous_components"] = _components(previous)
    return DomainEvent(BUNDLE_CHANGED, bundle.sku, occurred_at, payload)


def item_discontinued(item: CatalogItem, affected_bundles: Sequence[str], occurred_at: datetime) -> DomainEvent:
    affected: list[JsonValue] = list(affected_bundles)
    return DomainEvent(
        event_type=ITEM_DISCONTINUED,
        aggregate_id=item.sku,
        occurred_at=occurred_at,
        payload={"sku": item.sku, "kind": item.kind.value, "affected_bundles": affected},
    )


def _bundle_payload(bundle: Bundle) -> dict[str, JsonValue]:
    return {"sku": bundle.sku, "components": _components(bundle.components)}


def _components(components: Sequence[BundleComponent]) -> list[JsonValue]:
    return [{"sku": component.sku, "quantity": component.quantity} for component in components]
