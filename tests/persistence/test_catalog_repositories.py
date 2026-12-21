import sqlite3

import pytest

from order_fulfillment.domain.catalog import Bundle, BundleComponent, Category, Dimensions, Product, Variant
from order_fulfillment.persistence.catalog import (
    BundleRepository,
    CatalogItemRepository,
    CategoryRepository,
    ProductRepository,
    VariantRepository,
)

BOX = Dimensions(600, 450, 320)


@pytest.fixture
def categories(connection: sqlite3.Connection) -> CategoryRepository:
    repository = CategoryRepository(connection)
    repository.add(Category("HOME", "Home"))
    repository.add(Category("FURNITURE", "Furniture", "HOME"))
    repository.add(Category("CHAIRS", "Chairs", "FURNITURE"))
    repository.add(Category("GARDEN", "Garden"))
    return repository


@pytest.fixture
def products(connection: sqlite3.Connection, categories: CategoryRepository) -> ProductRepository:
    repository = ProductRepository(connection)
    repository.add(Product("CHAIR", "Chair", "CHAIRS", ("size", "color")))
    repository.add(Product("LAMP", "Lamp", "HOME"))
    return repository


@pytest.fixture
def variants(connection: sqlite3.Connection, products: ProductRepository) -> VariantRepository:
    repository = VariantRepository(connection)
    repository.add(Variant("CHAIR-OAK-L", "CHAIR", (("size", "L"), ("color", "oak")), 7400, BOX))
    repository.add(Variant("CHAIR-ASH-M", "CHAIR", (("size", "M"), ("color", "ash")), 6900, Dimensions(550, 430, 300)))
    repository.add(Variant("LAMP-BRASS", "LAMP", (), 900, Dimensions(200, 200, 410)))
    return repository


@pytest.fixture
def bundles(connection: sqlite3.Connection, variants: VariantRepository) -> BundleRepository:
    repository = BundleRepository(connection)
    repository.add(
        Bundle("SET-PAIR", "Pair", "CHAIRS", (BundleComponent("CHAIR-OAK-L", 2), BundleComponent("LAMP-BRASS", 1)))
    )
    repository.add(
        Bundle("SET-ROOM", "Room", "HOME", (BundleComponent("SET-PAIR", 3), BundleComponent("CHAIR-ASH-M", 4)))
    )
    repository.add(Bundle("SET-HALL", "Hall", "HOME", (BundleComponent("LAMP-BRASS", 2),)))
    return repository


class TestCategoryRepository:
    def test_get_returns_stored_category_or_none_when_unknown(self, categories: CategoryRepository) -> None:
        assert categories.get("CHAIRS") == Category("CHAIRS", "Chairs", "FURNITURE")
        assert categories.get("TOYS") is None

    def test_list_all_orders_by_code(self, categories: CategoryRepository) -> None:
        assert [c.code for c in categories.list_all()] == ["CHAIRS", "FURNITURE", "GARDEN", "HOME"]

    def test_lineage_lists_ancestors_from_root_down_to_category(self, categories: CategoryRepository) -> None:
        assert [c.code for c in categories.lineage("CHAIRS")] == ["HOME", "FURNITURE", "CHAIRS"]

    def test_lineage_of_root_contains_only_the_root(self, categories: CategoryRepository) -> None:
        assert categories.lineage("GARDEN") == [Category("GARDEN", "Garden")]

    def test_lineage_is_empty_when_category_is_unknown(self, categories: CategoryRepository) -> None:
        assert categories.lineage("TOYS") == []

    def test_add_rejects_parent_that_does_not_exist(self, connection: sqlite3.Connection) -> None:
        with pytest.raises(sqlite3.IntegrityError):
            CategoryRepository(connection).add(Category("CHAIRS", "Chairs", "FURNITURE"))


class TestProductRepository:
    def test_get_returns_product_with_attribute_names_in_stored_order(self, products: ProductRepository) -> None:
        assert products.get("CHAIR") == Product("CHAIR", "Chair", "CHAIRS", ("size", "color"))
        assert products.get("LAMP") == Product("LAMP", "Lamp", "HOME", ())

    def test_get_returns_none_when_product_is_unknown(self, products: ProductRepository) -> None:
        assert products.get("SOFA") is None


class TestVariantRepository:
    def test_get_returns_variant_with_attributes_dimensions_and_active_flag(self, variants: VariantRepository) -> None:
        assert variants.get("CHAIR-ASH-M") == Variant(
            "CHAIR-ASH-M", "CHAIR", (("size", "M"), ("color", "ash")), 6900, Dimensions(550, 430, 300), True
        )
        assert variants.get("CHAIR-XL") is None

    def test_for_product_lists_variants_of_that_product_sorted_by_sku(self, variants: VariantRepository) -> None:
        assert [v.sku for v in variants.for_product("CHAIR")] == ["CHAIR-ASH-M", "CHAIR-OAK-L"]
        assert variants.for_product("SOFA") == []

    def test_category_of_returns_category_of_the_variants_product(self, variants: VariantRepository) -> None:
        assert variants.category_of("CHAIR-OAK-L") == "CHAIRS"
        assert variants.category_of("LAMP-BRASS") == "HOME"
        assert variants.category_of("SET-PAIR") is None

    def test_update_active_persists_discontinued_variant_only(self, variants: VariantRepository) -> None:
        stored = variants.get("CHAIR-OAK-L")
        assert stored is not None

        variants.update_active(stored.discontinue())

        reloaded = variants.get("CHAIR-OAK-L")
        assert reloaded is not None and reloaded.active is False
        other = variants.get("CHAIR-ASH-M")
        assert other is not None and other.active is True


