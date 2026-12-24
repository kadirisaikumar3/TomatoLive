import asyncio
from contextlib import asynccontextmanager, AsyncExitStack
from datetime import timedelta
import json
from threading import Event
from time import perf_counter
from uuid import uuid4

from httpx import ASGITransport, AsyncClient
import pytest
from sqlalchemy import event, func, select
from sqlalchemy.exc import OperationalError

from app.core.config import get_settings
from app.core.errors import APIError
from app.main import app
from app.models import DispatchJob, Offer, Order, Restaurant, Rider, RiderLocation, RiderSlot, User
from app.modules.auth.models import Role
from app.modules.auth.security import issue_token
from app.modules.dispatch.service import accept
from app.modules.dispatch.worker import run_once
from app.modules.orders.lifecycle import transition
from app.modules.tracking.service import TrackingHub


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture
def data(dispatch_sessions):
    owner, other, shop, rider = (uuid4() for _ in range(4))
    orders = [uuid4() for _ in range(4)]
    with dispatch_sessions.begin() as db:
        db.add_all([User(id=owner, role="customer"), User(id=other, role="customer"),
                    User(id=shop, role="restaurant"), User(id=rider, role="rider")])
        db.flush()
        db.add_all([Restaurant(id=shop, lat=0, lng=0), Rider(id=rider, capacity=1)])
        db.flush()
        stamp = db.scalar(select(func.clock_timestamp())) - timedelta(seconds=20)
        db.add(RiderSlot(rider_id=rider, slot_number=1, capacity=1))
        db.add(RiderLocation(rider_id=rider, lat=0, lng=.001,
                             observed_at=stamp, received_at=stamp))
        db.add_all(Order(id=i, customer_id=owner, restaurant_id=shop, status="READY",
                         total=100, delivery_lat=0, delivery_lng=.003) for i in orders)
        db.flush()
        db.add(DispatchJob(order_id=orders[0]))
    return owner, other, shop, rider, orders


@pytest.fixture
async def hub(dispatch_sessions):
    async with TrackingHub(dispatch_sessions, interval=60) as service:
        app.state.tracking = service
        try:
            yield service
        finally:
            del app.state.tracking
    assert not service.subscribers and not service.history and service.task.done()


def token(uid, role=Role.CUSTOMER, ttl=300):
    return "Bearer " + issue_token(uid, role, get_settings().model_copy(
        update={"jwt_access_ttl_seconds": ttl}))


@pytest.mark.anyio
async def test_permissions(data, hub):
    owner, other, _, rider, orders = data
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as http:
        for auth, oid, code in [
            ("", orders[0], 401), ("Bearer invalid", orders[0], 401),
            (token(owner, ttl=-1), orders[0], 401), (token(rider, Role.RIDER), orders[0], 403),
            (token(other), orders[0], 404), (token(owner), uuid4(), 404),
        ]:
            response = await http.get(f"/api/orders/{oid}/track", headers={"Authorization": auth})
            assert response.status_code == code
            assert response.json()["error"]["code"] == {
                401: "UNAUTHENTICATED", 403: "FORBIDDEN", 404: "NOT_FOUND"}[code]
        assert not hub.subscribers and hub.opening == 0


