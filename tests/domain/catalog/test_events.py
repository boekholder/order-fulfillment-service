from datetime import UTC, datetime

from order_fulfillment.domain.catalog import Bundle, BundleComponent, Dimensions, Variant
from order_fulfillment.domain.catalog import events as catalog_events

AT = datetime(2026, 3, 2, 11, 15, tzinfo=UTC)
CHAIR = Variant("CHAIR-OAK-L", "CHAIR", (("size", "L"), ("color", "oak")), 7400, Dimensions(600, 450, 320))
SET = Bundle("SET-OFFICE", "Office set", "OFFICE", (BundleComponent("DESK-ASH", 1), BundleComponent("CHAIR-OAK-L", 2)))


def test_variant_added_carries_sku_product_category_attributes_and_weight() -> None:
    event = catalog_events.variant_added(CHAIR, "CHAIRS", AT)

    assert (event.event_type, event.aggregate_id, event.occurred_at) == ("catalog.variant_added", "CHAIR-OAK-L", AT)
    assert event.payload == {
        "sku": "CHAIR-OAK-L",
        "product_code": "CHAIR",
        "category_code": "CHAIRS",
        "attributes": {"size": "L", "color": "oak"},
        "weight_grams": 7400,
    }


def test_bundle_defined_carries_components_in_order_and_category() -> None:
    event = catalog_events.bundle_defined(SET, AT)

    assert (event.event_type, event.aggregate_id) == ("catalog.bundle_defined", "SET-OFFICE")
    assert event.payload == {
        "sku": "SET-OFFICE",
        "category_code": "OFFICE",
        "components": [{"sku": "DESK-ASH", "quantity": 1}, {"sku": "CHAIR-OAK-L", "quantity": 2}],
    }


def test_bundle_changed_carries_new_and_previous_components() -> None:
    changed = SET.with_components([BundleComponent("LAMP-BRASS", 3)])

    event = catalog_events.bundle_changed(changed, SET.components, AT)

    assert (event.event_type, event.aggregate_id, event.occurred_at) == ("catalog.bundle_changed", "SET-OFFICE", AT)
    assert event.payload == {
        "sku": "SET-OFFICE",
        "components": [{"sku": "LAMP-BRASS", "quantity": 3}],
        "previous_components": [{"sku": "DESK-ASH", "quantity": 1}, {"sku": "CHAIR-OAK-L", "quantity": 2}],
    }


def test_item_discontinued_carries_kind_and_affected_bundles() -> None:
    event = catalog_events.item_discontinued(CHAIR.discontinue(), ["SET-HOME", "SET-OFFICE"], AT)

    assert (event.event_type, event.aggregate_id) == ("catalog.item_discontinued", "CHAIR-OAK-L")
    assert event.payload == {"sku": "CHAIR-OAK-L", "kind": "VARIANT", "affected_bundles": ["SET-HOME", "SET-OFFICE"]}


def test_item_discontinued_names_bundle_kind_for_bundles() -> None:
    event = catalog_events.item_discontinued(SET.discontinue(), [], AT)

    assert event.payload == {"sku": "SET-OFFICE", "kind": "BUNDLE", "affected_bundles": []}