class TestBundleRepository:
    def test_get_returns_bundle_with_components_in_stored_order(self, bundles: BundleRepository) -> None:
        assert bundles.get("SET-ROOM") == Bundle(
            "SET-ROOM", "Room", "HOME", (BundleComponent("SET-PAIR", 3), BundleComponent("CHAIR-ASH-M", 4))
        )
        assert bundles.get("CHAIR-OAK-L") is None

    def test_replace_components_swaps_all_components_of_that_bundle_only(self, bundles: BundleRepository) -> None:
        stored = bundles.get("SET-PAIR")
        assert stored is not None

        bundles.replace_components(stored.with_components([BundleComponent("CHAIR-ASH-M", 5)]))

        reloaded = bundles.get("SET-PAIR")
        assert reloaded is not None
        assert reloaded.components == (BundleComponent("CHAIR-ASH-M", 5),)
        hall = bundles.get("SET-HALL")
        assert hall is not None and hall.components == (BundleComponent("LAMP-BRASS", 2),)

    def test_update_active_persists_discontinued_bundle(self, bundles: BundleRepository) -> None:
        stored = bundles.get("SET-HALL")
        assert stored is not None

        bundles.update_active(stored.discontinue())

        reloaded = bundles.get("SET-HALL")
        assert reloaded is not None and reloaded.active is False

    def test_component_graph_contains_every_bundle_with_ordered_components(self, bundles: BundleRepository) -> None:
        assert bundles.component_graph() == {
            "SET-HALL": (BundleComponent("LAMP-BRASS", 2),),
            "SET-PAIR": (BundleComponent("CHAIR-OAK-L", 2), BundleComponent("LAMP-BRASS", 1)),
            "SET-ROOM": (BundleComponent("SET-PAIR", 3), BundleComponent("CHAIR-ASH-M", 4)),
        }

    def test_component_graph_from_follows_nested_bundles_and_skips_unrelated_ones(
        self, bundles: BundleRepository
    ) -> None:
        assert bundles.component_graph_from(["SET-ROOM"]) == {
            "SET-PAIR": (BundleComponent("CHAIR-OAK-L", 2), BundleComponent("LAMP-BRASS", 1)),
            "SET-ROOM": (BundleComponent("SET-PAIR", 3), BundleComponent("CHAIR-ASH-M", 4)),
        }

    def test_component_graph_from_combines_several_start_items(self, bundles: BundleRepository) -> None:
        graph = bundles.component_graph_from(["SET-HALL", "CHAIR-OAK-L", "SET-PAIR"])

        assert sorted(graph) == ["SET-HALL", "SET-PAIR"]

    def test_component_graph_from_is_empty_for_variants_or_no_items(self, bundles: BundleRepository) -> None:
        assert bundles.component_graph_from(["LAMP-BRASS"]) == {}
        assert bundles.component_graph_from([]) == {}

    def test_containing_lists_direct_and_indirect_bundles_sorted(self, bundles: BundleRepository) -> None:
        assert bundles.containing("LAMP-BRASS") == ["SET-HALL", "SET-PAIR", "SET-ROOM"]
        assert bundles.containing("CHAIR-OAK-L") == ["SET-PAIR", "SET-ROOM"]
        assert bundles.containing("SET-ROOM") == []


class TestCatalogItemRepository:
    def test_exists_finds_variants_and_bundles_but_not_unknown_skus(
        self, connection: sqlite3.Connection, bundles: BundleRepository
    ) -> None:
        items = CatalogItemRepository(connection)

        assert items.exists("CHAIR-OAK-L") is True
        assert items.exists("SET-ROOM") is True
        assert items.exists("SOFA-1") is False

    def test_active_flags_reports_variants_and_bundles_and_omits_unknown_skus(
        self, connection: sqlite3.Connection, variants: VariantRepository, bundles: BundleRepository
    ) -> None:
        lamp = variants.get("LAMP-BRASS")
        hall = bundles.get("SET-HALL")
        assert lamp is not None and hall is not None
        variants.update_active(lamp.discontinue())
        bundles.update_active(hall.discontinue())

        flags = CatalogItemRepository(connection).active_flags(
            ["SET-HALL", "LAMP-BRASS", "CHAIR-OAK-L", "SET-ROOM", "X"]
        )

        assert flags == {"CHAIR-OAK-L": True, "LAMP-BRASS": False, "SET-HALL": False, "SET-ROOM": True}

    def test_active_flags_is_empty_for_no_skus(self, connection: sqlite3.Connection) -> None:
        assert CatalogItemRepository(connection).active_flags([]) == {}