@asynccontextmanager
async def connect(owner, order, last_id="", block=None):
    """Exercise actual ASGI frames without HTTPX buffering an infinite body."""
    inbox, out = asyncio.Queue(), asyncio.Queue()
    inbox.put_nowait({"type": "http.request", "body": b""})
    scope = dict(type="http", method="GET", path=f"/api/orders/{order}/track",
                 query_string=b"", scheme="http", http_version="1.1",
                 headers=[(b"authorization", token(owner).encode()),
                          (b"last-event-id", last_id.encode())])
    async def send(message):
        if block and message.get("body"):
            block[0].set()
            await block[1].wait()
            block[2].set()
        await out.put(message)

    task = asyncio.create_task(app(scope, inbox.get, send))

    async def read():
        message = await asyncio.wait_for(out.get(), 4)
        assert message["body"].endswith(b"\n\n")
        fields = dict(line.split(": ", 1) for line in message["body"].decode().splitlines() if line)
        return fields["event"], json.loads(fields["data"]), fields["id"]

    try:
        start = await asyncio.wait_for(out.get(), 4)
        assert start["status"] == 200
        assert dict(start["headers"])[b"content-type"].startswith(b"text/event-stream")
        assert dict(start["headers"])[b"cache-control"] == b"no-store"
        assert dict(start["headers"])[b"x-accel-buffering"] == b"no"
        assert dict(start["headers"])[b"x-request-id"]
        yield read, task
    finally:
        inbox.put_nowait({"type": "http.disconnect"})
        await asyncio.wait_for(task, 4)


def assign(factory, rider):
    assert run_once(factory, 5)
    with factory.begin() as db:
        offer = db.scalar(select(Offer))
        return accept(db, rider, offer.id)


def change(factory, oid, actor, status):
    with factory.begin() as db:
        order = db.get(Order, oid, with_for_update=True)
        transition(db, order, status, db.get(User, actor))


@pytest.mark.anyio
async def test_live_trip(data, hub, dispatch_sessions):
    owner, _, _, rider, orders = data
    pool = dispatch_sessions.kw["bind"].pool
    before = pool.checkedout()
    async with connect(owner, orders[0]) as (read, task):
        name, first, _ = await read()
        assert name == "snapshot" and first["assignment_id"] is None
        assert first["location"] is None and first["eta"]["reason"] == "unassigned"
        assert pool.checkedout() == before
        assignment = assign(dispatch_sessions, rider)
        await hub.poll()
        name, assigned, event_id = await read()
        assert name == "update" and assigned["assignment_id"] == str(assignment)
        assert assigned["fresh"] and assigned["location"]["lng"] == .001
        assert str(rider) not in json.dumps(assigned)
        assert assigned["eta"]["reason"] == "insufficient_history"
        await hub.poll()
        assert next(iter(hub.subscribers)).queue.empty()
        with dispatch_sessions.begin() as db:
            loc = db.get(RiderLocation, rider)
            loc.lng, loc.version = .0005, 2
            loc.observed_at = loc.received_at = loc.observed_at + timedelta(seconds=5)
        await hub.poll()
        _, moving, _ = await read()
        assert moving["eta"]["seconds"] in (35, 36)
        assert moving["eta"]["basis"] == "measured"
        assert pool.checkedout() == before
        async with connect(owner, orders[0], event_id) as (again, _):
            name, restored, new_id = await again()
            assert name == "snapshot" and restored == moving and event_id != new_id
        change(dispatch_sessions, orders[0], rider, "PICKED_UP")
        await hub.poll()
        _, pickup, _ = await read()
        assert pickup["status"] == "PICKED_UP" and pickup["eta"]["seconds"] in (25, 26)
        change(dispatch_sessions, orders[0], rider, "DELIVERED")
        await hub.poll()
        name, final, _ = await read()
        assert name == "terminal" and final["status"] == "DELIVERED"
        assert final["location"] is final["assignment_id"] is final["eta"]["seconds"] is None
        await asyncio.wait_for(task, 2)
    assert not hub.subscribers and not hub.history and pool.checkedout() == before


