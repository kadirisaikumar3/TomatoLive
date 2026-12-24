"""Concurrent requests need independent commits visible across PostgreSQL sessions."""
import asyncio
import hmac
import json
import secrets
import time
from contextlib import asynccontextmanager
from datetime import timedelta
from itertools import product
from threading import Barrier
from uuid import UUID, uuid4

import pytest
from httpx import ASGITransport, AsyncClient
from pydantic import SecretStr
from sqlalchemy import event, func, select
from sqlalchemy.exc import SQLAlchemyError

from app.core.config import get_settings
from app.core.db import get_session
from app.core.errors import APIError, ErrorResponse
from app.main import app
from app.models import (
    Assignment, DispatchJob, IdempotencyRecord, Offer, Order, OrderEvent, Payment,
    PaymentEvent, RiderLocation, RiderSlot,
)
from app.modules.auth.admin import provision_admin
from app.modules.auth.models import Role
from app.modules.auth.security import issue_token
from app.modules.dispatch.worker import run_once
from app.modules.orders.lifecycle import check_transition
from app.modules.riders.models import online_locations

pytestmark = pytest.mark.anyio
SECRET = secrets.token_hex(32)


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture
async def api(sessions):
    async with workflow_client(sessions) as client:
        yield client


@asynccontextmanager
async def workflow_client(sessions):
    def scoped_session():
        with sessions() as session:
            yield session

    settings = get_settings().model_copy(update={
        "enable_eval_endpoints": True, "payment_webhook_secret": SecretStr(SECRET),
    })
    app.dependency_overrides[get_settings] = lambda: settings
    app.dependency_overrides[get_session] = scoped_session
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            actors = (await client.post("/api/eval/actors", json={
                "customers": 2, "restaurants": 2, "riders": 2, "rider_capacity": 2,
                "near": {"lat": 12, "lng": 77},
            })).raise_for_status().json()
            yield Workflow(client, actors)
    finally:
        app.dependency_overrides.clear()


class Workflow:
    def __init__(self, client, actors):
        self.client = client
        self.customer, self.other = actors["customers"]
        self.shop, self.other_shop = actors["restaurants"]
        self.rider, self.other_rider = actors["riders"]
        self.body = {"restaurant_id": self.shop["id"], "delivery_location": {"lng": 77, "lat": 12}}
        self.location = "/api/riders/" + self.rider["id"] + "/location"

    def create(self, key="key", actor=None, **changes):
        headers = auth(actor or self.customer)
        if key is not None:
            headers["Idempotency-Key"] = key
        return self.client.post("/api/orders", headers=headers, json=self.body | changes)

    async def place(self):
        self.id = (await self.create()).raise_for_status().json()["id"]
        self.path = "/api/orders/" + self.id

    def change(self, status, actor=None):
        return self.client.post(self.path + "/status", json={"status": status},
                                headers=auth(actor or self.shop))

    def pay(self, event_id="a", amount=100, offset=0, bad=False, signature=None, order=None):
        raw = json.dumps({"id": event_id, "type": "payment.succeeded",
                          "data": {"order_id": order or self.id, "amount": amount}}, indent=2).encode()
        stamp = str(int(time.time()) + offset)
        digest = hmac.digest(SECRET.encode(), stamp.encode() + b"." + raw, "sha256").hex()
        return self.client.post("/api/payments/webhook", content=raw + (b" " if bad else b""),
                                headers={"X-Signature": signature or f"t={stamp},v1={digest}",
                                         "Content-Type": "application/json"})

    async def accept(self):
        await self.place()
        assert (await self.pay(self.id)).status_code == 200
        assert (await self.change("ACCEPTED")).status_code == 200

    def ping(self, actor=None, **changes):
        return self.client.post(self.location, headers=auth(actor or self.rider),
                                json={"lat": 12, "lng": 77} | changes)


def auth(actor):
    return {"Authorization": "Bearer " + actor["token"]}


