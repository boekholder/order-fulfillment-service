import sqlite3
from datetime import timedelta

import pytest

from order_fulfillment.domain.catalog import (
    Category,
    Dimensions,
    DuplicateCategoryError,
    DuplicateProductError,
    DuplicateSkuError,
    DuplicateVariantError,
    InvalidCategoryError,
    InvalidProductError,
    InvalidVariantError,
    Product,
    UnknownCategoryError,
    UnknownItemError,
    UnknownProductError,
    Variant,
)
from order_fulfillment.domain.common import FixedClock
from tests.conftest import START
from tests.services.catalog_support import BOX, catalog_service, make_service
from tests.services.inventory_support import outbox_events, outbox_types


class TestCategories:
    def test_add_category_persists_categories_and_lists_them_by_code(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        service = make_service(connection, clock)

        created = service.add_category("HOME", "Home")
        service.add_category("CHAIRS", "Chairs", "HOME")

        assert created == Category("HOME", "Home")
        assert service.list_categories() == [Category("CHAIRS", "Chairs", "HOME"), Category("HOME", "Home")]

    def test_add_category_raises_duplicate_and_keeps_original_when_code_exists(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        service = make_service(connection, clock)
        service.add_category("HOME", "Home")

        with pytest.raises(DuplicateCategoryError):
            service.add_category("HOME", "Haus")

        assert service.list_categories() == [Category("HOME", "Home")]

    def test_add_category_raises_unknown_category_and_persists_nothing_when_parent_is_missing(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        service = make_service(connection, clock)

        with pytest.raises(UnknownCategoryError) as error:
            service.add_category("CHAIRS", "Chairs", "FURNITURE")

        assert error.value.category_code == "FURNITURE"
        assert service.list_categories() == []

    def test_add_category_raises_invalid_category_when_code_is_lowercase(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        with pytest.raises(InvalidCategoryError):
            make_service(connection, clock).add_category("home", "Home")

    def test_category_path_lists_codes_from_root_to_category(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        service = catalog_service(connection, clock)

        assert [c.code for c in service.category_path("CHAIRS")] == ["HOME", "FURNITURE", "CHAIRS"]
        assert [c.code for c in service.category_path("HOME")] == ["HOME"]

    def test_category_path_raises_unknown_category_when_code_is_missing(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        with pytest.raises(UnknownCategoryError):
            catalog_service(connection, clock).category_path("TOYS")


class TestProducts:
    def test_add_product_persists_product_with_attribute_names(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        service = make_service(connection, clock)
        service.add_category("CHAIRS", "Chairs")

        created = service.add_product("CHAIR", "Chair", "CHAIRS", ["size", "color"])

        assert created == Product("CHAIR", "Chair", "CHAIRS", ("size", "color"))
        assert service.get_product("CHAIR") == created
        assert service.variants_of("CHAIR") == []

    def test_add_product_raises_unknown_category_and_persists_nothing_when_category_is_missing(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        service = make_service(connection, clock)

        with pytest.raises(UnknownCategoryError):
            service.add_product("CHAIR", "Chair", "CHAIRS")

        with pytest.raises(UnknownProductError):
            service.get_product("CHAIR")

    def test_add_product_raises_duplicate_and_keeps_original_when_code_exists(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        service = catalog_service(connection, clock)

        with pytest.raises(DuplicateProductError):
            service.add_product("CHAIR", "Stool", "HOME")

        assert service.get_product("CHAIR") == Product("CHAIR", "Chair", "CHAIRS", ("size", "color"))

    def test_add_product_raises_invalid_product_when_attribute_names_repeat(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        service = catalog_service(connection, clock)

        with pytest.raises(InvalidProductError):
            service.add_product("SOFA", "Sofa", "HOME", ["color", "color"])

    def test_get_product_and_variants_of_raise_unknown_product_when_code_is_missing(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        service = catalog_service(connection, clock)

        with pytest.raises(UnknownProductError):
            service.get_product("SOFA")
        with pytest.raises(UnknownProductError):
            service.variants_of("SOFA")


class TestVariants:
    def test_add_variant_persists_variant_with_attributes_in_product_order_and_writes_event(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        service = catalog_service(connection, clock)
        clock.advance(timedelta(minutes=4))

        created = service.add_variant("CHAIR", "CHAIR-OAK-M", {"color": "oak", "size": "M"}, 7100, BOX)

        expected = Variant("CHAIR-OAK-M", "CHAIR", (("size", "M"), ("color", "oak")), 7100, BOX)
        assert created == expected
        assert service.get_variant("CHAIR-OAK-M") == expected
        assert [v.sku for v in service.variants_of("CHAIR")] == ["CHAIR-ASH-M", "CHAIR-OAK-L", "CHAIR-OAK-M"]
        last = outbox_events(connection)[-1]
        assert last.event_type == "catalog.variant_added"
        assert last.occurred_at == START + timedelta(minutes=4)
        assert last.payload == {
            "sku": "CHAIR-OAK-M",
            "product_code": "CHAIR",
            "category_code": "CHAIRS",
            "attributes": {"size": "M", "color": "oak"},
            "weight_grams": 7100,
        }

    def test_add_variant_raises_duplicate_variant_when_attribute_combination_exists(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        service = catalog_service(connection, clock)
        before = outbox_types(connection)

        with pytest.raises(DuplicateVariantError) as error:
            service.add_variant("CHAIR", "CHAIR-OAK-L2", {"size": "L", "color": "oak"}, 7400, BOX)

        assert error.value.attributes == (("size", "L"), ("color", "oak"))
        assert [v.sku for v in service.variants_of("CHAIR")] == ["CHAIR-ASH-M", "CHAIR-OAK-L"]
        assert outbox_types(connection) == before

    def test_add_variant_accepts_same_value_in_one_attribute_when_other_differs(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        service = catalog_service(connection, clock)

        service.add_variant("CHAIR", "CHAIR-ASH-L", {"size": "L", "color": "ash"}, 7000, BOX)

        assert len(service.variants_of("CHAIR")) == 3

    def test_add_variant_allows_only_one_variant_when_product_has_no_attributes(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        service = catalog_service(connection, clock)

        with pytest.raises(DuplicateVariantError):
            service.add_variant("LAMP", "LAMP-BRASS-2", {}, 900, BOX)

    @pytest.mark.parametrize("sku", ["CHAIR-OAK-L", "SET-PAIR"])
    def test_add_variant_raises_duplicate_sku_when_sku_is_used_by_variant_or_bundle(
        self, connection: sqlite3.Connection, clock: FixedClock, sku: str
    ) -> None:
        service = catalog_service(connection, clock)

        with pytest.raises(DuplicateSkuError):
            service.add_variant("CHAIR", sku, {"size": "S", "color": "teak"}, 6000, BOX)

        assert len(service.variants_of("CHAIR")) == 2

    def test_add_variant_raises_unknown_product_when_product_is_missing(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        with pytest.raises(UnknownProductError):
            catalog_service(connection, clock).add_variant("SOFA", "SOFA-1", {}, 30000, BOX)

    @pytest.mark.parametrize(
        ("attributes", "weight", "dimensions"),
        [
            ({"size": "S"}, 6000, BOX),
            ({"size": "S", "color": "teak"}, 0, BOX),
        ],
    )
    def test_add_variant_raises_invalid_variant_and_writes_nothing_when_input_is_invalid(
        self,
        connection: sqlite3.Connection,
        clock: FixedClock,
        attributes: dict[str, str],
        weight: int,
        dimensions: Dimensions,
    ) -> None:
        service = catalog_service(connection, clock)
        before = outbox_types(connection)

        with pytest.raises(InvalidVariantError):
            service.add_variant("CHAIR", "CHAIR-TEAK-S", attributes, weight, dimensions)

        assert len(service.variants_of("CHAIR")) == 2
        assert outbox_types(connection) == before


class TestLookups:
    def test_get_item_returns_variant_or_bundle_by_sku(self, connection: sqlite3.Connection, clock: FixedClock) -> None:
        service = catalog_service(connection, clock)

        assert service.get_item("LAMP-BRASS") == service.get_variant("LAMP-BRASS")
        assert service.get_item("SET-ROOM") == service.get_bundle("SET-ROOM")

    def test_lookups_raise_unknown_item_when_sku_is_missing_or_of_other_kind(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        service = catalog_service(connection, clock)

        with pytest.raises(UnknownItemError):
            service.get_item("SOFA-1")
        with pytest.raises(UnknownItemError):
            service.get_variant("SET-PAIR")
        with pytest.raises(UnknownItemError):
            service.get_bundle("CHAIR-OAK-L")

    def test_category_of_uses_product_category_for_variants_and_own_category_for_bundles(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        service = catalog_service(connection, clock)

        assert service.category_of("CHAIR-ASH-M") == "CHAIRS"
        assert service.category_of("LAMP-BRASS") == "LIGHT"
        assert service.category_of("SET-PAIR") == "CHAIRS"
        assert service.category_of("SET-ROOM") == "HOME"
        with pytest.raises(UnknownItemError):
            service.category_of("SOFA-1")