@pytest.mark.anyio
async def test_missing_stale_cancel(data, hub, dispatch_sessions):
    owner, _, shop, rider, orders = data
    assign(dispatch_sessions, rider)
    with dispatch_sessions.begin() as db:
        order = db.get(Order, orders[0])
        order.delivery_lat = order.delivery_lng = None
    async with connect(owner, orders[0]) as (read, _):
        assert (await read())[1]["eta"]["reason"] == "missing_destination"
        with dispatch_sessions.begin() as db:
            db.get(RiderLocation, rider).received_at = func.now() - timedelta(seconds=60)
        await hub.poll()
        _, stale, _ = await read()
        assert not stale["fresh"] and stale["eta"]["reason"] == "stale_location"
        change(dispatch_sessions, orders[0], shop, "CANCELLED")
        await hub.poll()
        name, final, _ = await read()
        assert name == "terminal" and final["assignment_id"] is None
    async with connect(owner, orders[0]) as (read, task):
        name, value, _ = await read()
        assert name == "terminal" and value == final and value["status"] == "CANCELLED"
        await asyncio.wait_for(task, 2)


@pytest.mark.anyio
async def test_location_loss_and_customer_revocation(data, hub, dispatch_sessions):
    owner, _, _, rider, orders = data
    assign(dispatch_sessions, rider)
    async with connect(owner, orders[0]) as (read, task):
        assert (await read())[1]["location"]
        with dispatch_sessions.begin() as db:
            db.get(Rider, rider).is_active = False
        await hub.poll()
        _, value, _ = await read()
        assert value["location"] is None and value["eta"]["reason"] == "location_unavailable"
        with dispatch_sessions.begin() as db:
            db.get(User, owner).is_active = False
        await hub.poll()
        await asyncio.wait_for(task, 2)
        assert not hub.subscribers


@pytest.mark.anyio
async def test_smoke(data, hub, dispatch_sessions):
    owner, _, shop, _, orders = data
    pool = dispatch_sessions.kw["bind"].pool
    baseline = pool.checkedout()
    start = perf_counter()
    async with AsyncExitStack() as stack:
        clients = await asyncio.gather(*(stack.enter_async_context(connect(owner, orders[i % 4]))
                                         for i in range(32)))
        frames = await asyncio.gather(*(read() for read, _ in clients))
        assert all(f[1]["order_id"] == str(orders[i % 4]) for i, f in enumerate(frames))
        assert len(hub.subscribers) == 32 and pool.checkedout() == baseline
        opened = perf_counter()
        change(dispatch_sessions, orders[0], shop, "CANCELLED")
        queries = []

        def count(conn, cursor, statement, *args):
            if "FROM orders" in statement:
                queries.append(statement)

        engine = dispatch_sessions.kw["bind"]
        event.listen(engine, "before_cursor_execute", count)
        try:
            tick = perf_counter()
            await hub.poll()
            updates = await asyncio.gather(*(read() for read, _ in clients[::4]))
            elapsed = perf_counter() - tick
        finally:
            event.remove(engine, "before_cursor_execute", count)
        assert len(queries) == 1
        assert all(f[0] == "terminal" and f[1]["order_id"] == str(orders[0]) for f in updates)
        assert all(s.queue.empty() for s in hub.subscribers)
    assert pool.checkedout() == baseline and not hub.subscribers and not hub.history
    print(f"32 streams / 4 orders: open {opened-start:.3f}s, one SELECT to 8 terminal "
          f"frames {elapsed:.3f}s, total {perf_counter()-start:.3f}s, pool delta 0")


@pytest.mark.anyio
async def test_recovery_limits_shutdown(data, dispatch_sessions, monkeypatch):
    owner, _, shop, _, orders = data
    async with TrackingHub(dispatch_sessions, interval=.05, limit=1) as service:
        app.state.tracking = service
        original = service.batch
        calls = []

        def flaky(ids):
            calls.append(perf_counter())
            if len(calls) == 1:
                raise OperationalError(None, None, Exception())
            return original(ids)

        monkeypatch.setattr(service, "batch", flaky)
        async with connect(owner, orders[0]) as (read, _):
            await read()
            async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as http:
                response = await http.get(f"/api/orders/{orders[0]}/track",
                                          headers={"Authorization": token(owner)})
                assert response.status_code == 503
            change(dispatch_sessions, orders[0], shop, "CANCELLED")
            assert (await read())[0] == "terminal"
            assert calls[1] - calls[0] >= .09
        stack = AsyncExitStack()
        read, task = await stack.enter_async_context(connect(owner, orders[1]))
        await read()
    await asyncio.wait_for(task, 2)
    await stack.aclose()
    del app.state.tracking
    assert not service.subscribers and not service.history and service.task.done()

