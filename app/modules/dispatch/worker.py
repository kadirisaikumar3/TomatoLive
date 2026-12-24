"""Run separately with python -m app.modules.dispatch.worker."""
import logging
import signal
from dataclasses import dataclass
from datetime import timedelta
from threading import Event
from uuid import UUID, uuid4

from sqlalchemy import and_, func, or_, select, text
from sqlalchemy.exc import SQLAlchemyError

import app.models  # Register cross-module mappings for standalone startup.
from app.core.config import get_settings
from app.core.db import SessionFactory, engine
from app.modules.dispatch.health import heartbeat_path, record_progress
from app.modules.dispatch.models import Assignment, DispatchJob, Offer
from app.modules.dispatch.service import (
    RETRY_SECONDS, expire, lock_order_job, lock_reservation, reserve, schedule,
)

LEASE = timedelta(seconds=10)


@dataclass(frozen=True)
class Claim:
    order_id: UUID
    token: UUID


def limit_waits(db):
    # SKIP LOCKED applies to rows. Also bound waits on table locks during claims.
    db.execute(text("SET LOCAL lock_timeout = '2s'"))
    db.execute(text("SET LOCAL statement_timeout = '5s'"))


def claim_one(sessions) -> Claim | None:
    # Only the job is locked here. Never wait for an order in this transaction.
    with sessions.begin() as db:
        limit_waits(db)
        due = func.statement_timestamp()
        job = db.scalar(
            select(DispatchJob).where(or_(
                and_(DispatchJob.state.in_(("QUEUED", "RETRY", "WAITING_OFFER")),
                     DispatchJob.available_at <= due),
                and_(DispatchJob.state == "CLAIMED", DispatchJob.lease_until <= due),
            )).order_by(DispatchJob.available_at, DispatchJob.id)
            .limit(1).with_for_update(skip_locked=True)
        )
        if not job:
            return None
        job.state = "CLAIMED"
        # Bound rapid retries. Overflow remains durable at the slowest cadence.
        job.attempts = min(job.attempts + 1, len(RETRY_SECONDS))
        job.lease_token = uuid4()
        job.lease_until = db.scalar(select(func.clock_timestamp())) + LEASE
        return Claim(job.order_id, job.lease_token)


def process(sessions, claim: Claim, radius_km: float) -> bool:
    with sessions.begin() as db:
        limit_waits(db)
        order, job = lock_order_job(db, claim.order_id)
        now = db.scalar(select(func.clock_timestamp()))
        if (not job or job.state != "CLAIMED" or job.lease_token != claim.token
                or job.lease_until <= now):
            return False
        if order.status != "READY" or db.scalar(select(Assignment.id).where(
                Assignment.order_id == order.id, Assignment.released_at.is_(None))):
            schedule(job, "CANCELLED" if order.status == "CANCELLED" else "COMPLETED", now)
            return True

        pending = db.execute(select(Offer.id, Offer.rider_id, Offer.slot_number).where(
            Offer.order_id == order.id, Offer.status == "PENDING")).one_or_none()
        if pending:
            slot, offer = lock_reservation(db, *pending)
            now = db.scalar(select(func.clock_timestamp()))
            if now >= offer.expires_at:
                # Release first. The next iteration ranks riders without holding this slot.
                expire(job, slot, offer, now)
            else:
                schedule(job, "WAITING_OFFER", offer.expires_at)
        else:
            reserve(db, order, job, radius_km)
        return True


def run_once(sessions, radius_km: float) -> bool:
    claim = claim_one(sessions)
    if not claim:
        return False
    return process(sessions, claim, radius_km)


def poll(sessions, radius, heartbeat):
    worked = run_once(sessions, radius)
    # A successful empty claim is a live database round trip. Exceptions
    # bypass this write so repeated database failures make the probe stale.
    if heartbeat is not None:
        record_progress(heartbeat)
    return worked


def main():
    stop = Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: stop.set())
    radius = get_settings().dispatch_radius_km
    heartbeat = heartbeat_path()
    delay = 0.25
    logging.basicConfig(level=logging.INFO)
    logging.info("Dispatch worker started")
    try:
        while not stop.is_set():
            try:
                worked = poll(SessionFactory, radius, heartbeat)
            except SQLAlchemyError as exc:
                # The transaction rolled back. A committed claim becomes due on lease expiry.
                logging.warning("Dispatch database error (%s)", type(exc).__name__)
                stop.wait(delay)
                delay = min(delay * 2, 8)
            else:
                delay = 0.25
                if not worked:
                    stop.wait(delay)
    finally:
        engine.dispose()
        logging.info("Dispatch worker stopped")


if __name__ == "__main__":
    main()
