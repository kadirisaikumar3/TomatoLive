"""Dispatch tests use independent PostgreSQL transactions in a fresh schema per case."""
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier
from time import perf_counter
from uuid import uuid4

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import event, func, select

from app.core.config import get_settings
from app.core.db import get_session
from app.core.errors import APIError
from app.main import app
from app.models import (
    Assignment, DispatchJob, Offer, Order, Restaurant, Rider, RiderLocation, RiderSlot, User,
)
from app.modules.auth.models import Role
from app.modules.auth.security import issue_token
from app.modules.dispatch import health, worker
from app.modules.dispatch.service import accept
from app.modules.dispatch.worker import claim_one, process, run_once
from app.modules.orders.lifecycle import transition


@pytest.fixture
def anyio_backend():
    return "asyncio"


def seed(factory, points, orders=1, capacity=1, pickup=(0, 0)):
    customer, shop = uuid4(), uuid4()
    riders = [uuid4() for _ in points]
    ids = [uuid4() for _ in range(orders)]
    with factory.begin() as db:
        db.add_all([User(id=customer, role="customer"), User(id=shop, role="restaurant")])
        db.add_all(User(id=r, role="rider") for r in riders)
        db.flush()
        db.add(Restaurant(id=shop, lat=pickup[0], lng=pickup[1]))
        db.add_all(Rider(id=r, capacity=capacity) for r in riders)
        db.flush()
        for rider, (lat, lng) in zip(riders, points):
            db.add(RiderLocation(rider_id=rider, lat=lat, lng=lng))
            db.add_all(RiderSlot(rider_id=rider, slot_number=n, capacity=capacity)
                       for n in range(1, capacity + 1))
        db.add_all(Order(id=i, customer_id=customer, restaurant_id=shop, status="READY",
                         total=100, delivery_lat=1, delivery_lng=1) for i in ids)
        db.flush()
        db.add_all(DispatchJob(order_id=i) for i in ids)
    return shop, riders, ids


@pytest.fixture
def queue(dispatch_sessions):
    return dispatch_sessions


@pytest.fixture
async def client(queue):
    def db_session():
        with queue() as db:
            yield db

    app.dependency_overrides[get_session] = db_session
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as http:
            yield http
    finally:
        app.dependency_overrides.pop(get_session)


def headers(uid, role=Role.RIDER):
    return {"Authorization": "Bearer " + issue_token(uid, role, get_settings())}


def pending(queue):
    with queue() as db:
        return db.scalars(select(Offer).where(Offer.status == "PENDING")).one()


def make_due(queue, order_id, *, expired=False):
    with queue.begin() as db:
        now = db.scalar(select(func.clock_timestamp()))
        job = db.scalar(select(DispatchJob).where(DispatchJob.order_id == order_id))
        job.available_at = now
        if expired:
            offer = db.scalar(select(Offer).where(Offer.order_id == order_id, Offer.status == "PENDING"))
            offer.offered_at = now - timedelta(seconds=31)
            offer.expires_at = now - timedelta(seconds=1)


def together(queue, *calls):
    # Start each contender with a separate physical connection before any writes.
    gate = Barrier(len(calls), timeout=8)
    connections = set()

    def wait(session, transaction, connection):
        connections.add(connection.connection.driver_connection.info.backend_pid)
        gate.wait()

    event.listen(queue, "after_begin", wait)
    try:
        with ThreadPoolExecutor(max_workers=len(calls)) as pool:
            futures = [pool.submit(call) for call in calls]
            results = [f.result() for f in futures]
        assert len(connections) == len(calls)
        return results
    finally:
        event.remove(queue, "after_begin", wait)


def test_nearest_online_active_and_ties(queue):
    _, riders, _ = seed(queue, [(0, 0), (0, .001), (0, .002), (0, .01), (0, .01), (0, .02)])
    with queue.begin() as db:
        db.get(RiderLocation, riders[0]).received_at = func.now() - timedelta(seconds=60)
        db.get(Rider, riders[1]).is_active = False
        db.get(User, riders[2]).is_active = False
    assert run_once(queue, 5)
    offer = pending(queue)
    assert offer.rider_id == min(riders[3:5])
    assert offer.expires_at - offer.offered_at == timedelta(seconds=30)
    assert not run_once(queue, 5)