def test_openapi_tracking():
    operation = app.openapi()["paths"]["/api/orders/{id}/track"]["get"]
    assert set(operation["responses"]["200"]["content"]) == {"text/event-stream"}
    assert operation["security"] == [{"HTTPBearer": []}]
    assert {"401", "403", "404", "422", "503"} <= operation["responses"].keys()


@pytest.mark.anyio
async def test_blocked_revocation_and_timeout(data, hub, dispatch_sessions):
    owner, other, _, _, orders = data
    block = [asyncio.Event() for _ in range(3)]
    async with connect(owner, orders[0], block=block) as (_, task):
        await asyncio.wait_for(block[0].wait(), 2)
        sub = next(iter(hub.subscribers))
        sub.publish(dict(sub.last, version=2))
        with dispatch_sessions.begin() as db:
            db.get(Order, orders[0]).customer_id = other
        await hub.poll()
        await asyncio.wait_for(task, 2)
        assert sub.revoked.is_set() and not block[2].is_set()
    assert not hub.subscribers
    hub.limits = hub.limits.model_copy(update={"send_seconds": .05})
    block = [asyncio.Event() for _ in range(3)]
    async with connect(other, orders[0], block=block) as (_, task):
        await asyncio.wait_for(task, 2)
        assert block[0].is_set() and not block[2].is_set()
    assert not hub.subscribers


@pytest.mark.anyio
async def test_reconnect_without_overlapping_streams(data, hub, dispatch_sessions):
    owner, _, _, rider, orders = data
    assign(dispatch_sessions, rider)
    async with connect(owner, orders[0]) as (read, _):
        await read()
        with dispatch_sessions.begin() as db:
            loc = db.get(RiderLocation, rider)
            loc.lng, loc.version = .0005, 2
            loc.observed_at = loc.received_at = loc.observed_at + timedelta(seconds=5)
        await hub.poll()
        _, moving, prev = await read()
    assert not hub.history and len(hub.recent) == 1
    async with connect(owner, orders[0], prev) as (read, _):
        name, restored, current = await read()
        assert name == "snapshot" and moving == restored and restored["eta"]["seconds"]
        assert current.split("-")[0] != prev.split("-")[0] and current.endswith("-1")
    hub.recent[orders[0]] = (0, hub.recent[orders[0]][1])
    await hub.poll()
    assert not hub.recent
    async with connect(owner, orders[0]) as (read, _):
        assert (await read())[1]["eta"]["reason"] == "insufficient_history"


@pytest.mark.anyio
async def test_cancelled_admission_owns_gate_until_db_release(data, hub, dispatch_sessions):
    from fastapi.security import HTTPAuthorizationCredentials

    owner, _, _, _, orders = data
    credentials = HTTPAuthorizationCredentials(scheme="Bearer", credentials=token(owner)[7:])
    hub.limit = 2
    pool = dispatch_sessions.kw["bind"].pool
    baseline = pool.checkedout()
    entered, release = Event(), Event()

    def pause(session, transaction, connection):
        entered.set()
        assert release.wait(4)

    def start():
        return hub.subscribe(orders[0], credentials, get_settings())

    event.listen(dispatch_sessions, "after_begin", pause)
    first = asyncio.create_task(start())
    try:
        assert await asyncio.to_thread(entered.wait, 2)
        second = asyncio.create_task(start())
        await asyncio.sleep(0)
        assert hub.opening == 2 and pool.checkedout() == baseline + 1
        with pytest.raises(APIError) as busy:
            await start()
        assert busy.value.status == 503
        second.cancel()
        with pytest.raises(asyncio.CancelledError):
            await second
        first.cancel()
        await asyncio.sleep(.03)
        assert hub.opening == 1 and hub.gate.locked() and not first.done()
    finally:
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await first
        event.remove(dispatch_sessions, "after_begin", pause)
    assert not hub.opening and not hub.gate.locked() and pool.checkedout() == baseline
    hub.remove(await start())


