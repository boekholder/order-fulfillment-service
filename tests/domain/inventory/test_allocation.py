from collections import Counter

import pytest
from hypothesis import assume, given
from hypothesis import strategies as st

from order_fulfillment.domain.inventory import InsufficientStockError, ReservationLine, WarehouseStock, allocate


def wh(code: str, priority: int, **available: int) -> WarehouseStock:
    return WarehouseStock(code, priority, {sku.replace("_", "-"): qty for sku, qty in available.items()})


class TestAllocationExamples:
    def test_allocate_serves_whole_request_from_one_warehouse_when_it_has_everything(self) -> None:
        candidates = [
            wh("BER", 1, CHAIR=9, TABLE=0),
            wh("HAM", 2, CHAIR=6, TABLE=3),
        ]

        lines = allocate({"CHAIR": 5, "TABLE": 2}, candidates)

        assert lines == [ReservationLine("CHAIR", "HAM", 5), ReservationLine("TABLE", "HAM", 2)]

    def test_allocate_prefers_lower_priority_value_when_two_warehouses_cover_everything(self) -> None:
        candidates = [wh("HAM", 4, CHAIR=8), wh("MUC", 2, CHAIR=8), wh("BER", 3, CHAIR=8)]

        assert allocate({"CHAIR": 6}, candidates) == [ReservationLine("CHAIR", "MUC", 6)]

    def test_allocate_prefers_lower_code_when_coverage_and_priority_are_equal(self) -> None:
        candidates = [wh("MUC", 2, CHAIR=8), wh("FRA", 2, CHAIR=8)]

        assert allocate({"CHAIR": 6}, candidates) == [ReservationLine("CHAIR", "FRA", 6)]

    def test_allocate_picks_warehouse_covering_most_units_before_one_with_largest_single_stock(self) -> None:
        candidates = [
            wh("BIG", 1, CHAIR=50),
            wh("MIX", 2, CHAIR=4, TABLE=3, LAMP=2),
            wh("LMP", 3, LAMP=5),
        ]

        lines = allocate({"CHAIR": 4, "TABLE": 3, "LAMP": 2}, candidates)

        assert lines == [
            ReservationLine("CHAIR", "MIX", 4),
            ReservationLine("LAMP", "MIX", 2),
            ReservationLine("TABLE", "MIX", 3),
        ]

    def test_allocate_judges_each_next_warehouse_by_what_is_still_missing(self) -> None:
        candidates = [
            wh("BER", 1, CHAIR=2),
            wh("HAM", 2, CHAIR=1, LAMP=1),
            wh("MUC", 3, LAMP=2),
        ]

        lines = allocate({"CHAIR": 2, "LAMP": 2}, candidates)

        assert lines == [ReservationLine("CHAIR", "BER", 2), ReservationLine("LAMP", "MUC", 2)]

    def test_allocate_splits_sku_across_warehouses_when_no_single_one_has_enough(self) -> None:
        candidates = [wh("BER", 1, CHAIR=4), wh("HAM", 2, CHAIR=7), wh("MUC", 3, CHAIR=2)]

        lines = allocate({"CHAIR": 10}, candidates)

        assert lines == [ReservationLine("CHAIR", "BER", 3), ReservationLine("CHAIR", "HAM", 7)]

    def test_allocate_fills_remaining_skus_from_next_best_warehouse(self) -> None:
        candidates = [wh("BER", 1, CHAIR=5, TABLE=1), wh("HAM", 2, TABLE=4, LAMP=3)]

        lines = allocate({"CHAIR": 5, "TABLE": 3, "LAMP": 2}, candidates)

        assert lines == [
            ReservationLine("CHAIR", "BER", 5),
            ReservationLine("LAMP", "HAM", 2),
            ReservationLine("TABLE", "BER", 1),
            ReservationLine("TABLE", "HAM", 2),
        ]

    def test_allocate_succeeds_when_combined_stock_matches_request_exactly(self) -> None:
        candidates = [wh("BER", 1, CHAIR=3), wh("HAM", 2, CHAIR=4)]

        lines = allocate({"CHAIR": 7}, candidates)

        assert sum(line.quantity for line in lines) == 7

    def test_allocate_raises_insufficient_stock_when_combined_stock_is_one_short(self) -> None:
        candidates = [wh("BER", 1, CHAIR=3), wh("HAM", 2, CHAIR=4)]

        with pytest.raises(InsufficientStockError) as error:
            allocate({"CHAIR": 8}, candidates)

        assert (error.value.sku, error.value.requested, error.value.available) == ("CHAIR", 8, 7)

    def test_allocate_reports_alphabetically_first_short_sku_when_several_are_short(self) -> None:
        candidates = [wh("BER", 1, LAMP=1, CHAIR=2, TABLE=9)]

        with pytest.raises(InsufficientStockError) as error:
            allocate({"TABLE": 3, "LAMP": 4, "CHAIR": 5}, candidates)

        assert (error.value.sku, error.value.requested, error.value.available) == ("CHAIR", 5, 2)

    def test_allocate_raises_insufficient_stock_with_zero_available_when_sku_is_stocked_nowhere(self) -> None:
        with pytest.raises(InsufficientStockError) as error:
            allocate({"SOFA": 2}, [wh("BER", 1, CHAIR=5)])

        assert error.value.available == 0

    def test_allocate_ignores_negative_availability_instead_of_counting_it(self) -> None:
        candidates = [wh("BER", 1, CHAIR=-4), wh("HAM", 2, CHAIR=6)]

        with pytest.raises(InsufficientStockError) as error:
            allocate({"CHAIR": 3}, [wh("BER", 1, CHAIR=-4), wh("HAM", 2, CHAIR=2)])

        assert error.value.available == 2
        assert allocate({"CHAIR": 6}, candidates) == [ReservationLine("CHAIR", "HAM", 6)]


