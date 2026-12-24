import asyncio
import secrets
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from uuid import uuid4

import pytest
from pydantic import SecretStr, ValidationError

from app.core.config import Settings, get_settings
from app.modules.support import gemini
from app.modules.support.facts import Observations, classify
from app.modules.tracking.service import TrackingHub

NOW = datetime.now(timezone.utc)


def test_configuration_requires_explicit_independent_credentials():
    defaults = Settings(_env_file=None, support_provider="disabled",
                        support_gemini_model="", support_gemini_key="")
    assert defaults.support_gemini_key is None and defaults.support_gemini_model is None
    valid = {**defaults.model_dump(), "support_provider": "gemini",
             "support_gemini_model": "gemini-3.1-flash-lite",
             "support_gemini_key": SecretStr(secrets.token_hex(24))}
    assert Settings.model_validate(valid).support_provider == "gemini"
    for overrides in [
        {"support_provider": "disabled"},
        {"support_gemini_key": "short"},
        {"support_gemini_key": None},
        {"support_gemini_key": defaults.jwt_secret_key},
        {"support_gemini_model": "unverified-model"},
        {"support_timeout_seconds": float("inf")},
    ]:
        with pytest.raises(ValidationError):
            Settings.model_validate({**valid, **overrides})


@pytest.mark.parametrize("status,assigned,job,stage,limit", [
    ("ACCEPTED", False, None, "preparation", 1200),
    ("READY", False, "QUEUED", "assignment", 300),
    ("READY", True, "COMPLETED", "pickup", 600),
    ("PICKED_UP", True, "COMPLETED", "delivery", 1800),
])
def test_classification_boundaries(status, assigned, job, stage, limit):
    for age in [limit-1, limit, limit+1]:
        since = NOW - timedelta(seconds=age)
        row = SimpleNamespace(status=status, assignment=assigned, dispatch_state=job, now=NOW,
                              created_at=NOW-timedelta(hours=2), assigned_at=since, updated_at=since)
        outcome = classify(row, get_settings())
        assert outcome.classification == (stage if age >= limit else "no_confirmed_delay")
        assert outcome.elapsed_seconds == age and outcome.threshold_seconds == limit
        assert outcome.dispatch_pending == (stage == "assignment")


@pytest.mark.parametrize("status", ["PLACED", "READY", "PICKED_UP", "ACCEPTED", "CANCELLED", "DELIVERED"])
def test_unknown_and_terminal(status):
    row = SimpleNamespace(status=status, assignment=None, dispatch_state=None,
                          created_at=NOW, updated_at=NOW + timedelta(seconds=1), now=NOW)
    expected = "no_confirmed_delay" if status in {"CANCELLED", "DELIVERED"} else "insufficient_evidence"
    assert classify(row, get_settings()).classification == expected


def test_borrow_tracking_history_without_mutating_it():
    async def run():
        hub = TrackingHub()
        cache = Observations()
        row = SimpleNamespace(id=uuid4(), customer_id=uuid4(), assignment=uuid4(),
                              status="READY", version=3, now=NOW, location_version=1,
                              lat=0, lng=.001, delivery_lat=0, delivery_lng=.003,
                              pickup_lat=0, pickup_lng=0, assigned_at=NOW-timedelta(seconds=20),
                              created_at=NOW-timedelta(minutes=2), updated_at=NOW-timedelta(minutes=1),
                              dispatch_state="COMPLETED",
                              received_at=NOW-timedelta(seconds=5), observed_at=NOW-timedelta(seconds=5))
        hub.render(row)
        row.location_version, row.lng, row.received_at, row.observed_at = 2, .0005, NOW, NOW
        facts = cache.read(row, hub, get_settings())
        assert facts.eta_seconds in (35, 36)
        assert len(hub.history[row.id][2].samples) == 1
        row.assignment = uuid4()
        assert cache.read(row, hub, get_settings()).eta_reason == "insufficient_history"
        cache.close()
        assert not cache.entries
    asyncio.run(run())


def test_timeout_cancel_and_budgets(monkeypatch):
    async def run():
        from unittest.mock import AsyncMock
        provider = gemini.Gemini(AsyncMock())
        closed = []
        admitted = asyncio.Event()

        async def slow(*args, **kwargs):
            reader = asyncio.StreamReader()
            reader.feed_data(b"HTTP/1.1 200 OK\r\nContent-Length: 10\r\n\r\n{")

            async def drain():
                if provider.pending == 4:
                    admitted.set()

            return reader, SimpleNamespace(write=lambda _: None, drain=drain,
                    transport=SimpleNamespace(abort=lambda: closed.append(True)))

        monkeypatch.setattr(gemini, "open_connection", slow)
        settings = get_settings().model_copy(update={"support_provider": "gemini",
            "support_gemini_key": SecretStr(secrets.token_hex(20)),
            "support_gemini_model": "gemini-3.1-flash-lite", "support_timeout_seconds": .1})
        uid = uuid4()

        def start():
            return provider.plan(settings, "status", None, uid)

        tasks = [asyncio.create_task(start()) for _ in range(4)]
        await asyncio.wait_for(admitted.wait(), 1)
        assert await start() == (None, "busy")
        tasks[0].cancel()
        with pytest.raises(asyncio.CancelledError):
            await tasks[0]
        assert all(r == (None, "timeout") for r in await asyncio.gather(*tasks[1:]))
        assert provider.pending == 0 and len(closed) == 4
        monkeypatch.setattr(gemini, "PER_CUSTOMER", 4)
        assert await start() == (None, "budget")
        monkeypatch.setattr(gemini, "PER_MINUTE", 4)
        assert await provider.plan(settings, "order", None, uuid4()) == (None, "budget")
        monkeypatch.setattr(gemini, "monotonic", lambda: 1e15)
        assert await start() == (None, "timeout")
        assert len(provider.starts) == 1
    asyncio.run(run())