@pytest.mark.anyio
async def test_normal_poll_latency(data, dispatch_sessions, monkeypatch):
    owner, _, shop, _, orders = data
    engine = dispatch_sessions.kw["bind"]
    baseline = engine.pool.checkedout()
    async with TrackingHub(dispatch_sessions, interval=1) as service:
        monkeypatch.setattr(app.state, "tracking", service, raising=False)
        start = perf_counter()
        async with AsyncExitStack() as stack:
            clients = await asyncio.gather(*(stack.enter_async_context(connect(owner, orders[i % 4]))
                                             for i in range(32)))
            frames = await asyncio.gather(*(read() for read, _ in clients))
            assert all(f[1]["order_id"] == str(orders[i % 4]) for i, f in enumerate(frames))
            opened = perf_counter()
            assert engine.pool.checkedout() == baseline
            queries = []

            def count(conn, cursor, statement, parameters, *args):
                if "FROM orders" in statement:
                    queries.append(len(set(orders).intersection(parameters.values())))

            # Exclude the writer's SELECT FOR UPDATE and any admission reads.
            async with service.gate:
                change(dispatch_sessions, orders[0], shop, "CANCELLED")
                committed = perf_counter()
                event.listen(engine, "before_cursor_execute", count)
            try:
                updates = await asyncio.gather(*(read() for read, _ in clients[::4]))
                latency = perf_counter() - committed
            finally:
                event.remove(engine, "before_cursor_execute", count)
            assert all(f[0] == "terminal" and f[1]["order_id"] == str(orders[0]) for f in updates)
            assert queries == [4]
        assert not service.subscribers and not service.history and not service.recent
        assert engine.pool.checkedout() == baseline
        print(f"Normal 1s poll 32/4: opened {opened-start:.3f}s, commit to 8 terminal "
              f"frames {latency:.3f}s, 1 SELECT, total {perf_counter()-start:.3f}s, pool delta 0")


@pytest.mark.anyio
async def test_cancel_poller_and_failed_query_release(data, dispatch_sessions, monkeypatch):
    from sqlalchemy import text
    from sqlalchemy.exc import SQLAlchemyError

    owner, _, _, _, orders = data
    engine = dispatch_sessions.kw["bind"]
    before = engine.pool.checkedout()
    service = TrackingHub(dispatch_sessions, interval=60)
    monkeypatch.setattr(app.state, "tracking", service, raising=False)
    async with connect(owner, orders[0]) as (read, _):
        await read()
        timeout = service.timeout
        service.timeout = text("SELECT 1 / 0")
        with pytest.raises(SQLAlchemyError):
            await service.poll()
        assert engine.pool.checkedout() == before and not service.gate.locked()
        service.timeout = timeout
        entered, release = Event(), Event()

        def hold(session, transaction, connection):
            entered.set()
            assert release.wait(4)

        event.listen(dispatch_sessions, "after_begin", hold)
        service.interval = .02
        task = asyncio.create_task(service.run())
        try:
            assert await asyncio.to_thread(entered.wait, 2)
            task.cancel()
            await asyncio.sleep(.03)
            assert service.gate.locked() and engine.pool.checkedout() == before + 1
        finally:
            release.set()
            with pytest.raises(asyncio.CancelledError):
                await task
            event.remove(dispatch_sessions, "after_begin", hold)
        assert not service.gate.locked() and engine.pool.checkedout() == before
        await service.poll()
    assert not service.subscribers
