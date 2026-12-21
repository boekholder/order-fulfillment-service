from collections.abc import Mapping, Sequence

import pytest
from hypothesis import given
from hypothesis import strategies as st

from order_fulfillment.domain.catalog import (
    MAX_BUNDLE_DEPTH,
    BundleComponent,
    BundleCycleError,
    BundleTooDeepError,
    bundle_depth,
    check_composition,
    containing,
    expand,
    explode,
    inactive_parts,
    reachable,
)

type Graph = dict[str, tuple[BundleComponent, ...]]


def parts(**quantities: int) -> tuple[BundleComponent, ...]:
    return tuple(BundleComponent(sku.replace("_", "-"), quantity) for sku, quantity in quantities.items())


# SET-HOME contains SET-OFFICE twice and a lamp; SET-OFFICE contains a desk and chairs.
# SET-DUO contains SET-OFFICE and SET-HOME, so CHAIR is reached on several paths.
GRAPH: Graph = {
    "SET-OFFICE": parts(DESK=1, CHAIR=3),
    "SET-HOME": parts(SET_OFFICE=2, LAMP=5),
    "SET-DUO": parts(SET_OFFICE=1, SET_HOME=1, CHAIR=4),
}


class TestExpand:
    def test_expand_returns_variant_itself_when_sku_is_not_a_bundle(self) -> None:
        assert expand("CHAIR", 7, GRAPH) == {"CHAIR": 7}

    def test_expand_multiplies_component_quantities_by_ordered_quantity(self) -> None:
        assert expand("SET-OFFICE", 2, GRAPH) == {"CHAIR": 6, "DESK": 2}

    def test_expand_multiplies_quantities_along_nested_bundles(self) -> None:
        assert expand("SET-HOME", 3, GRAPH) == {"CHAIR": 18, "DESK": 6, "LAMP": 15}

    def test_expand_counts_variant_once_per_path_when_reached_on_several_paths(self) -> None:
        # direct 4 + via SET-OFFICE 3 + via SET-HOME (2 x SET-OFFICE) 6
        assert expand("SET-DUO", 1, GRAPH) == {"CHAIR": 13, "DESK": 3, "LAMP": 5}

    def test_expand_returns_variants_sorted_by_sku(self) -> None:
        assert list(expand("SET-HOME", 1, GRAPH)) == ["CHAIR", "DESK", "LAMP"]

    def test_expand_raises_bundle_cycle_with_path_when_graph_contains_a_cycle(self) -> None:
        graph: Graph = {"A": parts(B=1), "B": parts(C=2, A=1)}

        with pytest.raises(BundleCycleError) as error:
            expand("A", 1, graph)

        assert error.value.path == ["A", "B", "A"]


class TestExplode:
    def test_explode_adds_up_variants_needed_by_several_items(self) -> None:
        result = explode({"SET-OFFICE": 2, "CHAIR": 5, "LAMP": 1}, GRAPH)

        assert result == {"CHAIR": 11, "DESK": 2, "LAMP": 1}

    def test_explode_returns_variants_sorted_by_sku(self) -> None:
        assert list(explode({"LAMP": 1, "SET-OFFICE": 1}, GRAPH)) == ["CHAIR", "DESK", "LAMP"]


class TestReachableAndContaining:
    def test_reachable_lists_item_and_all_nested_parts_sorted(self) -> None:
        assert reachable("SET-HOME", GRAPH) == ["CHAIR", "DESK", "LAMP", "SET-HOME", "SET-OFFICE"]

    def test_reachable_lists_only_the_variant_itself_for_a_variant(self) -> None:
        assert reachable("DESK", GRAPH) == ["DESK"]

    def test_reachable_terminates_when_graph_contains_a_cycle(self) -> None:
        assert reachable("A", {"A": parts(B=1), "B": parts(A=1)}) == ["A", "B"]

    def test_containing_lists_direct_and_indirect_bundles_sorted(self) -> None:
        assert containing("DESK", GRAPH) == ["SET-DUO", "SET-HOME", "SET-OFFICE"]
        assert containing("LAMP", GRAPH) == ["SET-DUO", "SET-HOME"]

    def test_containing_is_empty_for_top_level_bundle(self) -> None:
        assert containing("SET-DUO", GRAPH) == []


