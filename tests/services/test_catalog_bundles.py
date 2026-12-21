import sqlite3
from datetime import timedelta

import pytest

from order_fulfillment.domain.catalog import (
    Bundle,
    BundleComponent,
    BundleCycleError,
    BundleTooDeepError,
    DuplicateSkuError,
    InvalidBundleError,
    InvalidItemRequestError,
    ItemDiscontinuedError,
    ItemNotSellableError,
    UnknownCategoryError,
    UnknownItemError,
)
from order_fulfillment.domain.common import FixedClock
from tests.conftest import START
from tests.services.catalog_support import catalog_service, parts
from tests.services.inventory_support import outbox_events, outbox_types


class TestDefineBundle:
    def test_define_bundle_persists_bundle_and_writes_bundle_defined_event(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        service = catalog_service(connection, clock)
        clock.advance(timedelta(minutes=6))

        created = service.define_bundle("SET-DUO", "Duo", "LIGHT", parts(LAMP_BRASS=2, SET_PAIR=1))

        assert created == Bundle("SET-DUO", "Duo", "LIGHT", tuple(parts(LAMP_BRASS=2, SET_PAIR=1)))
        assert service.get_bundle("SET-DUO") == created
        last = outbox_events(connection)[-1]
        assert (last.event_type, last.aggregate_id) == ("catalog.bundle_defined", "SET-DUO")
        assert last.occurred_at == START + timedelta(minutes=6)
        assert last.payload == {
            "sku": "SET-DUO",
            "category_code": "LIGHT",
            "components": [{"sku": "LAMP-BRASS", "quantity": 2}, {"sku": "SET-PAIR", "quantity": 1}],
        }

    @pytest.mark.parametrize("sku", ["SET-PAIR", "LAMP-BRASS"])
    def test_define_bundle_raises_duplicate_sku_when_sku_is_used_by_bundle_or_variant(
        self, connection: sqlite3.Connection, clock: FixedClock, sku: str
    ) -> None:
        service = catalog_service(connection, clock)
        before = outbox_types(connection)

        with pytest.raises(DuplicateSkuError):
            service.define_bundle(sku, "Other", "HOME", parts(CHAIR_ASH_M=1))

        assert outbox_types(connection) == before

    def test_define_bundle_raises_unknown_category_when_category_is_missing(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        service = catalog_service(connection, clock)

        with pytest.raises(UnknownCategoryError):
            service.define_bundle("SET-NEW", "New", "TOYS", parts(CHAIR_ASH_M=1))

        with pytest.raises(UnknownItemError):
            service.get_bundle("SET-NEW")

    def test_define_bundle_raises_unknown_item_for_first_unknown_component_in_given_order(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        service = catalog_service(connection, clock)

        with pytest.raises(UnknownItemError) as error:
            service.define_bundle("SET-NEW", "New", "HOME", parts(LAMP_BRASS=1, SOFA_9=1, DESK_1=1))

        assert error.value.sku == "SOFA-9"
        with pytest.raises(UnknownItemError):
            service.get_bundle("SET-NEW")

    def test_define_bundle_raises_item_not_sellable_when_component_contains_discontinued_variant(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        service = catalog_service(connection, clock)
        service.discontinue("LAMP-BRASS")
        before = outbox_types(connection)

        with pytest.raises(ItemNotSellableError) as error:
            service.define_bundle("SET-NEW", "New", "HOME", parts(CHAIR_ASH_M=1, SET_ROOM=1))

        assert (error.value.sku, error.value.inactive) == ("SET-ROOM", ["LAMP-BRASS"])
        assert outbox_types(connection) == before

    def test_define_bundle_accepts_maximum_depth_and_rejects_one_level_more(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        service = catalog_service(connection, clock)

        service.define_bundle("SET-HOUSE", "House", "HOME", parts(SET_ROOM=2))

        with pytest.raises(BundleTooDeepError) as error:
            service.define_bundle("SET-BLOCK", "Block", "HOME", parts(SET_HOUSE=4))
        assert error.value.depth == 4
        with pytest.raises(UnknownItemError):
            service.get_bundle("SET-BLOCK")

    def test_define_bundle_raises_bundle_cycle_when_bundle_lists_itself(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        with pytest.raises(BundleCycleError):
            catalog_service(connection, clock).define_bundle("SET-NEW", "New", "HOME", parts(SET_NEW=1))


class TestChangeBundleComponents:
    def test_change_bundle_components_replaces_components_and_writes_event_with_previous_ones(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        service = catalog_service(connection, clock)
        clock.advance(timedelta(minutes=9))

        changed = service.change_bundle_components("SET-PAIR", parts(CHAIR_ASH_M=2, LAMP_BRASS=3))

        assert changed.components == tuple(parts(CHAIR_ASH_M=2, LAMP_BRASS=3))
        assert service.get_bundle("SET-PAIR") == changed
        assert service.contents("SET-ROOM") == {"CHAIR-ASH-M": 10, "LAMP-BRASS": 9}
        last = outbox_events(connection)[-1]
        assert (last.event_type, last.occurred_at) == ("catalog.bundle_changed", START + timedelta(minutes=9))
        assert last.payload == {
            "sku": "SET-PAIR",
            "components": [{"sku": "CHAIR-ASH-M", "quantity": 2}, {"sku": "LAMP-BRASS", "quantity": 3}],
            "previous_components": [{"sku": "CHAIR-OAK-L", "quantity": 2}, {"sku": "LAMP-BRASS", "quantity": 1}],
        }

    def test_change_bundle_components_raises_cycle_and_keeps_components_when_change_closes_a_loop(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        service = catalog_service(connection, clock)
        before = outbox_types(connection)

        with pytest.raises(BundleCycleError) as error:
            service.change_bundle_components("SET-PAIR", parts(LAMP_BRASS=1, SET_ROOM=1))

        assert error.value.path == ["SET-PAIR", "SET-ROOM", "SET-PAIR"]
        assert service.get_bundle("SET-PAIR").components == tuple(parts(CHAIR_OAK_L=2, LAMP_BRASS=1))
        assert outbox_types(connection) == before

    def test_change_bundle_components_raises_too_deep_when_containing_bundle_would_exceed_maximum(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        service = catalog_service(connection, clock)
        service.define_bundle("SET-HOUSE", "House", "HOME", parts(SET_ROOM=1))
        service.define_bundle("SET-BOX", "Box", "HOME", parts(LAMP_BRASS=6))

        with pytest.raises(BundleTooDeepError) as error:
            service.change_bundle_components("SET-PAIR", parts(SET_BOX=1))

        assert (error.value.sku, error.value.depth) == ("SET-PAIR", 4)
        assert service.get_bundle("SET-PAIR").components == tuple(parts(CHAIR_OAK_L=2, LAMP_BRASS=1))

    def test_change_bundle_components_raises_item_discontinued_when_bundle_is_discontinued(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        service = catalog_service(connection, clock)
        service.discontinue("SET-PAIR")

        with pytest.raises(ItemDiscontinuedError):
            service.change_bundle_components("SET-PAIR", parts(LAMP_BRASS=1))

    def test_change_bundle_components_raises_unknown_item_when_bundle_is_missing(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        with pytest.raises(UnknownItemError):
            catalog_service(connection, clock).change_bundle_components("SET-NONE", parts(LAMP_BRASS=1))

    def test_change_bundle_components_raises_invalid_bundle_when_components_are_empty(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        with pytest.raises(InvalidBundleError):
            catalog_service(connection, clock).change_bundle_components("SET-PAIR", [])


class TestDiscontinue:
    def test_discontinue_variant_reports_sellable_bundles_containing_it_and_writes_event(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        service = catalog_service(connection, clock)
        service.define_bundle("SET-SPARE", "Spare", "HOME", parts(CHAIR_OAK_L=1))
        service.discontinue("SET-SPARE")
        clock.advance(timedelta(minutes=2))

        result = service.discontinue("CHAIR-OAK-L")

        assert result.item.active is False
        assert result.affected_bundles == ("SET-PAIR", "SET-ROOM")
        assert service.get_variant("CHAIR-OAK-L").active is False
        last = outbox_events(connection)[-1]
        assert (last.event_type, last.occurred_at) == ("catalog.item_discontinued", START + timedelta(minutes=2))
        assert last.payload == {"sku": "CHAIR-OAK-L", "kind": "VARIANT", "affected_bundles": ["SET-PAIR", "SET-ROOM"]}

    def test_discontinue_skips_active_bundles_that_were_already_unsellable(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        service = catalog_service(connection, clock)
        service.define_bundle("SET-SOLO", "Solo", "CHAIRS", parts(CHAIR_OAK_L=3))
        service.discontinue("LAMP-BRASS")

        result = service.discontinue("CHAIR-OAK-L")

        assert result.affected_bundles == ("SET-SOLO",)
        assert service.get_bundle("SET-PAIR").active is True
        assert outbox_events(connection)[-1].payload["affected_bundles"] == ["SET-SOLO"]

    def test_discontinue_reports_no_bundles_when_no_bundle_contains_the_item(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        service = catalog_service(connection, clock)

        assert service.discontinue("CHAIR-ASH-M").affected_bundles == ("SET-ROOM",)
        assert service.discontinue("SET-ROOM").affected_bundles == ()

    def test_discontinue_bundle_deactivates_only_the_bundle(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        service = catalog_service(connection, clock)

        result = service.discontinue("SET-PAIR")

        assert result.affected_bundles == ("SET-ROOM",)
        assert service.get_bundle("SET-PAIR").active is False
        assert service.get_variant("CHAIR-OAK-L").active is True
        assert service.is_sellable("CHAIR-OAK-L") is True
        assert service.is_sellable("SET-ROOM") is False

    def test_discontinue_raises_item_discontinued_and_writes_nothing_when_already_discontinued(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        service = catalog_service(connection, clock)
        service.discontinue("LAMP-BRASS")
        before = outbox_types(connection)

        with pytest.raises(ItemDiscontinuedError):
            service.discontinue("LAMP-BRASS")

        assert outbox_types(connection) == before

    def test_discontinue_raises_unknown_item_when_sku_is_missing(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        with pytest.raises(UnknownItemError):
            catalog_service(connection, clock).discontinue("SOFA-1")


class TestContentsAndSellability:
    def test_contents_resolves_one_unit_into_variants_through_nested_bundles(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        service = catalog_service(connection, clock)

        assert service.contents("SET-ROOM") == {"CHAIR-ASH-M": 4, "CHAIR-OAK-L": 6, "LAMP-BRASS": 3}
        assert service.contents("SET-PAIR") == {"CHAIR-OAK-L": 2, "LAMP-BRASS": 1}
        assert service.contents("LAMP-BRASS") == {"LAMP-BRASS": 1}

    def test_contents_raises_unknown_item_when_sku_is_missing(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        with pytest.raises(UnknownItemError):
            catalog_service(connection, clock).contents("SOFA-1")

    def test_is_sellable_turns_false_for_bundles_containing_a_discontinued_variant(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        service = catalog_service(connection, clock)
        assert service.is_sellable("SET-ROOM") is True

        service.discontinue("LAMP-BRASS")

        assert service.is_sellable("LAMP-BRASS") is False
        assert service.is_sellable("SET-PAIR") is False
        assert service.is_sellable("SET-ROOM") is False
        assert service.is_sellable("CHAIR-ASH-M") is True

    def test_is_sellable_raises_unknown_item_when_sku_is_missing(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        with pytest.raises(UnknownItemError):
            catalog_service(connection, clock).is_sellable("SOFA-1")


class TestExplode:
    def test_explode_sums_variants_over_bundles_and_single_items(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        service = catalog_service(connection, clock)

        result = service.explode([("SET-ROOM", 2), ("CHAIR-OAK-L", 5), ("SET-PAIR", 1)])

        assert result == {"CHAIR-ASH-M": 8, "CHAIR-OAK-L": 19, "LAMP-BRASS": 7}

    def test_explode_raises_invalid_item_request_when_same_sku_is_given_twice(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        service = catalog_service(connection, clock)

        with pytest.raises(InvalidItemRequestError, match="'SET-PAIR' appears more than once"):
            service.explode([("SET-PAIR", 2), ("LAMP-BRASS", 1), ("SET-PAIR", 3)])

    def test_explode_raises_unknown_item_for_alphabetically_first_unknown_sku(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        service = catalog_service(connection, clock)

        with pytest.raises(UnknownItemError) as error:
            service.explode([("TABLE-9", 1), ("SET-PAIR", 1), ("DESK-4", 2)])

        assert error.value.sku == "DESK-4"

    def test_explode_raises_item_not_sellable_naming_the_ordered_item_and_discontinued_parts(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        service = catalog_service(connection, clock)
        service.discontinue("CHAIR-OAK-L")

        with pytest.raises(ItemNotSellableError) as error:
            service.explode([("LAMP-BRASS", 1), ("SET-ROOM", 1)])

        assert (error.value.sku, error.value.inactive) == ("SET-ROOM", ["CHAIR-OAK-L"])

    def test_explode_raises_item_not_sellable_when_bundle_itself_is_discontinued(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        service = catalog_service(connection, clock)
        service.discontinue("SET-PAIR")

        with pytest.raises(ItemNotSellableError) as error:
            service.explode([("SET-PAIR", 1)])

        assert error.value.inactive == ["SET-PAIR"]

    @pytest.mark.parametrize(
        "items",
        [[], [("SET-PAIR", 0)], [("SET-PAIR", -1)], [("set-pair", 1)], [("SET-PAIR", 2), ("LAMP-BRASS", 0)]],
    )
    def test_explode_raises_invalid_item_request_when_items_are_empty_or_invalid(
        self, connection: sqlite3.Connection, clock: FixedClock, items: list[tuple[str, int]]
    ) -> None:
        with pytest.raises(InvalidItemRequestError):
            catalog_service(connection, clock).explode(items)

    def test_explode_accepts_quantity_of_one(self, connection: sqlite3.Connection, clock: FixedClock) -> None:
        assert catalog_service(connection, clock).explode([("LAMP-BRASS", 1)]) == {"LAMP-BRASS": 1}

    def test_explode_after_component_change_uses_new_components(
        self, connection: sqlite3.Connection, clock: FixedClock
    ) -> None:
        service = catalog_service(connection, clock)
        service.change_bundle_components("SET-PAIR", [BundleComponent("LAMP-BRASS", 4)])

        assert service.explode([("SET-ROOM", 1)]) == {"CHAIR-ASH-M": 4, "LAMP-BRASS": 12}
