# TomatoLive

India AI Open Round 2 backend. Phase 3 adds a PostgreSQL dispatch worker and authenticated rider offers to the FastAPI order, payment and location APIs.

READY creates a durable job. A separate process handles selection and expiry. Live tracking, ETA, AI support and deployment remain pending. No Redis or AI key is required.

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
docker compose -p tomatolive up -d --build --wait tomatolive-db tomatolive-api
if ($LASTEXITCODE -ne 0) { throw 'Startup failed' }
docker compose -p tomatolive exec -T tomatolive-api alembic upgrade head
if ($LASTEXITCODE -ne 0) { throw 'Migration failed' }
docker compose -p tomatolive up -d --no-build --no-deps --pull never --wait tomatolive-worker
if ($LASTEXITCODE -ne 0) { throw 'Worker startup failed' }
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

Run the full suite with the dedicated local PostgreSQL service running. Integration tests require the repository's ignored .env pointing at database `tomatolive` on 127.0.0.1 port 5433. Schema and identity tests roll back a random schema. Workflow tests need independent commits and use a separate random schema with a restricted search path. Teardown removes that schema and checks its absence. Abrupt process termination may leave the test schema behind. To run without PostgreSQL select `tests/test_foundation.py tests/test_identity.py` explicitly. After applying migrations to the local service, check for schema drift with `.\.venv\Scripts\alembic check`. To develop on the host with the full stack stopped, validate Compose and ports as above, then run the following commands.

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

## Phase 2C API

Use `Authorization: Bearer <token>` on order and rider routes. Use the relevant evaluation actor's actual UUID in place of each example UUID. Order creation requires one `Idempotency-Key` header containing 1–255 visible ASCII characters without spaces.

```http
POST /api/orders
Authorization: Bearer <customer-token>
Idempotency-Key: checkout-1
Content-Type: application/json

{"restaurant_id":"00000000-0000-4000-8000-000000000001","quantity":1,"delivery_location":{"lat":12.97,"lng":77.59}}
```

Example 201 response

```json
{"id":"00000000-0000-4000-8000-000000000002","status":"PLACED","total":"100.00"}
```

The brief leaves pricing and creation fields open. The mock menu has one meal at 100.00 per unit. Quantity defaults to one and accepts integers 1–100. Delivery coordinates and a matching total quote are optional. The server calculates a decimal total and returns a two-place string. A repeat by the same customer with equivalent normalized input returns the original 201 snapshot, even after status changes. A changed request with that key returns 409.