class TestDepth:
    def test_bundle_depth_is_zero_for_variant_and_counts_nesting_levels_for_bundles(self) -> None:
        assert bundle_depth("CHAIR", GRAPH) == 0
        assert bundle_depth("SET-OFFICE", GRAPH) == 1
        assert bundle_depth("SET-HOME", GRAPH) == 2
        assert bundle_depth("SET-DUO", GRAPH) == 3

    def test_bundle_depth_follows_the_deepest_component(self) -> None:
        graph: Graph = {"INNER": parts(CHAIR=1), "OUTER": parts(LAMP=9, INNER=1)}

        assert bundle_depth("OUTER", graph) == 2

    def test_bundle_depth_raises_bundle_cycle_when_graph_contains_a_cycle(self) -> None:
        with pytest.raises(BundleCycleError):
            bundle_depth("A", {"A": parts(B=1), "B": parts(A=1)})


class TestCheckComposition:
    def test_check_composition_accepts_new_bundle_at_maximum_depth(self) -> None:
        check_composition("SET-NEW", parts(SET_HOME=1), GRAPH)

        assert MAX_BUNDLE_DEPTH == 3

    def test_check_composition_raises_too_deep_when_new_bundle_exceeds_maximum_by_one(self) -> None:
        with pytest.raises(BundleTooDeepError) as error:
            check_composition("SET-NEW", parts(LAMP=1, SET_DUO=1), GRAPH)

        assert (error.value.sku, error.value.depth, error.value.max_depth) == ("SET-NEW", 4, 3)

    def test_check_composition_raises_too_deep_when_change_deepens_a_containing_bundle(self) -> None:
        # SET-OFFICE itself only gets depth 2, but SET-DUO above it would reach depth 4.
        inner_graph: Graph = {**GRAPH, "SET-BOX": parts(DESK=1)}

        with pytest.raises(BundleTooDeepError) as error:
            check_composition("SET-OFFICE", parts(SET_BOX=1, CHAIR=3), inner_graph)

        assert (error.value.sku, error.value.depth) == ("SET-OFFICE", 4)

    def test_check_composition_accepts_change_that_keeps_containing_bundles_at_maximum(self) -> None:
        check_composition("SET-OFFICE", parts(DESK=2, LAMP=1), GRAPH)

    def test_check_composition_raises_cycle_with_full_path_when_component_contains_the_bundle(self) -> None:
        with pytest.raises(BundleCycleError) as error:
            check_composition("SET-OFFICE", parts(DESK=1, SET_HOME=1), GRAPH)

        assert error.value.path == ["SET-OFFICE", "SET-HOME", "SET-OFFICE"]

    def test_check_composition_raises_cycle_for_indirect_containment(self) -> None:
        graph: Graph = {"A": parts(B=1), "B": parts(C=1), "C": parts(CHAIR=1)}

        with pytest.raises(BundleCycleError) as error:
            check_composition("C", parts(CHAIR=1, A=2), graph)

        assert error.value.path == ["C", "A", "B", "C"]

    def test_check_composition_accepts_diamond_without_cycle(self) -> None:
        check_composition("SET-NEW", parts(SET_OFFICE=1, SET_HOME=1), GRAPH)


