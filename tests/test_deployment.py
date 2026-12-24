"""Offline deployment contracts. No network, live credentials or Railway account."""
import json
from pathlib import Path
import tomllib

from alembic.config import Config
from alembic.script import ScriptDirectory
import pytest
from pydantic import ValidationError

from app.core.config import Settings


PRIVATE_HOST = "tomatolive-db.railway.internal"


def test_railway_private_worker_settings(monkeypatch):
    for name in ("PGSERVICE", "PGHOSTADDR", "PGOPTIONS", "JWT_SECRET_KEY",
                 "PAYMENT_WEBHOOK_SECRET", "SUPPORT_GEMINI_KEY", "SUPPORT_PROVIDER"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("POSTGRES_TARGET", "railway")
    monkeypatch.setenv("POSTGRES_HOST", PRIVATE_HOST)
    monkeypatch.setenv("POSTGRES_PORT", "5432")
    settings = Settings(_env_file=None)
    url = settings.database_url
    assert (url.host, url.port, url.query["sslmode"]) == (PRIVATE_HOST, 5432, "require")
    assert url.password not in str(url)
    assert not settings.enable_eval_endpoints and settings.jwt_secret_key is None
    assert settings.payment_webhook_secret is None and settings.support_provider == "disabled"
    assert (settings.support_gemini_rpm, settings.support_gemini_rpd) == (12, 400)


@pytest.mark.parametrize("host,port", [("127.0.0.1", 5433), ("tomatolive-db", 5432)])
def test_local_defaults_unchanged(host, port, monkeypatch):
    monkeypatch.delenv("POSTGRES_TARGET", raising=False)
    settings = Settings(_env_file=None, postgres_host=host, postgres_port=port)
    assert settings.postgres_target == "local" and not settings.database_url.query


@pytest.mark.parametrize("target,host,port", [
    ("local", PRIVATE_HOST, 5432),
    ("railway", "127.0.0.1", 5433),
    ("railway", "tomatolive-db", 5432),
    ("railway", PRIVATE_HOST, 5433),
    ("railway", PRIVATE_HOST + ".example.org", 5432),
    ("railway", "other.railway.internal", 5432),
    ("railway", "proxy.example.org", 5432),
    ("unknown", PRIVATE_HOST, 5432),
])
def test_database_target_rejected(target, host, port):
    with pytest.raises(ValidationError):
        Settings(_env_file=None, postgres_target=target, postgres_host=host, postgres_port=port)


@pytest.mark.parametrize("override", ["PGHOSTADDR", "PGSERVICE", "PGOPTIONS"])
def test_railway_rejects_connection_overrides(monkeypatch, override):
    monkeypatch.setenv(override, "invalid")
    with pytest.raises(ValidationError, match="libpq"):
        Settings(_env_file=None, postgres_target="railway", postgres_host=PRIVATE_HOST,
                 postgres_port=5432)


def test_docker_and_railway_startup_contracts():
    docker = Path("Dockerfile").read_text(encoding="utf-8")
    command = json.loads(next(line[4:] for line in docker.splitlines() if line.startswith("CMD ")))
    assert command == ["sh", "-c", 'exec uvicorn app.main:app --host 0.0.0.0 --port "${PORT:-8000}"']
    api, worker = [tomllib.loads(Path(f"railway.{name}.toml").read_text(encoding="utf-8"))
                   for name in ("api", "worker")]
    for service in (api, worker):
        assert service["build"]["builder"] == "DOCKERFILE"
        assert service["deploy"]["restartPolicyType"] == "ON_FAILURE"
        assert service["deploy"]["restartPolicyMaxRetries"] == 10
    head = ScriptDirectory.from_config(Config("alembic.ini")).get_current_head()
    assert head and api["deploy"]["preDeployCommand"] == [f"python -m alembic upgrade {head}"]
    assert api["deploy"]["healthcheckPath"] == "/ready"
    assert "startCommand" not in api["deploy"]
    assert worker["deploy"]["startCommand"] == "python -m app.modules.dispatch.worker"
    assert "preDeployCommand" not in worker["deploy"] and "healthcheckPath" not in worker["deploy"]
