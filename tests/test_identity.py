import secrets
from time import time
from unittest.mock import Mock
from uuid import UUID, uuid4

import jwt
import pytest
from fastapi import Depends, FastAPI
from httpx import ASGITransport, AsyncClient
from pydantic import ValidationError

from app.core.config import Settings, get_settings
from app.core.db import get_session
from app.core.errors import install_errors
from app.main import app
from app.modules.auth.models import Role, User
from app.modules.auth.security import current_user, issue_token, require_roles, require_self


@pytest.fixture
def anyio_backend():
    return "asyncio"


def assert_error(response, status):
    assert response.status_code == status
    assert set(response.json()) == {"error"}
    error = response.json()["error"]
    assert set(error) == {"code", "message", "details", "request_id"}
    assert UUID(error["request_id"]) == UUID(response.headers["X-Request-ID"])
    assert isinstance(error["details"], dict) and error["code"] and error["message"]


@pytest.fixture
async def probe():
    api = FastAPI()
    install_errors(api)
    user = User(id=uuid4(), role=Role.RIDER, is_active=True)
    session = Mock()
    session.get.side_effect = lambda model, key: user if key == user.id else None
    api.dependency_overrides[get_session] = lambda: session

    @api.get("/me")
    def me(actor=Depends(current_user)):
        return {"id": actor.id}

    @api.get("/admin")
    def admin(actor=Depends(require_roles(Role.ADMIN))):
        return {"id": actor.id}

    @api.get("/rider/{id}")
    def rider(actor=Depends(require_self(Role.RIDER))):
        return {"id": actor.id}

    @api.get("/fail")
    def fail():
        raise RuntimeError("sensitive-marker")

    async with AsyncClient(transport=ASGITransport(app=api, raise_app_exceptions=False),
                           base_url="http://test") as client:
        yield client, user


@pytest.mark.anyio
@pytest.mark.parametrize("role", list(Role))
async def test_valid_token_and_role(probe, role):
    client, user = probe
    user.role = role
    token = issue_token(user.id, role, get_settings())
    client.headers["Authorization"] = f"Bearer {token}"
    response = await client.get("/me")
    assert response.status_code == 200 and response.json()["id"] == str(user.id)
    admin = await client.get("/admin")
    if role == Role.ADMIN:
        assert admin.status_code == 200
    else:
        assert_error(admin, 403)


@pytest.mark.anyio
async def test_resource_ownership(probe):
    client, user = probe
    token = issue_token(user.id, Role.RIDER, get_settings())
    client.headers["Authorization"] = f"Bearer {token}"
    assert (await client.get(f"/rider/{user.id}")).status_code == 200
    assert_error(await client.get(f"/rider/{uuid4()}"), 404)


@pytest.mark.anyio
@pytest.mark.parametrize("case", [
    "signature", "expired", "issuer", "audience", "inactive", "unknown", "missing",
    "malformed", "algorithm", "changed_role", "no_exp",
])
async def test_invalid_auth(probe, case):
    client, user = probe
    settings = get_settings()
    key = settings.jwt_secret_key.get_secret_value()
    claims = jwt.decode(issue_token(user.id, Role.RIDER, settings), key,
                        algorithms=["HS256"], audience=settings.jwt_audience)
    if case == "signature":
        key = secrets.token_hex(32)
    elif case == "expired":
        claims["exp"] = int(time()) - 10
    elif case == "issuer":
        claims["iss"] = "other"
    elif case == "audience":
        claims["aud"] = "other"
    elif case == "inactive":
        user.is_active = False
    elif case == "unknown":
        claims["sub"] = str(uuid4())
    elif case == "changed_role":
        user.role = Role.CUSTOMER
    elif case == "no_exp":
        del claims["exp"]
    token = jwt.encode(claims, key, algorithm="HS512" if case == "algorithm" else "HS256")
    if case != "missing":
        client.headers["Authorization"] = "Bearer " + ("invalid" if case == "malformed" else token)
    response = await client.get("/me")
    assert_error(response, 401)
    assert response.headers["www-authenticate"] == "Bearer"
    assert token not in response.text


@pytest.mark.anyio
async def test_sanitized_errors(probe):
    client, _ = probe
    response = await client.get("/fail")
    assert_error(response, 500)
    assert "sensitive-marker" not in response.text
    assert_error(await client.get("/unknown"), 404)


@pytest.mark.anyio
async def test_disabled_by_default(monkeypatch):
    monkeypatch.delenv("ENABLE_EVAL_ENDPOINTS")
    monkeypatch.delenv("JWT_SECRET_KEY")
    assert not Settings(_env_file=None).enable_eval_endpoints
    with pytest.raises(ValidationError):
        Settings(_env_file=None, enable_eval_endpoints=True)
    with pytest.raises(ValidationError):
        Settings(_env_file=None, jwt_secret_key="short")
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        assert_error(await client.post("/api/eval/actors", json={}), 404)