async def race(sessions, first, second):
    # Hold both independent transactions open before either request can proceed.
    barrier = Barrier(2, timeout=5)

    def wait(session, transaction, connection):
        barrier.wait()

    event.listen(sessions, "after_begin", wait)
    try:
        return await asyncio.gather(first, second)
    finally:
        event.remove(sessions, "after_begin", wait)


def test_complete_role_transition_matrix():
    states = ["PLACED", "ACCEPTED", "READY", "PICKED_UP", "DELIVERED", "CANCELLED"]
    allowed = {
        ("PLACED", "ACCEPTED", Role.RESTAURANT),
        ("ACCEPTED", "READY", Role.RESTAURANT),
        ("READY", "PICKED_UP", Role.RIDER),
        ("PICKED_UP", "DELIVERED", Role.RIDER),
    }
    for state in ("PLACED", "ACCEPTED", "READY"):
        for role in (Role.RESTAURANT, Role.ADMIN):
            allowed.add((state, "CANCELLED", role))
    for state in ("PLACED", "ACCEPTED"):
        allowed.add((state, "CANCELLED", Role.CUSTOMER))
    for case in product(states, states, Role):
        if case in allowed:
            check_transition(*case)
        else:
            with pytest.raises(APIError) as error:
                check_transition(*case)
            assert error.value.status in (403, 409)


async def test_exact_quote_and_ambiguous_json(api):
    headers = auth(api.customer) | {"Idempotency-Key": "exact", "Content-Type": "application/json"}
    original = await api.create("exact", total=100)
    assert original.status_code == 201
    for fields in ('"total":100.000000000000001', '"total":90,"total":100'):
        raw = json.dumps(api.body)[:-1] + "," + fields + "}"
        response = await api.client.post("/api/orders", headers=headers, content=raw)
        assert response.status_code == 422
        error = ErrorResponse.model_validate_json(response.content).error
        assert str(error.request_id) == response.headers["X-Request-ID"]
    assert (await api.create("exact", total=100.0)).json() == original.json()


def test_workflow_openapi():
    spec = app.openapi()
    paths = spec["paths"]
    for path, method in (("/api/orders", "post"), ("/api/orders/{id}", "get"),
                         ("/api/orders/{id}/status", "post"), ("/api/riders/{id}/location", "post")):
        op = paths[path][method]
        assert op["security"] == [{"HTTPBearer": []}]
        for code in ("401", "403", "404", "422", "503"):
            response = op["responses"][code]
            assert response["content"]["application/json"]["schema"]["$ref"].endswith("/ErrorResponse")
            assert response["headers"]["X-Request-ID"]["required"]
    create = paths["/api/orders"]["post"]
    assert create["requestBody"]["required"]
    assert create["requestBody"]["content"]["application/json"]["schema"]["$ref"].endswith("/CreateOrder")
    assert set(spec["components"]["schemas"]["OrderView"]["required"]) == {"id", "status", "total"}
    hook = paths["/api/payments/webhook"]["post"]
    assert not hook.get("security")
    for operation, header in ((create, "Idempotency-Key"), (hook, "X-Signature")):
        assert any(p["name"] == header and p["in"] == "header" and p["required"]
                   for p in operation["parameters"])
    schema = hook["requestBody"]["content"]["application/json"]["schema"]
    assert set(schema["required"]) == {"id", "type", "data"}
    assert schema["properties"]["type"]["const"] == "payment.succeeded"
    assert set(schema["properties"]["data"]["required"]) == {"order_id", "amount"}


async def test_order_access_and_price(api):
    assert (await api.create(None)).status_code == 422
    headers = list(auth(api.customer).items()) + [("Idempotency-Key", "a"), ("Idempotency-Key", "b")]
    assert (await api.client.post("/api/orders", headers=headers, json=api.body)).status_code == 422
    assert (await api.create(actor=api.shop)).status_code == 403
    assert (await api.create(total="0.01")).status_code == 422
    assert (await api.create(quantity=True)).status_code == 422
    result = await api.create(quantity=2, total=200)
    assert result.status_code == 201
    view = result.json()
    assert view == {"id": view["id"], "status": "PLACED", "total": "200.00"}
    assert (await api.create(total="200.00", quantity=2)).json() == view
    assert (await api.create(actor=api.other)).json()["id"] != view["id"]
    path = "/api/orders/" + view["id"]
    for actor in (api.customer, api.shop):
        assert (await api.client.get(path, headers=auth(actor))).json() == view
    for actor in (api.other, api.other_shop, api.rider):
        assert (await api.client.get(path, headers=auth(actor))).status_code == 404
    assert (await api.client.get(path)).status_code == 401


