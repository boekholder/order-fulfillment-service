from collections.abc import Iterator

import pytest
from hypothesis import given
from hypothesis import strategies as st

from order_fulfillment.domain.common import Money
from order_fulfillment.domain.shipping import (
    Hub,
    InvalidShippingSetupError,
    Lane,
    NoRouteError,
    Route,
    cheapest_route,
)


def eur(cents: int) -> Money:
    return Money(cents, "EUR")


def lane(origin: str, destination: str, cents: int, days: int = 1) -> Lane:
    return Lane(origin, destination, eur(cents), days)


class TestHubAndLane:
    def test_hub_keeps_code_and_name(self) -> None:
        assert (Hub("H-BER", "Berlin").code, Hub("H-BER", "Berlin").name) == ("H-BER", "Berlin")

    @pytest.mark.parametrize("code", ["", "h-ber", "-BER", "H BER"])
    def test_hub_raises_invalid_setup_when_code_is_malformed(self, code: str) -> None:
        with pytest.raises(InvalidShippingSetupError, match="invalid hub code"):
            Hub(code, "Berlin")

    def test_hub_raises_invalid_setup_when_name_is_blank(self) -> None:
        with pytest.raises(InvalidShippingSetupError, match="hub name"):
            Hub("H-BER", "  ")

    def test_lane_accepts_zero_cost_and_zero_transit_days(self) -> None:
        assert lane("A", "B", 0, 0) == Lane("A", "B", eur(0), 0)

    def test_lane_raises_invalid_setup_when_it_connects_a_hub_with_itself(self) -> None:
        with pytest.raises(InvalidShippingSetupError, match="two different hubs"):
            lane("A", "A", 100)

    def test_lane_raises_invalid_setup_when_cost_is_negative(self) -> None:
        with pytest.raises(InvalidShippingSetupError, match="must not be negative"):
            lane("A", "B", -1)

    @pytest.mark.parametrize("days", [-1, True])
    def test_lane_raises_invalid_setup_when_transit_days_are_not_a_non_negative_integer(self, days: int) -> None:
        with pytest.raises(InvalidShippingSetupError, match="transit days"):
            lane("A", "B", 100, days)


class TestCheapestRoute:
    def test_cheapest_route_prefers_cheaper_detour_over_expensive_direct_lane(self) -> None:
        lanes = [lane("A", "D", 900), lane("A", "B", 200), lane("B", "C", 300), lane("C", "D", 250)]

        assert cheapest_route(lanes, "A", "D", "EUR") == Route(("A", "B", "C", "D"), eur(750), 3)

    def test_cheapest_route_improves_a_hub_found_first_on_an_expensive_lane(self) -> None:
        lanes = [lane("A", "B", 1000), lane("A", "C", 100), lane("C", "B", 100), lane("B", "D", 100)]

        assert cheapest_route(lanes, "A", "D", "EUR") == Route(("A", "C", "B", "D"), eur(300), 3)

    def test_cheapest_route_settles_a_hub_only_with_its_cheapest_cost_even_if_reached_over_more_lanes(self) -> None:
        lanes = [
            lane("A", "E", 500),
            lane("A", "B", 100),
            lane("B", "C", 100),
            lane("C", "E", 100),
            lane("E", "F", 100),
        ]

        assert cheapest_route(lanes, "A", "F", "EUR") == Route(("A", "B", "C", "E", "F"), eur(400), 4)

    def test_cheapest_route_follows_lanes_only_in_their_direction(self) -> None:
        with pytest.raises(NoRouteError) as raised:
            cheapest_route([lane("B", "A", 100)], "A", "B", "EUR")

        assert (raised.value.origin, raised.value.destination) == ("A", "B")

    def test_cheapest_route_raises_no_route_when_destination_is_unreachable(self) -> None:
        with pytest.raises(NoRouteError):
            cheapest_route([lane("A", "B", 100), lane("C", "D", 100)], "A", "D", "EUR")

    def test_cheapest_route_needs_no_lane_when_origin_is_the_destination(self) -> None:
        assert cheapest_route([lane("A", "B", 100)], "A", "A", "EUR") == Route(("A",), eur(0), 0)

    def test_cheapest_route_breaks_cost_ties_by_fewer_transit_days(self) -> None:
        lanes = [lane("A", "B", 200, 3), lane("A", "C", 100, 1), lane("C", "B", 100, 1)]

        assert cheapest_route(lanes, "A", "B", "EUR") == Route(("A", "C", "B"), eur(200), 2)

    def test_cheapest_route_breaks_cost_and_day_ties_by_fewer_lanes(self) -> None:
        lanes = [lane("A", "B", 200, 2), lane("A", "C", 100, 1), lane("C", "B", 100, 1)]

        assert cheapest_route(lanes, "A", "B", "EUR") == Route(("A", "B"), eur(200), 2)

    def test_cheapest_route_breaks_remaining_ties_by_hub_codes(self) -> None:
        lanes = [lane("A", "Y", 100), lane("Y", "Z", 100), lane("A", "X", 100), lane("X", "Z", 100)]

        assert cheapest_route(lanes, "A", "Z", "EUR").hubs == ("A", "X", "Z")

    def test_cheapest_route_prices_the_route_in_the_given_currency(self) -> None:
        assert cheapest_route([lane("A", "B", 450)], "A", "B", "EUR").cost == eur(450)


HUBS = ["A", "B", "C", "D", "E"]


def all_simple_paths(lanes: list[Lane], origin: str, destination: str) -> Iterator[list[Lane]]:
    def walk(hub: str, visited: tuple[str, ...], path: list[Lane]) -> Iterator[list[Lane]]:
        if hub == destination:
            yield path
            return
        for candidate in lanes:
            if candidate.origin == hub and candidate.destination not in visited:
                yield from walk(candidate.destination, (*visited, candidate.destination), [*path, candidate])

    yield from walk(origin, (origin,), [])


@st.composite
def networks(draw: st.DrawFn) -> list[Lane]:
    pairs = [(a, b) for a in HUBS for b in HUBS if a != b]
    chosen = draw(st.lists(st.sampled_from(pairs), unique=True, max_size=12))
    return [lane(a, b, draw(st.integers(0, 9)) * 100, draw(st.integers(0, 3))) for a, b in chosen]


@given(lanes=networks(), origin=st.sampled_from(HUBS), destination=st.sampled_from(HUBS))
def test_cheapest_route_matches_the_best_of_all_simple_paths(lanes: list[Lane], origin: str, destination: str) -> None:
    def key(path: list[Lane]) -> tuple[int, int, int, tuple[str, ...]]:
        hubs = (origin, *(step.destination for step in path))
        return (sum(s.cost.cents for s in path), sum(s.transit_days for s in path), len(path), hubs)

    candidates = sorted(key(path) for path in all_simple_paths(lanes, origin, destination))
    if not candidates:
        with pytest.raises(NoRouteError):
            cheapest_route(lanes, origin, destination, "EUR")
        return

    route = cheapest_route(lanes, origin, destination, "EUR")

    cost, days, _, hubs = candidates[0]
    assert route == Route(hubs, eur(cost), days)