class TestInactiveParts:
    def test_inactive_parts_lists_discontinued_items_anywhere_in_the_bundle_sorted(self) -> None:
        active = {sku: True for sku in reachable("SET-DUO", GRAPH)} | {"LAMP": False, "DESK": False}

        assert inactive_parts("SET-DUO", GRAPH, active) == ["DESK", "LAMP"]

    def test_inactive_parts_includes_the_item_itself(self) -> None:
        active = {sku: True for sku in reachable("SET-OFFICE", GRAPH)} | {"SET-OFFICE": False}

        assert inactive_parts("SET-OFFICE", GRAPH, active) == ["SET-OFFICE"]

    def test_inactive_parts_is_empty_when_everything_is_active(self) -> None:
        active = dict.fromkeys(reachable("SET-HOME", GRAPH), True)

        assert inactive_parts("SET-HOME", GRAPH, active) == []


VARIANTS = ["V-A", "V-B", "V-C", "V-D"]


@st.composite
def layered_graphs(draw: st.DrawFn) -> tuple[Graph, list[str]]:
    """Random acyclic graphs: every bundle only contains variants or earlier bundles."""
    graph: Graph = {}
    bundles: list[str] = []
    for index in range(draw(st.integers(1, 5))):
        pool = VARIANTS + bundles
        chosen = draw(st.lists(st.sampled_from(pool), min_size=1, max_size=4, unique=True))
        quantities = draw(st.lists(st.integers(1, 6), min_size=len(chosen), max_size=len(chosen)))
        sku = f"B-{index}"
        graph[sku] = tuple(BundleComponent(c, q) for c, q in zip(chosen, quantities, strict=True))
        bundles.append(sku)
    return graph, bundles


def reference_expand(sku: str, graph: Mapping[str, Sequence[BundleComponent]]) -> dict[str, int]:
    if sku not in graph:
        return {sku: 1}
    total: dict[str, int] = {}
    for component in graph[sku]:
        for variant, quantity in reference_expand(component.sku, graph).items():
            total[variant] = total.get(variant, 0) + quantity * component.quantity
    return total


class TestCompositionProperties:
    @given(layered_graphs(), st.integers(1, 9))
    def test_expand_scales_linearly_with_quantity_and_matches_reference(
        self, data: tuple[Graph, list[str]], quantity: int
    ) -> None:
        graph, bundles = data
        for sku in bundles:
            single = reference_expand(sku, graph)
            assert expand(sku, quantity, graph) == {v: q * quantity for v, q in sorted(single.items())}

    @given(layered_graphs())
    def test_expand_yields_only_variants_reachable_from_the_bundle(self, data: tuple[Graph, list[str]]) -> None:
        graph, bundles = data
        for sku in bundles:
            reached = set(reachable(sku, graph))
            assert set(expand(sku, 1, graph)) == {s for s in reached if s not in graph}

    @given(layered_graphs(), st.dictionaries(st.sampled_from(VARIANTS), st.integers(1, 5), min_size=1))
    def test_explode_equals_sum_of_single_expansions(
        self, data: tuple[Graph, list[str]], extra: dict[str, int]
    ) -> None:
        graph, bundles = data
        order = {bundles[-1]: 2, **extra}
        expected: dict[str, int] = {}
        for sku, quantity in order.items():
            for variant, amount in expand(sku, quantity, graph).items():
                expected[variant] = expected.get(variant, 0) + amount

        assert explode(order, graph) == dict(sorted(expected.items()))

    @given(layered_graphs())
    def test_check_composition_rejects_every_back_edge_as_cycle(self, data: tuple[Graph, list[str]]) -> None:
        graph, bundles = data
        top = bundles[-1]
        for inner in reachable(top, graph):
            if inner in graph and inner != top:
                with pytest.raises(BundleCycleError) as error:
                    check_composition(inner, (*graph[inner], BundleComponent(top, 1)), graph)
                assert error.value.path[0] == inner
                assert error.value.path[-1] == inner
                assert error.value.path[1] == top

    @given(layered_graphs())
    def test_bundle_depth_is_one_more_than_deepest_component(self, data: tuple[Graph, list[str]]) -> None:
        graph, bundles = data
        for sku in bundles:
            assert bundle_depth(sku, graph) == 1 + max(bundle_depth(c.sku, graph) for c in graph[sku])
