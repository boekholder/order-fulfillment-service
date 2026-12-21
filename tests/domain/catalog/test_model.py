import pytest

from order_fulfillment.domain.catalog import (
    Bundle,
    BundleComponent,
    BundleCycleError,
    Category,
    Dimensions,
    InvalidBundleError,
    InvalidCategoryError,
    InvalidProductError,
    InvalidVariantError,
    ItemDiscontinuedError,
    ItemKind,
    Product,
    Variant,
)

BOX = Dimensions(600, 450, 320)


def chair(active: bool = True) -> Variant:
    return Variant("CHAIR-OAK-L", "CHAIR", (("color", "oak"), ("size", "L")), 7400, BOX, active)


def office_set(active: bool = True) -> Bundle:
    components = (BundleComponent("DESK-ASH", 1), BundleComponent("CHAIR-OAK-L", 2))
    return Bundle("SET-OFFICE", "Office set", "FURNITURE", components, active)


class TestCategory:
    def test_category_keeps_parent_code_when_valid(self) -> None:
        category = Category("CHAIRS", "Chairs", "FURNITURE")

        assert (category.code, category.name, category.parent_code) == ("CHAIRS", "Chairs", "FURNITURE")

    def test_category_is_a_root_when_no_parent_is_given(self) -> None:
        assert Category("FURNITURE", "Furniture").parent_code is None

    @pytest.mark.parametrize(("code", "name"), [("chairs", "Chairs"), ("-CH", "Chairs"), ("CHAIRS", "  ")])
    def test_category_raises_invalid_category_when_code_or_name_is_invalid(self, code: str, name: str) -> None:
        with pytest.raises(InvalidCategoryError):
            Category(code, name)

    def test_category_raises_invalid_category_when_it_is_its_own_parent(self) -> None:
        with pytest.raises(InvalidCategoryError, match="own parent"):
            Category("CHAIRS", "Chairs", "CHAIRS")


class TestProduct:
    @pytest.mark.parametrize(
        ("code", "name", "attribute_names"),
        [
            ("chair", "Chair", ()),
            ("CHAIR", " ", ()),
            ("CHAIR", "Chair", ("Color",)),
            ("CHAIR", "Chair", ("1size",)),
            ("CHAIR", "Chair", ("color", "size", "color")),
        ],
    )
    def test_product_raises_invalid_product_when_fields_are_invalid(
        self, code: str, name: str, attribute_names: tuple[str, ...]
    ) -> None:
        with pytest.raises(InvalidProductError):
            Product(code, name, "CHAIRS", attribute_names)

    def test_attribute_key_orders_attributes_like_the_product_attribute_names(self) -> None:
        product = Product("CHAIR", "Chair", "CHAIRS", ("size", "color"))

        key = product.attribute_key({"color": "oak", "size": "L"})

        assert key == (("size", "L"), ("color", "oak"))

    def test_attribute_key_is_empty_when_product_has_no_attribute_names(self) -> None:
        assert Product("LAMP", "Lamp", "LIGHT").attribute_key({}) == ()

    @pytest.mark.parametrize(
        "attributes",
        [{"color": "oak"}, {"color": "oak", "size": "L", "finish": "matt"}, {"colour": "oak", "size": "L"}],
    )
    def test_attribute_key_raises_invalid_variant_when_attribute_names_do_not_match(
        self, attributes: dict[str, str]
    ) -> None:
        product = Product("CHAIR", "Chair", "CHAIRS", ("color", "size"))

        with pytest.raises(InvalidVariantError, match="expects attributes color, size"):
            product.attribute_key(attributes)

    def test_attribute_key_raises_invalid_variant_when_a_value_is_blank(self) -> None:
        product = Product("CHAIR", "Chair", "CHAIRS", ("color", "size"))

        with pytest.raises(InvalidVariantError, match="'size'"):
            product.attribute_key({"color": "oak", "size": " "})


class TestDimensions:
    def test_volume_multiplies_all_three_sides(self) -> None:
        assert Dimensions(600, 450, 320).volume_mm3 == 86_400_000

    @pytest.mark.parametrize("sides", [(0, 450, 320), (600, -1, 320), (600, 450, 0)])
    def test_dimensions_raise_invalid_variant_when_a_side_is_not_positive(self, sides: tuple[int, int, int]) -> None:
        with pytest.raises(InvalidVariantError):
            Dimensions(*sides)

    def test_dimensions_accept_one_millimetre_as_smallest_side(self) -> None:
        assert Dimensions(1, 1, 1).volume_mm3 == 1


