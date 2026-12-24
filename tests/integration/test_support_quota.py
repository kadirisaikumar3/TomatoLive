"""No external requests. Each committed quota test owns a disposable schema."""
import asyncio
from datetime import datetime, timedelta, timezone
from time import monotonic
from uuid import uuid4

import pytest
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import func, inspect, insert, select, text

from app.core.config import get_settings
from app.core.db import Base
from app.models import Order, ProviderAttempt as Attempt, Restaurant, User
from app.modules.support import gemini, quota


@pytest.fixture
def anyio_backend():
    return "asyncio"


def deadline():
    return monotonic() + 6


def moment(hour=12):
    return datetime(2026, 12, 24, hour, tzinfo=timezone.utc)


@pytest.mark.anyio
async def test_parallel_admission(dispatch_sessions):
    settings = get_settings().model_copy(update={"support_gemini_rpm": 12})
    results = await asyncio.gather(*(
        quota.Quota(dispatch_sessions).admit(settings, deadline()) for _ in range(20)
    ), return_exceptions=True)
    accepted = [x for x in results if isinstance(x, int)]
    assert len(set(accepted)) == len(accepted) == 12
    assert sum(isinstance(x, quota.Denied) and x.reason == "budget" for x in results) == 8
    with dispatch_sessions() as db:
        assert set(db.scalars(select(Attempt.id))) == set(accepted)
        assert set(Attempt.__table__.columns.keys()) == {"id", "attempted_at", "cooldown_until"}
    with pytest.raises(quota.Denied, match="budget"):
        await quota.Quota(dispatch_sessions).admit(settings, deadline())


@pytest.mark.anyio
async def test_windows_and_pruning(dispatch_sessions, monkeypatch):
    factory = dispatch_sessions
    now = moment(8)  # Pacific midnight in December.
    monkeypatch.setattr(quota, "_clock", lambda db: now)
    settings = get_settings().model_copy(update={"support_gemini_rpm": 1, "support_gemini_rpd": 1})
    service = quota.Quota(factory)
    with factory.begin() as db:
        db.add_all(Attempt(attempted_at=now-timedelta(days=3)) for _ in range(21))
        db.add(Attempt(attempted_at=now-timedelta(seconds=59, microseconds=999999)))
        db.add(Attempt(attempted_at=now-timedelta(days=4), cooldown_until=now+timedelta(days=1)))
        db.flush()
        # Even an old record with an active cooldown must survive pruning.
        with pytest.raises(quota.Denied, match="rate_limited"):
            quota._admit(db, now, 1, 1)
    with pytest.raises(quota.Denied, match="rate_limited"):
        await service.admit(settings, deadline())
    with factory.begin() as db:
        db.scalar(select(Attempt).where(Attempt.cooldown_until.is_not(None))).cooldown_until = now
    with pytest.raises(quota.Denied, match="budget"):
        await service.admit(settings, deadline())
    now += timedelta(microseconds=1)
    await service.admit(settings, deadline())
    with factory() as db:
        assert db.scalar(select(func.count()).select_from(Attempt)) == 8
    now += timedelta(seconds=60)
    with pytest.raises(quota.Denied, match="budget"):
        await service.admit(settings, deadline())
    now += timedelta(days=1)
    await service.admit(settings, deadline())


@pytest.mark.anyio
async def test_daily_400(dispatch_sessions, monkeypatch):
    now = moment()
    monkeypatch.setattr(quota, "_clock", lambda db: now)
    with dispatch_sessions.begin() as db:
        db.execute(insert(Attempt), [{"attempted_at": now-timedelta(seconds=60+i*6)}
                                     for i in range(399)])
    service = quota.Quota(dispatch_sessions)
    settings = get_settings().model_copy(update={"support_gemini_rpd": 400})
    await service.admit(settings, deadline())
    with pytest.raises(quota.Denied, match="budget"):
        await service.admit(settings, deadline())


@pytest.mark.parametrize("month,day,hours", [(3, 8, 23), (11, 1, 25)])
def test_pacific_midnight_dst(db, month, day, hours):
    now = datetime(2026, month, day, 12, tzinfo=timezone.utc)
    start = quota._midnight(db, now)
    end = quota._midnight(db, now + timedelta(days=1))
    assert end-start == timedelta(hours=hours)
    assert quota._midnight(db, end-timedelta(microseconds=1)) == start
    assert quota._midnight(db, end) == end


@pytest.mark.anyio
async def test_cooldown_never_shortens(dispatch_sessions, monkeypatch):
    now = moment()
    monkeypatch.setattr(quota, "_clock", lambda db: now)
    service = quota.Quota(dispatch_sessions)
    charge = await service.admit(get_settings(), deadline())
    await asyncio.gather(*(service.cooldown(charge, delay, deadline()) for delay in (90, 300, 45)))
    await service.cooldown(charge, 10, deadline())
    with dispatch_sessions() as db:
        assert db.get(Attempt, charge).cooldown_until == now + timedelta(seconds=300)
    assert gemini.retry_seconds([]) == 60
    for raw, expected in [(b"bad", 60), (b"0", 60), (b"90000", 86400), (b"30", 30)]:
        assert gemini.retry_seconds([(b"retry-after", raw)]) == expected


@pytest.mark.anyio
async def test_transaction_is_independent(dispatch_sessions):
    uid = uuid4()
    with dispatch_sessions() as unrelated:
        unrelated.add(User(id=uid, role="customer"))
        unrelated.flush()
        charge = await quota.Quota(dispatch_sessions).admit(get_settings(), deadline())
        unrelated.rollback()
    with dispatch_sessions() as db:
        assert db.get(User, uid) is None and db.get(Attempt, charge) is not None


@pytest.mark.anyio
async def test_lock_deadline(dispatch_sessions):
    service = quota.Quota(dispatch_sessions)
    with dispatch_sessions.begin() as blocker:
        blocker.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": quota.LOCK})
        with pytest.raises(quota.Denied, match="accounting_unavailable"):
            await asyncio.wait_for(service.admit(get_settings(), deadline()), 2)
    with dispatch_sessions() as db:
        assert not db.scalar(select(func.count()).select_from(Attempt))


def test_upgrade_existing_records(isolated_database_factory):
    with isolated_database_factory("0001_identity_core") as (conn, config):
        customer, shop, oid = uuid4(), uuid4(), uuid4()
        conn.execute(insert(User), [{"id": customer, "role": "customer"},
                                    {"id": shop, "role": "restaurant"}])
        conn.execute(insert(Restaurant).values(id=shop, lat=12, lng=77))
        conn.execute(insert(Order).values(id=oid, customer_id=customer, restaurant_id=shop, total=100))

        def snapshot():
            return [conn.execute(select(table).order_by(table.id)).all()
                    for table in (User, Restaurant, Order)]

        before = snapshot()
        assert [len(group) for group in before] == [2, 1, 1]
        assert Attempt.__tablename__ not in inspect(conn).get_table_names()
        command.upgrade(config, "0002_support_provider_attempts")
        assert snapshot() == before
        assert compare_metadata(MigrationContext.configure(conn), Base.metadata) == []
        assert conn.scalar(select(func.count()).select_from(Attempt)) == 0
        command.downgrade(config, "0001_identity_core")
        assert Attempt.__tablename__ not in inspect(conn).get_table_names()
        assert snapshot() == before