@pytest.mark.parametrize("quantity", [1, 2])
async def test_concurrent_orders(api, sessions, quantity):
    responses = await race(sessions, api.create(), api.create(quantity=quantity))
    if quantity == 1:
        assert [r.status_code for r in responses] == [201, 201]
        assert responses[0].json() == responses[1].json()
    else:
        assert sorted(r.status_code for r in responses) == [201, 409]
    with sessions() as db:
        owner = UUID(api.customer["id"])
        for model in (Order, IdempotencyRecord):
            assert db.scalar(select(func.count()).select_from(model).where(model.customer_id == owner)) == 1


async def test_evaluation_to_dispatch_and_cancellation(dispatch_sessions):
    async with workflow_client(dispatch_sessions) as api:
        await api.accept()
        assert (await api.change("READY")).status_code == 200
        with dispatch_sessions() as db:
            assert db.scalar(select(DispatchJob.state)) == "QUEUED"
            assert db.scalar(select(Offer.id)) is None
        assert run_once(dispatch_sessions, 5)
        with dispatch_sessions() as db:
            offer = db.scalars(select(Offer)).one()
        rider = next(r for r in (api.rider, api.other_rider) if r["id"] == str(offer.rider_id))
        path = f"/api/riders/{offer.rider_id}/offers"
        response = await api.client.get(path, headers=auth(rider))
        assert response.headers["cache-control"] == "no-store"
        assert response.json() == {"offers": [{"offer_id": str(offer.id), "order_id": api.id}]}
        take = f"{path}/{offer.id}/accept"
        first, second = await race(dispatch_sessions, api.client.post(take, headers=auth(rider)),
                                   api.client.post(take, headers=auth(rider)))
        assert first.status_code == second.status_code == 200
        assert first.json() == second.json()
        assert (await api.change("CANCELLED")).status_code == 200
        assert (await api.client.post(take, headers=auth(rider))).status_code == 409
        with dispatch_sessions() as db:
            assert db.scalars(select(Assignment.released_at)).one() is not None
            assert db.get(RiderSlot, (offer.rider_id, offer.slot_number)).assignment_id is None
            assert db.scalar(select(Payment.status)) == "REFUND_PENDING"


async def test_payment_gate_and_ownership(api):
    await api.place()
    assert (await api.change("ACCEPTED")).json()["error"]["code"] == "PAYMENT_REQUIRED"
    assert (await api.change("READY")).status_code == 409
    assert (await api.change("ACCEPTED", api.other_shop)).status_code == 404
    assert (await api.change("CANCELLED", api.other)).status_code == 404
    assert (await api.change("ACCEPTED", api.customer)).status_code == 403
    assert (await api.change("PICKED_UP", api.rider)).status_code == 404
    assert (await api.change("CANCELLED", api.customer)).status_code == 200
    assert (await api.pay("cancelled")).status_code == 409
    assert (await api.change("ACCEPTED")).status_code == 409


async def test_signature_and_replay(api):
    await api.place()
    for invalid in ({"bad": True}, {"offset": -301}, {"offset": 3600}, {"signature": "invalid"}):
        assert (await api.pay(**invalid)).status_code == 403
    assert (await api.pay(order=str(uuid4()))).status_code == 404
    assert (await api.pay(amount=99)).status_code == 409
    assert (await api.pay()).json()["error"]["code"] == "EVENT_CONFLICT"
    assert (await api.pay("paid")).status_code == 200
    assert (await api.pay("paid")).json()["error"]["code"] == "EVENT_REPLAY"
    assert (await api.pay("another")).status_code == 409
    assert (await api.change("ACCEPTED")).status_code == 200
    assert (await api.create()).json()["status"] == "PLACED"