def test_radius_dateline_and_retry(queue):
    _, riders, ids = seed(queue, [(60, -179.99)], pickup=(60, 179.99))
    assert run_once(queue, 1)
    with queue() as db:
        job = db.scalars(select(DispatchJob)).one()
        assert job.state == "RETRY" and job.available_at > db.scalar(select(func.now()))
        assert not db.scalar(select(Offer.id))
    make_due(queue, ids[0])
    assert run_once(queue, 1.2)
    assert pending(queue).rider_id == riders[0]


def test_parallel_workers_single_job_and_lost_lease(queue):
    seed(queue, [(0, 0), (0, .001)])
    claims = together(queue, lambda: claim_one(queue), lambda: claim_one(queue))
    assert claims.count(None) == 1
    abandoned = next(c for c in claims if c)
    with queue.begin() as db:
        db.scalars(select(DispatchJob)).one().lease_until = func.now() - timedelta(seconds=1)
    replacement = claim_one(queue)
    assert replacement.token != abandoned.token
    assert not process(queue, abandoned, 5)
    assert sorted(together(queue, lambda: process(queue, replacement, 5),
                           lambda: process(queue, replacement, 5))) == [False, True]
    assert pending(queue).order_id == replacement.order_id


def test_backoff_saturates_and_recovers(queue):
    _, (rider,), (order,) = seed(queue, [(1, 1)])
    for attempt in (1, 2, 3, 4, 4):
        make_due(queue, order)
        assert run_once(queue, 5)
        with queue() as db:
            job = db.scalars(select(DispatchJob)).one()
            assert job.state == "RETRY" and job.attempts == attempt
            assert job.lease_token is job.lease_until is None
    with queue.begin() as db:
        row = db.get(RiderLocation, rider)
        row.lat = row.lng = 0
        row.received_at = func.clock_timestamp()
    make_due(queue, order)
    assert run_once(queue, 5)
    assert pending(queue).rider_id == rider


def test_claim_cannot_revive_cancelled_order(queue):
    shop, _, (order_id,) = seed(queue, [(0, 0)])
    claim = claim_one(queue)
    with queue.begin() as db:
        order = db.get(Order, order_id, with_for_update=True)
        transition(db, order, "CANCELLED", db.get(User, shop))
    assert not process(queue, claim, 5)
    with queue() as db:
        assert db.scalars(select(DispatchJob.state)).one() == "CANCELLED"
        assert not db.scalar(select(Offer.id))


def test_interruption_mid_reservation(queue):
    seed(queue, [(0, 0)])
    claim = claim_one(queue)

    def interrupt(*args):
        raise InterruptedError()

    event.listen(Offer, "after_insert", interrupt)
    try:
        with pytest.raises(InterruptedError):
            process(queue, claim, 5)
    finally:
        event.remove(Offer, "after_insert", interrupt)
    with queue.begin() as db:
        assert not db.scalar(select(Offer.id))
        assert not db.scalar(select(RiderSlot.reserved_offer_id))
        job = db.scalars(select(DispatchJob)).one()
        assert job.state == "CLAIMED"
        job.lease_until = func.now() - timedelta(seconds=1)
    assert run_once(queue, 5)
    assert pending(queue).order_id == claim.order_id


