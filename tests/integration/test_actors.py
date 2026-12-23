from uuid import UUID

import pytest
from fastapi.security import HTTPAuthorizationCredentials
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select
from sqlalchemy.exc import SQLAlchemyError

from app.core.config import get_settings
from app.core.db import get_session
from app.core.errors import ErrorResponse
from app.main import app
from app.models import Restaurant, Rider, RiderLocation, RiderSlot, User
from app.modules.auth.admin import provision_admin
from app.modules.auth.models import Role
from app.modules.auth.security import current_user
from app.modules.evaluation import router

PATH = "/api/eval/actors"
REQUEST = {"riders": 100, "restaurants": 5, "customers": 100,
           "near": {"lat": 12.9716, "lng": 77.5946}, "rider_capacity": 2}


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture
async def client(db):
    settings = get_settings().model_copy(update={"enable_eval_endpoints": True})
    app.dependency_overrides[get_settings] = lambda: settings
    app.dependency_overrides[get_session] = lambda: db
    try:
        async with AsyncClient(transport=ASGITransport(app=app, raise_app_exceptions=False),
                               base_url="http://test") as http:
            yield http
    finally:
        app.dependency_overrides.clear()


def count(db, model):
    return db.scalar(select(func.count()).select_from(model))


@pytest.mark.anyio
@pytest.mark.parametrize("method,path,status,code", [
    ("post", PATH, 404, "NOT_FOUND"),
    ("post", PATH, 422, "VALIDATION_ERROR"),
    ("post", PATH, 503, "DATABASE_UNAVAILABLE"),
    ("get", "/ready", 503, "DATABASE_UNAVAILABLE"),
])
async def test_documented_errors(client, db, monkeypatch, method, path, status, code):
    spec = (await client.get("/openapi.json")).json()
    documented = spec["paths"][path][method]["responses"][str(status)]
    assert documented["content"]["application/json"]["schema"]["$ref"] == (
        "#/components/schemas/ErrorResponse"
    )
    assert documented["headers"]["X-Request-ID"]["required"] is True
    schemas = spec["components"]["schemas"]
    assert schemas["ErrorResponse"]["required"] == ["error"]
    assert schemas["ErrorResponse"]["properties"]["error"]["$ref"] == (
        "#/components/schemas/ErrorDetail"
    )
    assert set(schemas["ErrorDetail"]["required"]) == {"code", "message", "details", "request_id"}

    if status == 404:
        app.dependency_overrides.pop(get_settings)
    if status == 503:
        def unavailable(*args, **kwargs):
            raise SQLAlchemyError("private-marker")

        monkeypatch.setattr(db, "execute", unavailable)
    if method == "post":
        payload = dict(REQUEST, riders=1, restaurants=0, customers=0)
        response = await client.post(path, json={} if status == 422 else payload)
    else:
        response = await client.get(path)
    assert response.status_code == status
    error = ErrorResponse.model_validate_json(response.content).error
    assert error.code == code and error.message
    assert str(error.request_id) == response.headers["X-Request-ID"]
    assert "private-marker" not in response.text
    if status == 422:
        assert error.details["issues"]
    else:
        assert error.details == {}


@pytest.mark.anyio
async def test_official_batch(client, db):
    response = await client.post(PATH, json=REQUEST)
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    result = response.json()
    assert set(result) == {"customers", "restaurants", "riders"}
    ids = set()
    for group, actors in result.items():
        assert len(actors) == REQUEST[group]
        for actor in actors:
            fields = {"id", "token"}
            if group == "riders":
                fields.add("capacity")
                assert actor["capacity"] == 2
            assert set(actor) == fields
            credentials = HTTPAuthorizationCredentials(scheme="Bearer", credentials=actor["token"])
            user = current_user(credentials, db, get_settings())
            assert user.id == UUID(actor["id"]) and user.role == group[:-1]
            ids.add(user.id)
    assert len(ids) == count(db, User) == 205
    assert count(db, Rider) == 100 and count(db, Restaurant) == 5
    slots = db.scalars(select(RiderSlot)).all()
    assert len(slots) == 200
    assert {(s.rider_id, s.slot_number) for s in slots} == {
        (UUID(r["id"]), n) for r in result["riders"] for n in (1, 2)
    }
    assert count(db, RiderLocation) == 100
    for model in (Restaurant, RiderLocation):
        for row in db.scalars(select(model)):
            assert abs(row.lat - 12.9716) < 0.00201 and abs(row.lng - 77.5946) < 0.00201


@pytest.mark.anyio
async def test_zero_counts(client, db):
    response = await client.post(PATH, json=dict(REQUEST, riders=0, customers=0, restaurants=0))
    assert response.json() == {"riders": [], "customers": [], "restaurants": []}
    assert count(db, User) == 0


@pytest.mark.anyio
@pytest.mark.parametrize("invalid", [
    {"rider_capacity": 0}, {"rider_capacity": 11}, {"rider_capacity": True},
    {"riders": -1}, {"restaurants": 501}, {"customers": 501},
    {"near": {"lat": 91, "lng": 0}}, {"near": {"lat": 1, "lng": -181}},
    {"customers": "sensitive-marker"}, {"admins": 1},
])
async def test_bounds(client, db, invalid):
    response = await client.post(PATH, json=REQUEST | invalid)
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "VALIDATION_ERROR"
    assert "sensitive-marker" not in response.text
    assert count(db, User) == 0


@pytest.mark.anyio
async def test_signing_failure_rolls_back(client, db, monkeypatch):
    def fail(*args):
        raise RuntimeError("sensitive-marker")

    monkeypatch.setattr(router, "issue_token", fail)
    response = await client.post(PATH, json=dict(REQUEST, riders=1, customers=1))
    assert response.status_code == 500 and "sensitive-marker" not in response.text
    for model in (User, Restaurant, Rider, RiderSlot, RiderLocation):
        assert count(db, model) == 0


def test_admin_is_operator_only(db):
    admin = provision_admin(db)
    assert admin.role == Role.ADMIN and admin.is_active
    assert not any("admin" in path for path in app.openapi()["paths"])