@pytest.mark.parametrize("same", [True, False])
async def test_concurrent_payments(api, sessions, same):
    await api.place()
    results = await race(sessions, api.pay(api.id), api.pay(api.id if same else "other"))
    assert sorted(r.status_code for r in results) == [200, 409]
    with sessions() as db:
        order_id = UUID(api.id)
        assert db.scalars(select(Payment).where(Payment.order_id == order_id)).one().status == "SUCCEEDED"
        events = db.scalars(select(PaymentEvent).where(PaymentEvent.order_id == order_id)).all()
        assert len(events) == (1 if same else 2)
        assert sum(e.outcome == "APPLIED" for e in events) == 1


async def test_payment_cancellation_race(api, sessions):
    await api.place()
    payment, cancel = await race(sessions, api.pay(api.id), api.change("CANCELLED", api.customer))
    assert cancel.status_code == 200 and payment.status_code in (200, 409)
    with sessions() as db:
        assert db.get(Order, UUID(api.id)).status == "CANCELLED"
        row = db.scalar(select(Payment).where(Payment.order_id == UUID(api.id)))
        if payment.status_code == 200:
            assert row.status == "REFUND_PENDING"
        else:
            assert row is None


async def test_ready_race_and_cancel(api, sessions):
    await api.accept()
    results = await race(sessions, api.change("READY"), api.change("READY"))
    assert sorted(r.status_code for r in results) == [200, 409]
    assert (await api.change("CANCELLED", api.customer)).status_code == 409
    assert (await api.change("CANCELLED")).status_code == 200
    with sessions() as db:
        jobs = select(DispatchJob).where(DispatchJob.order_id == UUID(api.id))
        assert db.scalars(jobs).one().state == "CANCELLED"


async def test_ready_transaction_rollback(api, sessions):
    await api.accept()

    def fail(mapper, connection, target):
        raise SQLAlchemyError("test failure")

    event.listen(DispatchJob, "after_insert", fail)
    try:
        assert (await api.change("READY")).status_code == 503
    finally:
        event.remove(DispatchJob, "after_insert", fail)
    with sessions() as db:
        assert db.get(Order, UUID(api.id)).status == "ACCEPTED"
        assert not db.scalar(select(DispatchJob).where(DispatchJob.order_id == UUID(api.id)))
        assert not db.get(OrderEvent, (UUID(api.id), 3))
    assert (await api.change("READY")).status_code == 200


@pytest.mark.parametrize("cancel", [False, True])
async def test_assignment_release(api, sessions, cancel):
    await api.accept()
    assert (await api.change("READY")).status_code == 200
    rider, order = UUID(api.rider["id"]), UUID(api.id)
    with sessions.begin() as db:
        slot = db.get(RiderSlot, (rider, 1))
        offer = Offer(order_id=order, rider_id=rider, slot_number=1, status="ACCEPTED",
                      expires_at=func.now() + timedelta(seconds=30))
        db.add(offer)
        db.flush()
        assignment = Assignment(order_id=order, rider_id=rider, slot_number=1, offer_id=offer.id)
        db.add(assignment)
        db.flush()
        slot.assignment_id = assignment.id
    assert (await api.change("PICKED_UP", api.other_rider)).status_code == 404
    assert (await api.change("PICKED_UP")).status_code == 403
    if cancel:
        assert (await api.change("CANCELLED")).status_code == 200
    else:
        assert (await api.change("PICKED_UP", api.rider)).status_code == 200
        assert (await api.change("CANCELLED")).status_code == 409
        assert (await api.change("DELIVERED", api.rider)).status_code == 200
    with sessions() as db:
        assert db.get(RiderSlot, (rider, 1)).assignment_id is None
        assert db.scalar(select(Assignment.released_at).where(Assignment.order_id == order))
        assert db.get(Order, order).status == ("CANCELLED" if cancel else "DELIVERED")