def test_parallel_capacity_and_overflow(queue):
    _, riders, _ = seed(queue, [(0, 0)], orders=4, capacity=2)
    claims = together(queue, *[lambda: claim_one(queue) for _ in range(4)])
    assert len({c.order_id for c in claims}) == 4
    assert all(together(queue, *[lambda c=c: process(queue, c, 5) for c in claims]))
    with queue.begin() as db:
        offers = db.scalars(select(Offer)).all()
        assert len(offers) == 2 and {o.slot_number for o in offers} == {1, 2}
        assert accept(db, riders[0], offers[0].id)
        overflow = db.scalars(select(DispatchJob).where(DispatchJob.state == "RETRY")).all()
        assert len(overflow) == 2
        overflow[0].available_at = func.now()
    assert run_once(queue, 5)
    with queue() as db:
        slots = db.scalars(select(RiderSlot)).all()
        assert sum(bool(s.assignment_id) for s in slots) == 1
        assert sum(bool(s.reserved_offer_id) for s in slots) == 1
        assert len(db.scalars(select(Offer)).all()) == 2


@pytest.mark.parametrize("microseconds", [-1, 0, 1])
def test_acceptance_deadline(queue, microseconds):
    _, riders, _ = seed(queue, [(0, 0)])
    run_once(queue, 5)
    offer = pending(queue)
    with queue.begin() as db:
        # Use PostgreSQL's fixed transaction time for an exact boundary without sleeps.
        now = db.scalar(select(func.transaction_timestamp()))
        row = db.get(Offer, offer.id)
        row.expires_at = now - timedelta(microseconds=microseconds)
        row.offered_at = row.expires_at - timedelta(seconds=30)
        db.flush()
        result = accept(db, riders[0], offer.id, clock=func.transaction_timestamp)
    with queue() as db:
        assert bool(result) == (microseconds < 0)
        assert db.get(Offer, offer.id).status == ("ACCEPTED" if result else "EXPIRED")
        slot = db.get(RiderSlot, (riders[0], 1))
        assert slot.assignment_id == result and slot.reserved_offer_id is None
        assert db.scalars(select(DispatchJob)).one().state == ("COMPLETED" if result else "QUEUED")


def test_parallel_acceptance_idempotent(queue):
    _, riders, _ = seed(queue, [(0, 0)])
    run_once(queue, 5)
    offer = pending(queue)

    def take():
        with queue.begin() as db:
            return accept(db, riders[0], offer.id)

    left, right = together(queue, take, take)
    assert left and left == right
    with queue() as db:
        assert db.scalars(select(Assignment.id)).one() == left


@pytest.mark.anyio
async def test_offer_contract_ownership_and_delivery(client, queue):
    shop, (rider, other), (order,) = seed(queue, [(0, 0), (0, .01)])
    run_once(queue, 5)
    offer = pending(queue)
    path = f"/api/riders/{rider}/offers"
    take = f"{path}/{offer.id}/accept"
    auth = headers(rider)
    spec = app.openapi()["paths"]
    for template, method in [("/api/riders/{id}/offers", "get"),
                             ("/api/riders/{id}/offers/{offerId}/accept", "post")]:
        op = spec[template][method]
        assert op["security"] == [{"HTTPBearer": []}]
        assert op["responses"]["404"]["content"]["application/json"]["schema"]["$ref"].endswith("/ErrorResponse")
    for method, url in [(client.get, path), (client.post, take)]:
        assert (await method(url)).status_code == 401
        assert (await method(url, headers=headers(shop, Role.RESTAURANT))).status_code == 403
        assert (await method(url, headers=headers(other))).status_code == 404
    assert (await client.get(path, headers=auth)).json() == {
        "offers": [{"offer_id": str(offer.id), "order_id": str(order)}]}
    other_path = f"/api/riders/{other}/offers"
    assert (await client.get(other_path, headers=headers(other))).json() == {"offers": []}
    assert (await client.post(f"{other_path}/{offer.id}/accept", headers=headers(other))).status_code == 404
    first = (await client.post(take, headers=auth)).raise_for_status().json()
    assert first["order_id"] == str(order) and first["offer_id"] == str(offer.id)
    assert (await client.post(take, headers=auth)).json() == first
    assert (await client.get(path, headers=auth)).json() == {"offers": []}
    for status in ("PICKED_UP", "DELIVERED"):
        result = await client.post(f"/api/orders/{order}/status", headers=auth, json={"status": status})
        assert result.raise_for_status().json()["status"] == status
    with queue() as db:
        assert db.get(RiderSlot, (rider, 1)).assignment_id is None
        assert db.scalars(select(Assignment.released_at)).one() is not None


