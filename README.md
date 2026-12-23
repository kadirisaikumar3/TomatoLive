# TomatoLive

India AI Open Round 2 backend. Phase 2B adds JWT identity and authorization dependencies, evaluation actor provisioning and the initial PostgreSQL schema to the Phase 1 FastAPI foundation.

Order, payment, dispatch and location tables are schema only. Workflows, tracking, support, Redis, the worker and deployment are pending. No AI key is needed.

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

Run the full suite with the dedicated local PostgreSQL service running. Integration tests require the repository's ignored .env pointing at database `tomatolive` on 127.0.0.1 port 5433. They use a random schema in an outer transaction and roll it back. The migration round trip runs only there. To run without PostgreSQL select `tests/test_foundation.py tests/test_identity.py` explicitly. After applying migrations to the local service, check for schema drift with `.\.venv\Scripts\alembic check`. To develop on the host with the full stack stopped, validate Compose and ports as above, then run the following commands.

```powershell
docker compose -p tomatolive up -d --wait tomatolive-db
.\.venv\Scripts\alembic upgrade head
.\.venv\Scripts\python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

Register future models in app/models.py, generate revisions with `.\.venv\Scripts\alembic revision --autogenerate -m "describe change"`, review them and apply via `.\.venv\Scripts\alembic upgrade head`. Run migrations explicitly once per release. The initial downgrade drops domain tables. Never exercise it on persistent data.

## Local API

| GET path | Purpose |
| --- | --- |
| / | Service and documentation link |
| /health | Process liveness without database access |
| /ready | Runs SELECT 1 and returns 200 or a sanitized 503 on database errors |
| /docs | [Swagger UI](http://127.0.0.1:8000/docs) |
| /redoc | [ReDoc](http://127.0.0.1:8000/redoc) |
| /openapi.json | [OpenAPI schema](http://127.0.0.1:8000/openapi.json) |

## Evaluation actors and authentication

`POST /api/eval/actors` returns 404 by default. After migrating, use the following PowerShell session settings for a temporary local evaluation run before starting the API. They generate a signing key without displaying it. For a persistent deployment supply a stable independent key through private environment settings. Replacing the key invalidates earlier tokens.

```powershell
$env:JWT_SECRET_KEY = .\.venv\Scripts\python -c "import secrets; print(secrets.token_hex(32))"
$env:ENABLE_EVAL_ENDPOINTS = "true"
```

Restart the host API or recreate only the API with the new environment. Use Swagger UI to submit a JSON body with integer counts `riders`, `restaurants`, `customers`, an object `near` with numeric `lat` and `lng`, and integer `rider_capacity`. The response has those three actor arrays. Each actor has an ID and bearer token. Riders also have capacity. Do not log or share responses. No additional header is required for this evaluation hook.

Local choices include counts of 0-500 per group, capacity of 1-10, coordinates within 0.002 degrees per axis, and an initial location timestamp for each rider. Enable only with synthetic data in a controlled evaluation environment. A per-request limit does not prevent repeated calls.

JWTs use HS256, a separate random signing key of at least 32 bytes, `JWT_ISSUER`, `JWT_AUDIENCE` and `JWT_ACCESS_TTL_SECONDS` (60-86400, default 86400). The signing key may be absent when evaluation is off. Token operations then fail closed. Authorization resolves current role and active status from PostgreSQL. There is no public account or admin registration. Trusted operators can run `.\.venv\Scripts\python -m app.modules.auth.admin` once per intended admin after migration. It creates an identity and prints its UUID only. No admin HTTP functions or public token issuance exist.

Errors have an `error` object containing `code`, `message`, `details` and `request_id`. The response header `X-Request-ID` carries the same ID. Readiness errors now follow this envelope.

## Environment

POSTGRES_USER and POSTGRES_DB identify the dedicated role and database. POSTGRES_PASSWORD is a required private value. POSTGRES_HOST and POSTGRES_PORT default to 127.0.0.1 and 5433 for host Python. Compose overrides both inside the API with tomatolive-db and 5432. Only these two address pairs are accepted. Never point the service at another project's database.

See [architecture](ARCHITECTURE.md), [roadmap](ROADMAP.md) and [AI usage](AI_USAGE_LOG.md).