async def test_admin_can_cancel_reservation_but_not_pick_up(api, sessions):
    await api.accept()
    assert (await api.change("READY")).status_code == 200
    rider, order = UUID(api.rider["id"]), UUID(api.id)
    with sessions.begin() as db:
        admin = {"token": issue_token(provision_admin(db).id, Role.ADMIN, get_settings())}
        offer = Offer(order_id=order, rider_id=rider, slot_number=1, status="PENDING",
                      expires_at=func.now() + timedelta(seconds=30))
        db.add(offer)
        db.flush()
        db.get(RiderSlot, (rider, 1)).reserved_offer_id = offer.id
    assert (await api.change("PICKED_UP", admin)).status_code == 403
    assert (await api.change("CANCELLED", admin)).status_code == 200
    with sessions() as db:
        assert db.get(RiderSlot, (rider, 1)).reserved_offer_id is None
        assert db.scalar(select(Offer.status).where(Offer.order_id == order)) == "CANCELLED"
        assert db.scalar(select(Payment.status).where(Payment.order_id == order)) == "REFUND_PENDING"


async def test_webhook_fails_closed(api):
    await api.place()
    settings = get_settings().model_copy(update={"payment_webhook_secret": None})
    app.dependency_overrides[get_settings] = lambda: settings
    assert (await api.pay(api.id)).status_code == 503
    assert (await api.change("ACCEPTED")).status_code == 409


async def test_payment_rollback(api, sessions):
    await api.place()

    def fail(mapper, connection, target):
        raise SQLAlchemyError("test failure")

    event.listen(Payment, "after_insert", fail)
    try:
        assert (await api.pay(api.id)).status_code == 503
    finally:
        event.remove(Payment, "after_insert", fail)
    with sessions() as db:
        assert db.get(PaymentEvent, api.id) is None
        assert db.scalar(select(Payment).where(Payment.order_id == UUID(api.id))) is None
    assert (await api.pay(api.id)).status_code == 200


async def test_ping_validation(api, sessions):
    assert (await api.ping(api.other_rider)).status_code == 404
    assert (await api.ping(api.customer)).status_code == 403
    with sessions() as db:
        now = db.scalar(select(func.clock_timestamp()))
    for invalid in ({"lat": -91}, {"lng": 181}, {"lat": True}, {"lng": "77"},
                    {"observed_at": (now - timedelta(minutes=2)).isoformat()},
                    {"observed_at": (now + timedelta(minutes=2)).isoformat()}):
        assert (await api.ping(**invalid)).status_code == 422
    assert (await api.ping()).json()["updated"]
    assert (await api.ping()).json()["updated"]


async def test_ping_race_and_offline(api, sessions):
    rider = UUID(api.rider["id"])
    with sessions() as db:
        now = db.scalar(select(func.clock_timestamp()))
    newer = now.isoformat()
    older = (now - timedelta(seconds=2)).isoformat()
    results = await race(sessions, api.ping(lat=1, observed_at=older), api.ping(lat=2, observed_at=newer))
    assert all(r.status_code == 200 for r in results)
    for timestamp in (older, newer):
        replay = (await api.ping(lat=3, observed_at=timestamp)).json()
        assert not replay["updated"]
        assert replay["received_at"] == results[1].json()["received_at"]
    online = online_locations().where(RiderLocation.rider_id == rider)
    with sessions.begin() as db:
        location = db.scalar(online)
        assert location.lat == 2 and location.version == results[1].json()["version"]
        boundary = location.received_at + timedelta(seconds=60)
        for delta, expected in ((-1, True), (0, False), (1, False)):
            query = online_locations(as_of=boundary + timedelta(microseconds=delta))
            assert (db.scalar(query.where(RiderLocation.rider_id == rider)) is not None) == expected
        location.received_at = func.clock_timestamp() - timedelta(seconds=60)
        db.flush()
        assert db.scalar(online) is None
    assert (await api.ping()).json()["updated"]
    with sessions() as db:
        assert db.scalar(online) is not None