@pytest.mark.anyio
async def test_http_late_release_and_next_rider(client, queue):
    _, (first, second), (order,) = seed(queue, [(0, 0), (0, .01)])
    run_once(queue, 5)
    old = pending(queue)
    make_due(queue, order, expired=True)
    path = f"/api/riders/{first}/offers"
    assert (await client.get(path, headers=headers(first))).json() == {"offers": []}
    take = f"{path}/{old.id}/accept"
    late = await client.post(take, headers=headers(first))
    assert late.status_code == 409 and late.json()["error"]["code"] == "OFFER_EXPIRED"
    with queue() as db:
        assert db.get(Offer, old.id).status == "EXPIRED"
        assert db.get(RiderSlot, (first, 1)).reserved_offer_id is None
        assert db.scalars(select(DispatchJob.state)).one() == "QUEUED"
    assert run_once(queue, 5)
    assert pending(queue).rider_id == second
    assert (await client.post(take, headers=headers(first))).status_code == 409


def try_accept(queue, offer):
    try:
        with queue.begin() as db:
            return accept(db, offer.rider_id, offer.id)
    except APIError as exc:
        assert exc.status == 409
        return None


@pytest.mark.parametrize("expired", [False, True])
def test_accept_versus_expiry_worker(queue, expired):
    _, riders, (order,) = seed(queue, [(0, 0), (0, .01)])
    run_once(queue, 5)
    first = pending(queue)
    make_due(queue, order, expired=expired)
    claim = claim_one(queue)
    accepted, _ = together(queue, lambda: try_accept(queue, first),
                           lambda: process(queue, claim, 5))
    assert bool(accepted) != expired
    with queue() as db:
        assert db.get(Offer, first.id).status == ("EXPIRED" if expired else "ACCEPTED")
        assert db.get(RiderSlot, (riders[0], 1)).reserved_offer_id is None
    if expired:
        assert run_once(queue, 5)
        second = pending(queue)
        assert second.rider_id == riders[1]
        stale, current = together(queue, lambda: try_accept(queue, first),
                                  lambda: try_accept(queue, second))
        assert stale is None and current
    with queue() as db:
        assert db.scalars(select(Assignment.order_id)).one() == order


def test_worker_expires_and_reassigns(queue):
    _, riders, (order,) = seed(queue, [(0, 0), (0, .01), (0, .02)])
    for rider in riders:
        assert run_once(queue, 5)
        assert pending(queue).rider_id == rider
        make_due(queue, order, expired=True)
        assert run_once(queue, 5)
        with queue() as db:
            assert db.get(RiderSlot, (rider, 1)).reserved_offer_id is None
            assert not db.scalar(select(Offer.id).where(Offer.status == "PENDING"))


def test_accept_versus_cancel(queue):
    shop, (rider,), (order_id,) = seed(queue, [(0, 0)])
    run_once(queue, 5)
    offer = pending(queue)

    def cancel():
        with queue.begin() as db:
            order = db.get(Order, order_id, with_for_update=True)
            transition(db, order, "CANCELLED", db.get(User, shop))

    result, _ = together(queue, lambda: try_accept(queue, offer), cancel)
    assert try_accept(queue, offer) is None
    with queue() as db:
        assert db.get(Order, order_id).status == "CANCELLED"
        assert db.scalars(select(DispatchJob.state)).one() == "CANCELLED"
        slot = db.get(RiderSlot, (rider, 1))
        assert slot.reserved_offer_id is slot.assignment_id is None
        assignment = db.scalar(select(Assignment))
        if result:
            assert assignment.id == result and assignment.released_at is not None
        else:
            assert assignment is None and db.get(Offer, offer.id).status == "CANCELLED"