@pytest.mark.parametrize("name,maximum", [("support_gemini_rpm", 12), ("support_gemini_rpd", 400)])
def test_quota_settings(name, maximum, monkeypatch):
    monkeypatch.delenv(name.upper(), raising=False)
    assert getattr(Settings(_env_file=None), name) == maximum
    assert getattr(Settings(_env_file=None, **{name: 1}), name) == 1
    for value in [0, maximum + 1]:
        with pytest.raises(ValidationError):
            Settings(_env_file=None, **{name: value})


def test_accounting_acquisition_inside_timeout(monkeypatch):
    import threading
    from unittest.mock import AsyncMock

    started = threading.Event()
    release = threading.Event()

    def blocked():
        started.set()
        release.wait(2)
        raise TimeoutError

    async def run():
        provider = gemini.Gemini(gemini.Quota(SimpleNamespace(begin=blocked)))
        connect = AsyncMock()
        monkeypatch.setattr(gemini, "open_connection", connect)
        settings = get_settings().model_copy(update={
            "support_provider": "gemini", "support_timeout_seconds": .15,
            "support_gemini_key": SecretStr(secrets.token_hex(24)),
            "support_gemini_model": "gemini-3.1-flash-lite"})
        start = asyncio.get_running_loop().time()
        try:
            assert await provider.plan(settings, "status", None, uuid4()) == (None, "timeout")
            assert started.is_set() and asyncio.get_running_loop().time() - start < 1
            connect.assert_not_called()
        finally:
            release.set()
    asyncio.run(run())


def test_invalid_chronology_and_dispatch_evidence():
    row = SimpleNamespace(status="READY", created_at=NOW-timedelta(hours=1),
                          updated_at=NOW-timedelta(minutes=20), assigned_at=None,
                          assignment=True, dispatch_state="COMPLETED", now=NOW)
    for stamp in [None, NOW+timedelta(seconds=1), NOW-timedelta(minutes=21)]:
        row.assigned_at = stamp
        assert classify(row, get_settings()).classification == "insufficient_evidence"
    row.assigned_at = NOW-timedelta(minutes=11)
    assert classify(row, get_settings()).classification == "pickup"
    row.status = "PICKED_UP"
    assert classify(row, get_settings()).classification == "insufficient_evidence"
    row.status, row.assignment = "READY", None
    assert classify(row, get_settings()).classification == "insufficient_evidence"
    row.dispatch_state = "WAITING_OFFER"
    for stamp in [None, NOW+timedelta(seconds=1), NOW-timedelta(hours=2)]:
        row.updated_at = stamp
        assert classify(row, get_settings()).classification == "insufficient_evidence"


def test_cache_capacity_isolation_expiry_and_terminal():
    async def run():
        cache = Observations(capacity=2, ttl=.05)
        settings = get_settings()
        row = SimpleNamespace(id=uuid4(), customer_id=uuid4(), assignment=uuid4(),
                              status="READY", version=3, now=NOW, location_version=1,
                              lat=0, lng=.001, delivery_lat=0, delivery_lng=.003,
                              pickup_lat=0, pickup_lng=0, assigned_at=NOW-timedelta(seconds=20),
                              created_at=NOW-timedelta(minutes=2), updated_at=NOW-timedelta(minutes=1),
                              dispatch_state="COMPLETED", received_at=NOW-timedelta(seconds=5),
                              observed_at=NOW-timedelta(seconds=5))
        cache.read(row, None, settings)
        row.customer_id = uuid4()
        row.location_version, row.lng, row.received_at, row.observed_at = 2, .0005, NOW, NOW
        assert cache.read(row, None, settings).eta_reason == "insufficient_history"
        assert len(cache.entries) == 1
        row.status = "CANCELLED"
        row.assignment = None
        assert cache.read(row, None, settings).eta_reason == "terminal"
        assert not cache.entries
        row.status, row.assignment = "READY", uuid4()
        for _ in range(3):
            row.id = uuid4()
            assert cache.read(row, None, settings).eta_seconds is None
        assert len(cache.entries) == 2
        await asyncio.sleep(.1)
        assert not cache.entries
    asyncio.run(run())
