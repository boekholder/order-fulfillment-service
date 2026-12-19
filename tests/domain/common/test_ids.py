import random
import uuid

import pytest

from order_fulfillment.domain.common import RandomIdGenerator, SequentialIdGenerator


def test_random_id_generator_returns_version_4_uuids() -> None:
    generator = RandomIdGenerator(random.Random(7))

    parsed = uuid.UUID(generator.new_id())

    assert parsed.version == 4


def test_random_id_generator_repeats_sequence_when_seeded_identically() -> None:
    first = RandomIdGenerator(random.Random(42))
    second = RandomIdGenerator(random.Random(42))

    assert [first.new_id() for _ in range(3)] == [second.new_id() for _ in range(3)]


def test_random_id_generator_returns_distinct_ids_on_consecutive_calls() -> None:
    generator = RandomIdGenerator(random.Random(42))

    ids = [generator.new_id() for _ in range(100)]

    assert len(set(ids)) == 100


def test_sequential_id_generator_returns_zero_padded_increasing_ids() -> None:
    generator = SequentialIdGenerator("ord")

    assert [generator.new_id() for _ in range(3)] == ["ord-000001", "ord-000002", "ord-000003"]


def test_sequential_id_generator_begins_at_given_start() -> None:
    generator = SequentialIdGenerator("pay", start=41)

    assert generator.new_id() == "pay-000041"
    assert generator.new_id() == "pay-000042"


def test_sequential_id_generator_raises_value_error_when_prefix_is_empty() -> None:
    with pytest.raises(ValueError, match="prefix"):
        SequentialIdGenerator("")


@pytest.mark.parametrize("start", [0, -1])
def test_sequential_id_generator_raises_value_error_when_start_is_not_positive(start: int) -> None:
    with pytest.raises(ValueError, match="start"):
        SequentialIdGenerator("ord", start=start)