def test_bounded_dispatch_smoke(queue):
    seed(queue, [(0, n * .001) for n in range(4)], orders=12, capacity=2)
    start = perf_counter()
    # Twelve worker iterations including claim and processing commits.
    with ThreadPoolExecutor(max_workers=2) as pool:
        assert all(pool.map(lambda _: run_once(queue, 5), range(12)))
    elapsed = perf_counter() - start
    with queue() as db:
        offers = db.scalars(select(Offer)).all()
        assert len(offers) == len({o.order_id for o in offers}) == 8
        assert len({(o.rider_id, o.slot_number) for o in offers}) == 8
        assert len(db.scalars(select(DispatchJob).where(DispatchJob.state == "RETRY")).all()) == 4
    with ThreadPoolExecutor(max_workers=2) as pool:
        assignments = list(pool.map(lambda o: try_accept(queue, o), offers))
    assert None not in assignments and len(set(assignments)) == 8
    with queue() as db:
        assert len(db.scalars(select(Assignment)).all()) == 8
        assert not db.scalar(select(RiderSlot.reserved_offer_id))
        for rider in db.scalars(select(Rider.id)):
            assert len(db.scalars(select(Assignment).where(Assignment.rider_id == rider)).all()) == 2
    print(f"Dispatch smoke: 12 jobs, 2 workers, 8 reserved, 4 retry in {elapsed:.3f}s, "
          "then 8 accepted")


def test_health_from_idle_and_completed_work(queue, tmp_path, monkeypatch):
    path = tmp_path / "heartbeat"
    monkeypatch.setenv("DISPATCH_HEARTBEAT_PATH", str(path))
    assert health.heartbeat_path() == path
    assert not health.healthy(path)
    assert not worker.poll(queue, 5, path)
    assert health.healthy(path)
    previous = int(path.read_text())
    seed(queue, [(0, 0)])
    assert worker.poll(queue, 5, path)
    assert health.healthy(path) and int(path.read_text()) > previous


def test_health_deadline_and_malformed_stamp(tmp_path, monkeypatch):
    path = tmp_path / "heartbeat"
    monkeypatch.delenv("DISPATCH_HEARTBEAT_PATH", raising=False)
    assert not health.healthy(health.heartbeat_path())
    path.write_text("invalid")
    assert not health.healthy(path)
    path.write_text("42")
    for age, expected in [(-1, False), (0, True), (health.MAX_AGE_NS - 1, True),
                          (health.MAX_AGE_NS, False)]:
        monkeypatch.setattr(health, "monotonic_ns", lambda: 42 + age)
        assert health.healthy(path) is expected


def test_failed_poll_does_not_refresh_heartbeat(queue, tmp_path):
    path = tmp_path / "heartbeat"
    path.write_text("123")
    seed(queue, [(0, 0)])

    def fail(*args):
        raise InterruptedError()

    event.listen(Offer, "after_insert", fail)
    try:
        with pytest.raises(InterruptedError):
            worker.poll(queue, 5, path)
    finally:
        event.remove(Offer, "after_insert", fail)
    assert path.read_text() == "123"


def test_rider_moves_out_of_radius_after_ranking(queue):
    _, (rider,), _ = seed(queue, [(0, 0)])
    moved = []

    def move_after_selection(session, row):
        if isinstance(row, RiderSlot) and not moved:
            with queue.begin() as other:
                assert other.connection().connection.driver_connection.info.backend_pid != (
                    session.connection().connection.driver_connection.info.backend_pid)
                other.get(RiderLocation, rider).lat = 2
            moved.append(True)

    event.listen(queue, "loaded_as_persistent", move_after_selection)
    try:
        assert run_once(queue, 5)
    finally:
        event.remove(queue, "loaded_as_persistent", move_after_selection)
    assert moved
    with queue() as db:
        assert db.scalar(select(DispatchJob.state)) == "RETRY"
        assert not db.scalar(select(Offer.id))
        assert not db.get(RiderSlot, (rider, 1)).reserved_offer_id


