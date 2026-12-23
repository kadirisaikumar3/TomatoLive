from unittest.mock import Mock

import pytest
from httpx import ASGITransport, AsyncClient
from pydantic import ValidationError
from sqlalchemy.exc import OperationalError

from app.core.config import Settings
from app.core.db import get_session
from app.main import app


@pytest.fixture
def anyio_backend():
    return 'asyncio'


@pytest.fixture
async def client():
    session = Mock()
    app.dependency_overrides[get_session] = lambda: session
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as http:
            yield http, session
    finally:
        app.dependency_overrides.clear()


@pytest.mark.anyio
async def test_service(client):
    http, session = client
    assert (await http.get("/")).json() == {"service": "TomatoLive", "docs": "/docs"}
    assert (await http.get("/health")).json() == {"status": "ok"}
    session.execute.assert_not_called()


@pytest.mark.anyio
async def test_docs(client):
    http, _ = client
    assert (await http.get("/docs")).status_code == 200
    assert (await http.get("/redoc")).status_code == 200
    assert {"/", "/health", "/ready"} <= (await http.get("/openapi.json")).json()["paths"].keys()


@pytest.mark.anyio
async def test_ready(client):
    http, session = client
    assert (await http.get("/ready")).json() == {"status": "ready"}
    assert str(session.execute.call_args.args[0]) == "SELECT 1"


@pytest.mark.anyio
async def test_unavailable(client):
    http, session = client
    session.execute.side_effect = OperationalError(None, None, Exception("private"))
    response = await http.get("/ready")
    assert response.status_code == 503
    assert response.json() == {"error": {
        "code": "DATABASE_UNAVAILABLE", "message": "Database unavailable",
        "details": {}, "request_id": response.headers["X-Request-ID"],
    }}
    assert "private" not in response.text
    assert (await http.get("/health")).status_code == 200


@pytest.mark.parametrize("port", ["5432", "0", "65536", "invalid"])
def test_invalid_local_port(monkeypatch, port):
    monkeypatch.setenv("POSTGRES_PORT", port)
    with pytest.raises(ValidationError):
        Settings(_env_file=None)


def test_password_required(monkeypatch):
    monkeypatch.delenv("POSTGRES_PASSWORD")
    with pytest.raises(ValidationError):
        Settings(_env_file=None)


def test_address_and_redaction(monkeypatch):
    monkeypatch.setenv("POSTGRES_PASSWORD", "synthetic@:/%")
    settings = Settings(_env_file=None)
    url = settings.database_url
    assert (url.host, url.port) == ("127.0.0.1", 5433)
    assert url.password == "synthetic@:/%"
    assert "synthetic" not in repr(settings) + str(url)