- `GET /api/orders/{id}` returns the current snapshot to the owning customer, restaurant, actively assigned rider or admin.
- `POST /api/orders/{id}/status` accepts e.g. `{"status":"ACCEPTED"}` and returns the updated snapshot. See the [transition matrix](ARCHITECTURE.md#order-transitions) for permissions and cancellation.
- `POST /api/riders/{id}/location` accepts the rider's own `{"lat":12.97,"lng":77.59}` every five seconds. Optionally include a timezone-aware `observed_at`. Example response: `{"updated":true,"version":2,"received_at":"2026-12-24T07:30:00Z"}`. Equal or older observations within the window return 200 with `updated=false` and do not refresh presence. Without a timestamp, each receipt counts as a new ping. Riders are offline after 60 seconds of silence.

Order creation rejects duplicate JSON fields and inexact quotes with 422 before checking for replay. Send a decimal string or a JSON number for the optional quote.

### Payment provider

Set `PAYMENT_WEBHOOK_SECRET` privately in the API environment. Use the exact organizer-supplied secret only for the isolated evaluation deployment. Use an independent random secret locally. Missing configuration disables processing with 503. The provider sends this JSON to `POST /api/payments/webhook` without a JWT.

```json
{"id":"event-1","type":"payment.succeeded","data":{"order_id":"00000000-0000-4000-8000-000000000002","amount":100}}
```

Send `X-Signature: t=<unix seconds>,v1=<hex digest>`. Compute HMAC-SHA256 with the secret over the ASCII timestamp, a literal period and the exact body bytes. Preserve whitespace and line endings. The 300-second tolerance and 16 KiB limit are local choices. Success returns 200 with `{"received":true}`. The restaurant must still accept the order. Invalid signatures return 403. Replays, conflicting event IDs, mismatched amounts and invalid states return 409. Use a fresh event ID after a signed, well-formed payment for an existing order is rejected.

## Phase 3 dispatch

Run a matching API and worker against the same dedicated TomatoLive database at revision `0001_identity_core`. Compose uses one `tomatolive-worker` running the API image with `python -m app.modules.dispatch.worker`. Starting a worker processes real queued jobs. Use isolated test schemas for verification.

The worker publishes no ports. Compose gives it only database settings, `DISPATCH_RADIUS_KM` and `DISPATCH_HEARTBEAT_PATH`. Every successful iteration, including an idle database poll, atomically replaces a monotonic timestamp on private tmpfs. The probe runs every five seconds and rejects missing, invalid, future or 15-second-old timestamps. Docker marks the worker unhealthy after three consecutive failed checks outside startup. The `unless-stopped` policy restarts an exited worker. An unhealthy process that stays running needs monitoring and intervention.

For host development without the Compose worker, run the following in another PowerShell window at the repository root with the host database settings in the ignored .env file. The heartbeat is optional outside Compose.

```powershell
$env:DISPATCH_RADIUS_KM = "5"
.\.venv\Scripts\python.exe -m app.modules.dispatch.worker
```

`DISPATCH_RADIUS_KM` defaults to 5 and accepts finite values greater than 0 and at most 20000. Ctrl+C requests a graceful stop. Restart with the same command. Idle workers wait 250 ms without holding a checked-out connection. An abandoned claim becomes eligible again after 10 seconds. Unavailable capacity leads to delays of 1, 2, 4 and then 8 seconds until capacity returns or the order is cancelled.

Use the rider's bearer token on both routes. The rider UUID in the URL must match the token.

**GET `/api/riders/{id}/offers`** returns only that rider's pending, unexpired offers for READY orders. An empty result is `{"offers":[]}`. The evaluator response has exactly these fields.

```json
{"offers":[{"offer_id":"00000000-0000-4000-8000-000000000003","order_id":"00000000-0000-4000-8000-000000000002"}]}
```

**POST `/api/riders/{id}/offers/{offerId}/accept`** takes no body. An example success response follows. The acceptance response fields are a local contract choice.

```json
{"offer_id":"00000000-0000-4000-8000-000000000003","order_id":"00000000-0000-4000-8000-000000000002","assignment_id":"00000000-0000-4000-8000-000000000004"}
```

Acceptance converts a reservation to an assignment and leaves the order READY. The assigned rider can then request PICKED_UP and DELIVERED. A successful replay returns the same assignment ID. At 30 seconds the offer expires, including when the worker is stopped. Late acceptance releases any still-pending reservation and returns 409. The worker must be running to issue the next offer. Cancelled orders reject acceptance, including replays. Missing authentication returns 401, a wrong role returns 403, and another rider's offer returns 404.

See [dispatch internals](ARCHITECTURE.md#dispatch-and-recovery) for ranking, concurrency guarantees and limitations.

The isolated integration suite covers the evaluation workflow, dispatch races and worker health. The synchronization run passed 121 tests in 31.57 seconds. See [test evidence](ROADMAP.md#phase-3-evidence) for the bounded smoke measurement and outstanding benchmarks.

## Environment

POSTGRES_USER and POSTGRES_DB identify the dedicated role and database. POSTGRES_PASSWORD is a required private value. POSTGRES_HOST and POSTGRES_PORT default to 127.0.0.1 and 5433 for host Python. Compose overrides both inside the API with tomatolive-db and 5432. Only these two address pairs are accepted. Never point the service at another project's database.

See [architecture](ARCHITECTURE.md), [roadmap](ROADMAP.md) and [AI usage](AI_USAGE_LOG.md).
