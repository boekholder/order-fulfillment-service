from __future__ import annotations

from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel

from order_fulfillment.events.dispatcher import DispatchReport, OutboxDispatcher
from order_fulfillment.persistence.outbox import OutboxEntry

router = APIRouter(prefix="/admin/outbox", tags=["outbox"])


def get_dispatcher(request: Request) -> OutboxDispatcher:
    dispatcher: OutboxDispatcher = request.app.state.services.dispatcher
    return dispatcher


Dispatcher = Annotated[OutboxDispatcher, Depends(get_dispatcher)]


class DispatchReportOut(BaseModel):
    dispatched: int
    retrying: int
    dead: int
    deferred: int

    @classmethod
    def of(cls, report: DispatchReport) -> DispatchReportOut:
        return cls(dispatched=report.dispatched, retrying=report.retrying, dead=report.dead, deferred=report.deferred)


class OutboxEntryOut(BaseModel):
    id: int
    event_type: str
    aggregate_id: str
    occurred_at: datetime
    attempts: int
    last_error: str | None
    next_attempt_at: datetime | None
    dead_at: datetime | None

    @classmethod
    def of(cls, entry: OutboxEntry) -> OutboxEntryOut:
        return cls(
            id=entry.id,
            event_type=entry.event.event_type,
            aggregate_id=entry.event.aggregate_id,
            occurred_at=entry.event.occurred_at,
            attempts=entry.attempts,
            last_error=entry.last_error,
            next_attempt_at=entry.next_attempt_at,
            dead_at=entry.dead_at,
        )


@router.post("/dispatch")
def dispatch(dispatcher: Dispatcher) -> DispatchReportOut:
    return DispatchReportOut.of(dispatcher.dispatch())


@router.get("/dead")
def list_dead_entries(dispatcher: Dispatcher) -> list[OutboxEntryOut]:
    return [OutboxEntryOut.of(entry) for entry in dispatcher.dead_entries()]


@router.post("/{entry_id}/requeue")
def requeue(entry_id: int, dispatcher: Dispatcher) -> OutboxEntryOut:
    return OutboxEntryOut.of(dispatcher.requeue(entry_id))