def test_claim_and_processing_bound_waits(queue):
    seed(queue, [(0, 0)])
    settings = []

    def capture(session):
        settings.append(session.execute(select(
            func.current_setting("lock_timeout"),
            func.current_setting("statement_timeout"),
            func.current_setting("transaction_isolation"),
        )).one())

    event.listen(queue, "before_commit", capture)
    try:
        assert run_once(queue, 5)
    finally:
        event.remove(queue, "before_commit", capture)
    assert settings == [("2s", "5s", "read committed")] * 2


def test_locked_job_and_slot_skipped_then_recovered(queue):
    _, (rider,), (order,) = seed(queue, [(0, 0)])
    with queue.begin() as blocker:
        blocker.scalar(select(DispatchJob).with_for_update())
        assert claim_one(queue) is None
    with queue.begin() as blocker:
        blocker.get(RiderSlot, (rider, 1), with_for_update=True)
        assert run_once(queue, 5)
    with queue() as db:
        assert db.scalar(select(DispatchJob.state)) == "RETRY"
    make_due(queue, order)
    assert run_once(queue, 5)
    assert pending(queue).rider_id == rider


def test_accept_rollback_and_replay(queue):
    _, (rider,), _ = seed(queue, [(0, 0)])
    assert run_once(queue, 5)
    offer = pending(queue)

    def interrupt(*args):
        raise InterruptedError()

    event.listen(Assignment, "after_insert", interrupt)
    try:
        with pytest.raises(InterruptedError):
            try_accept(queue, offer)
    finally:
        event.remove(Assignment, "after_insert", interrupt)
    with queue() as db:
        assert db.scalar(select(DispatchJob.state)) == "WAITING_OFFER"
        assert db.get(RiderSlot, (rider, 1)).reserved_offer_id == offer.id
        assert db.get(Offer, offer.id).status == "PENDING"
        assert db.scalar(select(Assignment.id)) is None
    assert try_accept(queue, offer)


@pytest.mark.parametrize("iteration", range(3))
def test_three_way_expiry_cancellation_and_late_accept(queue, iteration):
    shop, (rider,), (order_id,) = seed(queue, [(0, 0)])
    assert run_once(queue, 5)
    offer = pending(queue)
    make_due(queue, order_id, expired=True)
    claim = claim_one(queue)

    def cancel():
        with queue.begin() as db:
            order = db.get(Order, order_id, with_for_update=True)
            transition(db, order, "CANCELLED", db.get(User, shop))

    result, _, _ = together(queue, lambda: try_accept(queue, offer), cancel,
                            lambda: process(queue, claim, 5))
    assert result is None
    assert not process(queue, claim, 5)
    with queue() as db:
        assert db.get(Order, order_id).status == "CANCELLED"
        assert db.scalar(select(DispatchJob.state)) == "CANCELLED"
        assert db.get(Offer, offer.id).status in {"CANCELLED", "EXPIRED"}
        slot = db.get(RiderSlot, (rider, 1))
        assert slot.assignment_id is slot.reserved_offer_id is None
        assert db.scalar(select(Assignment.id)) is None


def test_overflow_recovers_after_delivery_and_stale_replay(queue):
    _, (rider,), ids = seed(queue, [(0, 0)], orders=2)
    assert run_once(queue, 5)
    offer = pending(queue)
    assigned = try_accept(queue, offer)
    assert assigned
    assert run_once(queue, 5)
    other = next(i for i in ids if i != offer.order_id)
    for status in ("PICKED_UP", "DELIVERED"):
        with queue.begin() as db:
            order = db.get(Order, offer.order_id, with_for_update=True)
            transition(db, order, status, db.get(User, rider))
    make_due(queue, other)
    assert run_once(queue, 5)
    replacement = pending(queue)
    assert replacement.order_id == other
    assert try_accept(queue, offer) == assigned
    with queue() as db:
        assert db.get(RiderSlot, (rider, 1)).reserved_offer_id == replacement.id
        assert db.get(Assignment, assigned).released_at is not None
    second = try_accept(queue, replacement)
    assert second and second != assigned
