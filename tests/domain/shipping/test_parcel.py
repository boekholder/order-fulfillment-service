import pytest
from hypothesis import given
from hypothesis import strategies as st

from order_fulfillment.domain.common import Money
from order_fulfillment.domain.shipping import (
    VOLUMETRIC_DIVISOR_MM3_PER_GRAM,
    InvalidShippingSetupError,
    PackedUnit,
    ParcelTooHeavyError,
    ParcelWeight,
    Tariff,
    WeightBracket,
    parse_tariff,
    weigh,
)


def eur(cents: int) -> Money:
    return Money(cents, "EUR")


TARIFF = parse_tariff(
    [WeightBracket(10000, eur(890)), WeightBracket(2000, eur(490)), WeightBracket(31500, eur(1590))], "EUR"
)


class TestWeigh:
    def test_weigh_counts_5000_cubic_centimetres_as_one_kilogram(self) -> None:
        assert VOLUMETRIC_DIVISOR_MM3_PER_GRAM == 5000
        assert weigh({"BOX": 1}, {"BOX": PackedUnit(1, 5_000_000)}).volumetric_grams == 1000

    def test_weigh_sums_weight_and_volume_of_every_unit(self) -> None:
        units = {"CHAIR": PackedUnit(7400, 86_400_000), "LAMP": PackedUnit(900, 16_400_000)}

        weight = weigh({"CHAIR": 2, "LAMP": 3}, units)

        assert weight == ParcelWeight(actual_grams=17500, volumetric_grams=44400)

    def test_weigh_rounds_volumetric_weight_up_once_for_the_whole_parcel(self) -> None:
        weight = weigh({"BOX": 2}, {"BOX": PackedUnit(1, 5001)})

        assert weight.volumetric_grams == 3

    def test_weigh_does_not_round_up_when_volume_is_a_whole_number_of_grams(self) -> None:
        assert weigh({"BOX": 2}, {"BOX": PackedUnit(1, 5000)}).volumetric_grams == 2

    def test_weigh_rounds_up_a_volume_just_above_a_whole_gram(self) -> None:
        assert weigh({"BOX": 1}, {"BOX": PackedUnit(1, 10001)}).volumetric_grams == 3

    def test_chargeable_weight_is_the_actual_weight_when_parcel_is_dense(self) -> None:
        assert ParcelWeight(actual_grams=5200, volumetric_grams=5199).chargeable_grams == 5200

    def test_chargeable_weight_is_the_volumetric_weight_when_parcel_is_bulky(self) -> None:
        assert ParcelWeight(actual_grams=5199, volumetric_grams=5200).chargeable_grams == 5200


class TestTariff:
    def test_parse_tariff_orders_brackets_by_weight(self) -> None:
        assert [bracket.max_grams for bracket in TARIFF.brackets] == [2000, 10000, 31500]
        assert (TARIFF.currency, TARIFF.max_grams) == ("EUR", 31500)

    @pytest.mark.parametrize(
        ("grams", "cents"),
        [(1, 490), (2000, 490), (2001, 890), (10000, 890), (10001, 1590), (31500, 1590)],
    )
    def test_price_for_uses_the_lightest_bracket_whose_limit_the_weight_does_not_exceed(
        self, grams: int, cents: int
    ) -> None:
        assert TARIFF.price_for(grams) == eur(cents)

    def test_price_for_raises_parcel_too_heavy_when_weight_exceeds_the_heaviest_bracket(self) -> None:
        with pytest.raises(ParcelTooHeavyError) as raised:
            TARIFF.price_for(31501)

        assert (raised.value.chargeable_grams, raised.value.max_grams) == (31501, 31500)

    def test_parse_tariff_accepts_equal_prices_for_neighbouring_brackets(self) -> None:
        tariff = parse_tariff([WeightBracket(1000, eur(500)), WeightBracket(2000, eur(500))], "EUR")

        assert tariff == Tariff((WeightBracket(1000, eur(500)), WeightBracket(2000, eur(500))))

    def test_parse_tariff_accepts_a_free_bracket(self) -> None:
        assert parse_tariff([WeightBracket(1000, eur(0))], "EUR").price_for(1000) == eur(0)

    @pytest.mark.parametrize(
        ("brackets", "message"),
        [
            ([], "at least one weight bracket"),
            ([WeightBracket(0, eur(490))], "positive integers"),
            ([WeightBracket(-5, eur(490))], "positive integers"),
            ([WeightBracket(2000, Money(490, "USD"))], "must be in EUR"),
            ([WeightBracket(2000, eur(-1))], "must not be negative"),
            ([WeightBracket(2000, eur(490)), WeightBracket(2000, eur(590))], "more than once"),
            ([WeightBracket(2000, eur(490)), WeightBracket(5000, eur(489))], "cheaper than a lighter one"),
        ],
    )
    def test_parse_tariff_raises_invalid_setup_when_brackets_break_a_rule(
        self, brackets: list[WeightBracket], message: str
    ) -> None:
        with pytest.raises(InvalidShippingSetupError, match=message):
            parse_tariff(brackets, "EUR")


@given(
    limits=st.lists(st.integers(1, 50_000), min_size=1, max_size=6, unique=True),
    steps=st.lists(st.integers(0, 500), min_size=6, max_size=6),
    lighter=st.integers(1, 50_000),
    heavier=st.integers(1, 50_000),
)
def test_price_for_never_charges_a_heavier_parcel_less(
    limits: list[int], steps: list[int], lighter: int, heavier: int
) -> None:
    ordered = sorted(limits)
    prices = [sum(steps[: index + 1]) for index in range(len(ordered))]
    tariff = parse_tariff([WeightBracket(g, eur(p)) for g, p in zip(ordered, prices, strict=False)], "EUR")
    lighter, heavier = sorted((lighter, heavier))
    if heavier > tariff.max_grams:
        return

    assert tariff.price_for(lighter) <= tariff.price_for(heavier)
