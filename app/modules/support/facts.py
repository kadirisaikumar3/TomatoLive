"""Customer-safe projections. No provider arguments participate in database reads."""
import asyncio
from datetime import datetime
from time import monotonic
from typing import Literal

from pydantic import BaseModel

from app.modules.tracking.eta import Motion
from app.modules.tracking.service import TERMINAL, snapshot


class Delay(BaseModel):
    classification: Literal["preparation", "assignment", "pickup", "delivery",
                          "no_confirmed_delay", "insufficient_evidence"]
    stage: str | None = None
    elapsed_seconds: int | None = None
    threshold_seconds: int | None = None
    dispatch_pending: bool = False
    last_attempt_no_slot: bool = False


class Facts(BaseModel):
    as_of: datetime
    status: str
    assigned: bool
    location: Literal["fresh", "stale", "unavailable", "not_applicable"]
    eta_seconds: int | None
    eta_reason: str | None
    delay: Delay


def classify(row, settings):
    unknown = Delay(classification="insufficient_evidence")
    if row.status in TERMINAL:
        return Delay(classification="no_confirmed_delay")
    if (row.created_at is None or row.updated_at is None
            or not row.created_at <= row.updated_at <= row.now):
        return unknown
    if row.assignment:
        if (row.assigned_at is None or not row.created_at <= row.assigned_at <= row.now
                or row.dispatch_state != "COMPLETED"):
            return unknown
        if ((row.status == "READY" and row.assigned_at < row.updated_at)
                or (row.status == "PICKED_UP" and row.assigned_at > row.updated_at)):
            return unknown
    if row.status == "ACCEPTED" and not row.assignment and row.dispatch_state is None:
        stage, since, limit = "preparation", row.updated_at, settings.support_prep_seconds
    elif row.status == "READY" and not row.assignment:
        if row.dispatch_state not in {"QUEUED", "CLAIMED", "WAITING_OFFER", "RETRY"}:
            return unknown
        stage, since, limit = "assignment", row.updated_at, settings.support_assignment_seconds
    elif row.status == "READY" and row.assignment:
        stage, since, limit = "pickup", row.assigned_at, settings.support_pickup_seconds
    elif row.status == "PICKED_UP" and row.assignment:
        stage, since, limit = "delivery", row.updated_at, settings.support_delivery_seconds
    else:
        return unknown
    elapsed = int((row.now - since).total_seconds())
    return Delay(classification=stage if elapsed >= limit else "no_confirmed_delay",
                 stage=stage, elapsed_seconds=elapsed, threshold_seconds=limit,
                 dispatch_pending=stage == "assignment",
                 last_attempt_no_slot=(stage == "assignment" and row.dispatch_state == "RETRY"
                                       and row.no_slot is True))


class Observations:
    """Only the application event loop touches this bounded, expiring cache."""

    def __init__(self, capacity=300, ttl=60):
        self.entries = {}
        self.capacity = capacity
        self.ttl = ttl

    def close(self):
        for _, timer in self.entries.values():
            timer.cancel()
        self.entries.clear()

    def read(self, row, hub, settings):
        key = (row.customer_id, row.id, row.assignment)
        for old in list(self.entries):
            if old[1] == row.id and old != key:
                self.entries.pop(old)[1].cancel()
        motion = Motion()
        if hub is not None:
            expires, recent = hub.recent.get(row.id, (0, None))
            entry = hub.history.get(row.id) or (recent if expires > monotonic() else None)
            if entry and entry[:2] == (row.customer_id, row.assignment):
                motion.samples = entry[2].samples.copy()
        cached = self.entries.pop(key, None)
        if cached:
            previous, timer = cached
            timer.cancel()
            if not motion.samples or (previous.samples[-1].version, len(previous.samples)) > (
                    motion.samples[-1].version, len(motion.samples)):
                motion = previous
        state = snapshot(row, motion)
        assigned = state["assignment_id"] is not None
        if assigned and motion.samples and state["fresh"]:
            if len(self.entries) >= self.capacity:
                self.entries.pop(next(iter(self.entries)))[1].cancel()
            timer = asyncio.get_running_loop().call_later(self.ttl, self.entries.pop, key, None)
            self.entries[key] = (motion, timer)
        location = "not_applicable"
        if assigned:
            location = "unavailable" if not state["location"] else (
                "fresh" if state["fresh"] else "stale")
        return Facts(as_of=row.now, status=row.status, assigned=assigned, location=location,
                     eta_seconds=state["eta"]["seconds"], eta_reason=state["eta"]["reason"],
                     delay=classify(row, settings))
