"""One committed charge per provider turn. Never pass a request session here."""
import asyncio
from datetime import timedelta
from time import monotonic

from sqlalchemy import delete, func, insert, select, text, update
from sqlalchemy.exc import SQLAlchemyError

from app.core.db import SessionFactory
from app.modules.support.models import ProviderAttempt as Attempt

LOCK = 0x544F4D41544F4149  # Stable, database-local TomatoLive AI lock.


class Denied(Exception):
    def __init__(self, reason):
        self.reason = reason


def _clock(db):
    return db.scalar(select(func.clock_timestamp()))


def _midnight(db, now):
    # Policy assumption. Use PostgreSQL's timezone data, including DST.
    return db.scalar(text("SELECT date_trunc('day', CAST(:now AS timestamptz), "
                          "'America/Los_Angeles')"), {"now": now})


def _admit(db, now, rpm, rpd):
    day = _midnight(db, now)
    minute = now - timedelta(seconds=60)
    recent, today, cooldown = db.execute(select(
        func.count().filter(Attempt.attempted_at > minute),
        func.count().filter(Attempt.attempted_at >= day),
        func.max(Attempt.cooldown_until),
    )).one()
    if cooldown and cooldown > now:
        raise Denied("rate_limited")
    if recent >= rpm or today >= rpd:
        raise Denied("budget")

    # Keep at least two days, including the previous minute across midnight.
    stale = select(Attempt.id).where(
        Attempt.attempted_at < now - timedelta(hours=48),
        Attempt.cooldown_until.is_(None) | (Attempt.cooldown_until <= now),
    ).order_by(Attempt.attempted_at).limit(16)
    db.execute(delete(Attempt).where(Attempt.id.in_(stale)).execution_options(
        synchronize_session=False))
    return db.scalar(insert(Attempt).values(attempted_at=now).returning(Attempt.id))


def _cooldown(db, now, charge, seconds):
    until = now + timedelta(seconds=seconds)
    updated = db.scalar(update(Attempt).where(Attempt.id == charge).values(
        cooldown_until=func.greatest(Attempt.cooldown_until, until)
    ).returning(Attempt.id))
    if updated is None:
        raise Denied("accounting_unavailable")


class Quota:
    def __init__(self, factory=SessionFactory):
        self.factory = factory

    def _transaction(self, deadline, operation, args):
        # A cancelled to_thread call can finish in the background. It owns
        # its session and cannot initiate network traffic to the provider.
        with self.factory.begin() as db:
            db.connection()
            if monotonic() >= deadline:
                raise TimeoutError
            db.execute(text("SET LOCAL lock_timeout = '750ms'"))
            db.execute(text("SET LOCAL statement_timeout = '1s'"))
            db.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": LOCK})
            # Separate statement after locking for a fresh READ COMMITTED snapshot.
            if monotonic() >= deadline:
                raise TimeoutError
            result = operation(db, _clock(db), *args)
        return result

    async def _run(self, deadline, operation, *args):
        try:
            result = await asyncio.to_thread(self._transaction, deadline, operation, args)
        except (SQLAlchemyError, OSError) as exc:
            if monotonic() >= deadline:
                raise TimeoutError from None
            raise Denied("accounting_unavailable") from exc
        if monotonic() >= deadline:
            raise TimeoutError
        return result

    async def admit(self, settings, deadline):
        return await self._run(deadline, _admit, settings.support_gemini_rpm,
                               settings.support_gemini_rpd)

    async def cooldown(self, charge, seconds, deadline):
        await self._run(deadline, _cooldown, charge, seconds)
