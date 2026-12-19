from __future__ import annotations

import random
import uuid
from typing import Protocol


class IdGenerator(Protocol):
    def new_id(self) -> str: ...


class RandomIdGenerator:
    """Generates version 4 UUIDs from an injected random source."""

    def __init__(self, rng: random.Random) -> None:
        self._rng = rng

    def new_id(self) -> str:
        return str(uuid.UUID(int=self._rng.getrandbits(128), version=4))


class SequentialIdGenerator:
    """Generates readable, strictly increasing ids such as ``ord-000001``."""

    def __init__(self, prefix: str, start: int = 1) -> None:
        if not prefix:
            raise ValueError("prefix must not be empty")
        if start < 1:
            raise ValueError("start must be positive")
        self._prefix = prefix
        self._next = start

    def new_id(self) -> str:
        value = f"{self._prefix}-{self._next:06d}"
        self._next += 1
        return value
