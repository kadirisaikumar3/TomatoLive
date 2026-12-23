# TomatoLive

India AI Open Round 2 backend foundation. Phase 1 implements FastAPI service discovery, liveness, PostgreSQL readiness, OpenAPI, session management, Alembic wiring and local Docker infrastructure. The endpoint names are local design choices. Competition requirements are pending verification.

Authentication, orders, riders, dispatch, tracking, payments and support are empty packages. There are no domain migrations, AI calls or Railway deployment. The proposed later model is `gemini-3.1-flash-lite`. No API key is needed.

## Windows PowerShell

Use Python 3.13 and Docker Desktop with Linux containers. Run from the repository root. Start in a shell without inherited POSTGRES_* overrides. Shell variables override .env. For a fresh checkout, generate a private .env once. Keep the same password with the persistent database volume.

```powershell
if (!(Test-Path .\compose.yaml)) { throw 'Open PowerShell in the TomatoLive repository root' }
git check-ignore -q .env
if ($LASTEXITCODE -ne 0) { throw 'Check .gitignore first' }
if (!(Test-Path .env)) {
    $secret = [guid]::NewGuid().ToString('N')
    (Get-Content .env.example).Replace('replace_user','tomatolive').Replace('replace_database','tomatolive').Replace('replace_with_random_secret',$secret) | Set-Content -Encoding ascii .env
}
docker compose -p tomatolive config --quiet
if ($LASTEXITCODE -ne 0) { throw 'Invalid Compose configuration' }
```

For a stopped stack, check port availability before startup. If already running, use the status command below. Leave other services alone.

```powershell
if (Get-NetTCPConnection -State Listen | Where-Object { $_.LocalPort -in 5433,8000 }) { throw 'Port in use' }
docker compose -p tomatolive up -d --build --wait
if ($LASTEXITCODE -ne 0) { throw 'Startup failed' }
docker compose -p tomatolive exec -T tomatolive-api alembic upgrade head
docker compose -p tomatolive ps
Invoke-RestMethod http://127.0.0.1:8000/ready
```

Stop only this stack with `docker compose -p tomatolive stop`. Restart with `docker compose -p tomatolive start`. Keep the named volume. PostgreSQL initializes credentials only on first use. Avoid sharing expanded Compose configuration or container environment output.

## Python and tests

```powershell
py -3.13 -m venv .venv
.\.venv\Scripts\python -m pip install -r requirements-dev.txt
.\.venv\Scripts\python -m pip check
.\.venv\Scripts\python -m pytest -q
```

Tests use a mock session and synthetic settings. For a real database check, use the running stack and run `.\.venv\Scripts\alembic check`. To develop on the host with the full stack stopped, validate Compose and ports as above, then run:

```powershell
docker compose -p tomatolive up -d --wait tomatolive-db
.\.venv\Scripts\alembic upgrade head
.\.venv\Scripts\python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

Register future models in migrations/env.py, generate revisions with `alembic revision --autogenerate -m "describe change"`, review them and apply via `alembic upgrade head`. Run migrations explicitly once per release.

## Local API

| GET path | Purpose |
| --- | --- |
| / | Service and documentation link |
| /health | Process liveness without database access |
| /ready | Runs SELECT 1 and returns 200 or a sanitized 503 on database errors |
| /docs | [Swagger UI](http://127.0.0.1:8000/docs) |
| /redoc | [ReDoc](http://127.0.0.1:8000/redoc) |
| /openapi.json | [OpenAPI schema](http://127.0.0.1:8000/openapi.json) |

## Environment

POSTGRES_USER and POSTGRES_DB identify the dedicated role and database. POSTGRES_PASSWORD is a required private value. POSTGRES_HOST and POSTGRES_PORT default to 127.0.0.1 and 5433 for host Python. Compose overrides both inside the API with tomatolive-db and 5432. Only these two address pairs are accepted. Never point the service at another project's database.

See [architecture](ARCHITECTURE.md), [roadmap](ROADMAP.md) and [AI usage](AI_USAGE_LOG.md).
