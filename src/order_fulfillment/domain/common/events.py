from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime

type JsonValue = str | int | bool | list[JsonValue] | dict[str, JsonValue] | None


@dataclass(frozen=True, slots=True)
class DomainEvent:
    """Something that happened in the domain and that other modules may react to.

    Events are written to the outbox in the same transaction as the change they describe.
    """

    event_type: str
    aggregate_id: str
    occurred_at: datetime
    payload: Mapping[str, JsonValue]

    def __post_init__(self) -> None:
        if not self.event_type:
            raise ValueError("event_type must not be empty")
        if not self.aggregate_id:
            raise ValueError("aggregate_id must not be empty")
        if self.occurred_at.utcoffset() is None:
            raise ValueError("occurred_at must be timezone-aware")