skus = st.sampled_from(["CHAIR", "TABLE", "LAMP", "SOFA"])
warehouse_stock = st.builds(
    lambda code, priority, available: WarehouseStock(code, priority, available),
    st.sampled_from(["BER", "HAM", "MUC", "FRA", "KOE"]),
    st.integers(min_value=0, max_value=5),
    st.dictionaries(skus, st.integers(min_value=0, max_value=20), max_size=4),
)
candidate_lists = st.lists(warehouse_stock, min_size=1, max_size=5, unique_by=lambda c: c.warehouse_code)
requests = st.dictionaries(skus, st.integers(min_value=1, max_value=30), min_size=1, max_size=4)


def _is_satisfiable(requested: dict[str, int], candidates: list[WarehouseStock]) -> bool:
    return all(sum(c.supply(sku) for c in candidates) >= qty for sku, qty in requested.items())


class TestAllocationProperties:
    @given(requests, candidate_lists)
    def test_allocate_reserves_exactly_the_requested_quantity_per_sku(
        self, requested: dict[str, int], candidates: list[WarehouseStock]
    ) -> None:
        assume(_is_satisfiable(requested, candidates))

        totals: Counter[str] = Counter()
        for line in allocate(requested, candidates):
            totals[line.sku] += line.quantity

        assert dict(totals) == requested

    @given(requests, candidate_lists)
    def test_allocate_never_takes_more_than_a_warehouse_has(
        self, requested: dict[str, int], candidates: list[WarehouseStock]
    ) -> None:
        assume(_is_satisfiable(requested, candidates))
        by_code = {c.warehouse_code: c for c in candidates}

        lines = allocate(requested, candidates)

        assert all(0 < line.quantity <= by_code[line.warehouse_code].supply(line.sku) for line in lines)
        assert len({(line.sku, line.warehouse_code) for line in lines}) == len(lines)
        assert lines == sorted(lines, key=lambda line: (line.sku, line.warehouse_code))

    @given(candidate_lists, st.data())
    def test_allocate_uses_one_warehouse_when_any_single_warehouse_can_serve_everything(
        self, candidates: list[WarehouseStock], data: st.DataObject
    ) -> None:
        stocked = [c for c in candidates if any(qty > 0 for qty in c.available.values())]
        assume(stocked)
        source = data.draw(st.sampled_from(stocked))
        in_stock = sorted(sku for sku, qty in source.available.items() if qty > 0)
        chosen = data.draw(st.lists(st.sampled_from(in_stock), min_size=1, unique=True))
        requested = {sku: data.draw(st.integers(1, source.supply(sku))) for sku in chosen}
        full = [c for c in candidates if all(c.supply(sku) >= qty for sku, qty in requested.items())]
        expected = min(full, key=lambda c: (c.priority, c.warehouse_code)).warehouse_code

        lines = allocate(requested, candidates)

        assert {line.warehouse_code for line in lines} == {expected}

    @given(requests, candidate_lists)
    def test_allocate_raises_insufficient_stock_exactly_when_combined_stock_is_too_small(
        self, requested: dict[str, int], candidates: list[WarehouseStock]
    ) -> None:
        if _is_satisfiable(requested, candidates):
            allocate(requested, candidates)
        else:
            with pytest.raises(InsufficientStockError):
                allocate(requested, candidates)