class TestVariant:
    def test_variant_is_active_and_of_kind_variant_by_default(self) -> None:
        variant = Variant("LAMP-BRASS", "LAMP", (), 900, BOX)

        assert variant.active is True
        assert variant.kind is ItemKind.VARIANT

    def test_attribute_returns_value_by_name_and_raises_key_error_when_missing(self) -> None:
        variant = chair()

        assert variant.attribute("size") == "L"
        assert variant.attribute("color") == "oak"
        with pytest.raises(KeyError):
            variant.attribute("finish")

    @pytest.mark.parametrize(("sku", "weight"), [("chair-oak", 7400), ("CHAIR-OAK", 0), ("CHAIR-OAK", -5)])
    def test_variant_raises_invalid_variant_when_sku_or_weight_is_invalid(self, sku: str, weight: int) -> None:
        with pytest.raises(InvalidVariantError):
            Variant(sku, "CHAIR", (), weight, BOX)

    def test_variant_accepts_one_gram_as_lightest_weight(self) -> None:
        assert Variant("PIN", "PIN", (), 1, BOX).weight_grams == 1

    def test_discontinue_returns_inactive_copy_and_leaves_original_unchanged(self) -> None:
        original = chair()

        ended = original.discontinue()

        assert ended == chair(active=False)
        assert original.active is True

    def test_discontinue_raises_item_discontinued_when_variant_is_already_inactive(self) -> None:
        with pytest.raises(ItemDiscontinuedError) as error:
            chair(active=False).discontinue()

        assert error.value.sku == "CHAIR-OAK-L"


class TestBundleComponent:
    @pytest.mark.parametrize(("sku", "quantity"), [("desk", 1), ("DESK", 0), ("DESK", -2)])
    def test_component_raises_invalid_bundle_when_sku_or_quantity_is_invalid(self, sku: str, quantity: int) -> None:
        with pytest.raises(InvalidBundleError):
            BundleComponent(sku, quantity)


class TestBundle:
    def test_bundle_keeps_components_in_given_order(self) -> None:
        bundle = office_set()

        assert [c.sku for c in bundle.components] == ["DESK-ASH", "CHAIR-OAK-L"]
        assert bundle.kind is ItemKind.BUNDLE
        assert bundle.active is True

    def test_bundle_raises_invalid_bundle_when_it_has_no_components(self) -> None:
        with pytest.raises(InvalidBundleError, match="at least one component"):
            Bundle("SET-EMPTY", "Empty", "FURNITURE", ())

    def test_bundle_raises_invalid_bundle_when_a_component_appears_twice(self) -> None:
        components = (BundleComponent("DESK-ASH", 1), BundleComponent("DESK-ASH", 2))

        with pytest.raises(InvalidBundleError, match="more than once"):
            Bundle("SET-DESKS", "Desks", "FURNITURE", components)

    def test_bundle_raises_bundle_cycle_when_it_contains_itself(self) -> None:
        with pytest.raises(BundleCycleError) as error:
            Bundle("SET-SELF", "Self", "FURNITURE", (BundleComponent("DESK-ASH", 1), BundleComponent("SET-SELF", 1)))

        assert error.value.path == ["SET-SELF", "SET-SELF"]

    @pytest.mark.parametrize(("sku", "name"), [("set-office", "Office"), ("SET-OFFICE", "")])
    def test_bundle_raises_invalid_bundle_when_sku_or_name_is_invalid(self, sku: str, name: str) -> None:
        with pytest.raises(InvalidBundleError):
            Bundle(sku, name, "FURNITURE", (BundleComponent("DESK-ASH", 1),))

    def test_with_components_returns_copy_with_new_components(self) -> None:
        original = office_set()

        changed = original.with_components([BundleComponent("LAMP-BRASS", 3)])

        assert changed.components == (BundleComponent("LAMP-BRASS", 3),)
        assert (changed.sku, changed.name, changed.category_code) == ("SET-OFFICE", "Office set", "FURNITURE")
        assert original.components[0] == BundleComponent("DESK-ASH", 1)

    def test_with_components_validates_new_components(self) -> None:
        with pytest.raises(InvalidBundleError):
            office_set().with_components([])

    def test_with_components_raises_item_discontinued_when_bundle_is_inactive(self) -> None:
        with pytest.raises(ItemDiscontinuedError):
            office_set(active=False).with_components([BundleComponent("LAMP-BRASS", 3)])

    def test_discontinue_returns_inactive_bundle_and_rejects_second_discontinuation(self) -> None:
        ended = office_set().discontinue()

        assert ended == office_set(active=False)
        with pytest.raises(ItemDiscontinuedError):
            ended.discontinue()
