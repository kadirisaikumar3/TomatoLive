# TomatoLive

India AI Open Round 2 backend for order dispatch and live delivery tracking.

[Public API](https://tomatolive-api-production.up.railway.app) · [Swagger UI](https://tomatolive-api-production.up.railway.app/docs) · [OpenAPI JSON](https://tomatolive-api-production.up.railway.app/openapi.json) · [Architecture](ARCHITECTURE.md)

FastAPI serves HTTPS and SSE. PostgreSQL stores orders, payments, rider locations and the dispatch queue. A dedicated private worker selects riders outside HTTP requests. SQLAlchemy manages transactions and Alembic manages schema revisions.

## Evaluator quick start

1. Use synthetic data only. On the public evaluation deployment, call `POST /api/eval/actors` without authentication using the example below. Use each returned actor's JWT for its own actions.
2. Create a customer order with a unique `Idempotency-Key` and a delivery location. Sign the [payment webhook](#payment-provider) with the organizer's test secret. The restaurant can then set ACCEPTED and READY.
3. Send rider pings every five seconds, poll offers and accept the matching offer. Subscribe to the order's SSE stream as its customer. Move the rider between pings to obtain a measured ETA. The assigned rider sets PICKED_UP and DELIVERED.
4. Ask about the order as its customer through `POST /api/support/ask`. Check `source` to distinguish live Gemini tool use (`gemini_tools`) from deterministic support (`fallback`). Both use verified order facts.

```json
{"riders":1,"restaurants":1,"customers":1,"near":{"lat":12.9716,"lng":77.5946},"rider_capacity":2}
```

The [Railway smoke checks](DEPLOYMENT.md#cloud-verification) exercised individual orders. The [local throughput run](#local-benchmark-results) missed its deadline and the simulator missed five-second pings. Standalone production throughput remains unverified.

## Competition requirements

- M1-M6 cover [authentication](#evaluation-actors-and-authentication), [orders and rider locations](#orders-and-rider-locations), [payment verification](#payment-provider), [dispatch and offer acceptance](#dispatch-and-rider-offers) and [live tracking](#customer-tracking-and-eta).
- M7 covers [order support](#phase-5-customer-support). One live Gemini rider assignment query passed. Broader provider reliability remains unverified.
- See the [submission checklist](ROADMAP.md#submission-checklist) for G1 concurrency coverage, the [G2 simulator](#phase-6-isolated-dispatch-simulator), performance limits and open eligibility and hosting checks.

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

`POST /api/eval/actors` returns 404 by default locally. After migrating, use the following PowerShell session settings for a temporary local evaluation run before starting the API. They generate separate JWT and mock payment keys without displaying them. For a persistent deployment supply stable independent keys through private environment settings. Replacing the JWT key invalidates earlier tokens.

```powershell
$env:JWT_SECRET_KEY = .\.venv\Scripts\python -c "import secrets; print(secrets.token_hex(32))"
$env:PAYMENT_WEBHOOK_SECRET = .\.venv\Scripts\python -c "import secrets; print(secrets.token_hex(32))"
$env:ENABLE_EVAL_ENDPOINTS = "true"
```

Restart the host API or recreate only the API with the new environment. Use Swagger UI to submit a JSON body with integer counts `riders`, `restaurants`, `customers`, an object `near` with numeric `lat` and `lng`, and integer `rider_capacity`. The response has those three actor arrays. Each actor has an ID and bearer token. Riders also have capacity. Do not log or share responses. No additional header is required for this evaluation hook.

Local choices include counts of 0-500 per group, capacity of 1-10, coordinates within 0.002 degrees per axis, and an initial location timestamp for each rider. Enable only with synthetic data in a controlled evaluation environment. A per-request limit does not prevent repeated calls.

JWTs use HS256, a separate random signing key of at least 32 bytes, `JWT_ISSUER`, `JWT_AUDIENCE` and `JWT_ACCESS_TTL_SECONDS` (60-86400, default 86400). The signing key may be absent when evaluation is off. Token operations then fail closed. Authorization resolves current role and active status from PostgreSQL. The evaluation hook issues tokens for synthetic customers, restaurants and riders only. Trusted operators can run `.\.venv\Scripts\python -m app.modules.auth.admin` once per intended admin after migration. It creates an identity and prints its UUID only. There is no public admin registration or token endpoint.

Errors have an `error` object containing `code`, `message`, `details` and `request_id`. The response header `X-Request-ID` carries the same ID. Readiness errors now follow this envelope.

## Orders and rider locations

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

## Dispatch and rider offers

The READY transaction inserts one durable job per order. Workers claim due jobs with `FOR UPDATE SKIP LOCKED` and rank fresh, eligible riders by distance to pickup. Pending offers reserve slots. Row locks and unique constraints protect each order and slot during acceptance. Delivery or cancellation releases capacity. Overflow stays queued.

Run a matching API and worker against the same dedicated TomatoLive database at the matching schema revision. Phase 5 quota accounting requires `0002_support_provider_attempts`. Compose uses one `tomatolive-worker` running the API image with `python -m app.modules.dispatch.worker`. Starting a worker processes real queued jobs. Use isolated test schemas for verification.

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

The isolated integration suite covers the evaluation workflow, dispatch races and worker health. The Phase 3 synchronization run passed 121 tests in 31.57 seconds. See [test evidence](ROADMAP.md#phase-3-evidence) for the bounded smoke measurement.

## Customer tracking and ETA

Use `GET /api/orders/{id}/track` with the owning customer's bearer JWT and order UUID. The local example uses PowerShell variables holding your own order ID and token.

```powershell
curl.exe -N -H "Accept: text/event-stream" -H "Authorization: Bearer $token" "http://127.0.0.1:8000/api/orders/$orderId/track"
```

Browser clients should use streaming fetch with the Authorization header. Native EventSource cannot set that header. Keep tokens out of URLs. Check the HTTP status before consuming the UTF-8 stream. Before opening, missing, invalid or expired credentials return 401, a valid noncustomer gets 403, and missing and foreign orders share 404. Invalid UUIDs return 422. Database, authentication configuration or capacity failures return 503. These use the existing JSON error envelope.

### Event contract

HTTP 200 uses `text/event-stream`, `Cache-Control: no-store` and `X-Accel-Buffering: no`. Each frame ends with a blank line. An illustrative initial frame follows.

```text
id: 52ffcb07abfb42ef9ecb61bc95d460a4-1
event: snapshot
data: {"order_id":"0e201757-092c-4c26-a15d-64195149d071","status":"READY","version":3,"assignment_id":null,"location":null,"fresh":false,"eta":{"seconds":null,"speed_mps":null,"basis":null,"reason":"unassigned"}}

```

| Event | Client action |
| --- | --- |
| `snapshot` | Replace state immediately on opening a nonterminal order. |
| `update` | Replace the full state when any field changes, including freshness or ETA reliability. |
| `terminal` | Replace state and stop reconnecting. DELIVERED or CANCELLED closes the stream. Already finished orders receive this as their only snapshot. |
| `heartbeat` | Approximately every 15 seconds, empty JSON object with no ID. Indicates transport activity only. |

All state events carry the same fields.

- `order_id` is the order UUID. `status` follows PLACED, ACCEPTED, READY, PICKED_UP, DELIVERED or CANCELLED. `version` is the order version. It can stay constant across assignment or movement changes.
- `assignment_id` is the current assignment UUID or null. Pending offers supply no rider data. `location` is null or the active assigned rider's latest stored `lat`, `lng` in degrees, integer `version`, nullable `observed_at` and `received_at` in ISO 8601 with offsets. No rider identity is sent. Terminal events clear assignment and location.
- `fresh` requires a visible location received less than 60 seconds ago using PostgreSQL time. Treat stale positions as last known. Check timestamps locally during outages. ETA also requires recent observation time.
- `eta` has integer remaining travel `seconds`, numeric `speed_mps`, `basis` equal to `measured` and null `reason` when available. Otherwise the first three are null and `reason` is one of `unassigned`, `terminal`, `location_unavailable`, `missing_timestamp`, `stale_location`, `missing_destination`, `missing_pickup`, `invalid_location`, `invalid_time`, `out_of_order`, `insufficient_history`, `stationary` or `implausible_speed`.

State IDs combine a random per-connection hex UUID and a sequence starting at 1. Reconnect with a valid token after nonterminal EOF, using bounded exponential backoff on transport or 503 errors. Refresh expired credentials before retrying. Every connection reads current state. `Last-Event-ID` is ignored. Intermediate changes can be coalesced and there is no replay.

Estimates divide straight-line distance via pickup (direct to delivery after pickup) by recently observed speed. They exclude routing, traffic, preparation and other stops. A restart clears samples. The last disconnect retains eligible samples for up to 30 seconds in a bounded reconnect cache. Reconnecting still requires authorization and a new database read. See [tracking internals](ARCHITECTURE.md#phase-4-tracking) for thresholds, resource limits and failure handling and [test evidence](ROADMAP.md#phase-4-evidence) for the local measurements.

### Tracking defaults

These optional process environment variables are read at application startup. The current Compose definition does not forward them. The defaults need no environment changes.

| Variable | Default | Accepted range |
| --- | ---: | ---: |
| `TRACKING_MAX_STREAMS` | 300 | 1 to 600 |
| `TRACKING_LIFETIME_SECONDS` | 300 | 30 to 3600 |
| `TRACKING_POLL_SECONDS` | 1 | 0.25 to 5 |
| `TRACKING_HEARTBEAT_SECONDS` | 15 | 5 to 30 |
| `TRACKING_QUERY_SECONDS` | 3 | 1 to 10 |
| `TRACKING_SEND_SECONDS` | 10 | 1 to 30 |

A subscription counts during admission. Each reader has one pending state. Reconnect after normal stream rotation. Token expiry or a detected loss of access stops delivery. Revocation detection depends on successful polling. Frames already handed to the network cannot be recalled.

## Phase 5 customer support

Send `POST /api/support/ask` with `Authorization: Bearer <customer-jwt>` and JSON. The endpoint is the supplied M7 route. The JSON fields below are project choices because the repository contains no more specific official schema. The synchronized API and worker include the PostgreSQL-backed provider quota controls.

```json
{
  "order_id": "0e201757-092c-4c26-a15d-64195149d071",
  "question": "Why is my order late?"
}
```

Use exactly those two fields, an owned order UUID and a question of 1 to 500 characters after trimming. Duplicate keys and invalid bodies return 422. The body limit is 4096 bytes (413). Missing or invalid authentication returns 401 with signing configured, wrong roles return 403, and foreign or missing orders share 404. Authentication configuration and database failures return 503. The normal error envelope includes the request ID.

An illustrative HTTP 200 fallback for an order ready for six minutes with a recorded unsuccessful dispatch attempt follows.

```json
{
  "answer": "Your order is ready for pickup. The order became ready and is still awaiting a rider. This stage has lasted 360 seconds, reaching the 300-second review threshold. The last assignment attempt found no eligible rider slot.",
  "source": "fallback",
  "fallback_reason": "disabled",
  "facts": {
    "as_of": "2026-12-24T10:06:00Z",
    "status": "READY",
    "assigned": false,
    "location": "not_applicable",
    "eta_seconds": null,
    "eta_reason": "unassigned",
    "delay": {
      "classification": "assignment",
      "stage": "assignment",
      "elapsed_seconds": 360,
      "threshold_seconds": 300,
      "dispatch_pending": true,
      "last_attempt_no_slot": true
    }
  }
}
```

In the [live Railway check](DEPLOYMENT.md#live-gemini-verification), Gemini selected `get_rider` and the server executed it against the customer's order. The endpoint returned HTTP 200 in 1,362 ms after two provider requests, with `source=gemini_tools` and `fallback_reason=null`. The answer correctly reported a placed order with no rider assigned. The server supplies the wording and current facts.

All successes use `Cache-Control: no-store`. Location is `fresh`, `stale`, `unavailable` or `not_applicable`. A missing ETA uses the tracking reasons documented above. The delay object describes the current stage only. Classification is `preparation`, `assignment`, `pickup`, `delivery`, `no_confirmed_delay` or `insufficient_evidence`. These are operational review indicators, not promises about delivery or refunds.

The optional provider can fall back to a focused answer using the authenticated backend snapshot. Unrelated or unrecognized questions prompt clarification. `fallback_reason` can be `disabled`, `unsupported_question`, `busy`, `budget`, `timeout`, `rate_limited`, `provider_error`, `invalid_response`, `tool_limit` or `incomplete_answer`. Authentication and database failures never fall back to cached customer answers.

For “Has the restaurant started preparing my food?” acceptance alone cannot establish when cooking started. For “Why isn't my rider moving?” support reports assignment and location freshness. It cannot establish a cause of stopped movement from a stale ping. The English filter handles common contractions and selected misspellings but can lose unfamiliar wording.

### Support configuration

| API-only setting | Default | Meaning |
| --- | --- | --- |
| `SUPPORT_PROVIDER` | `disabled` | Explicitly opt into `gemini` only with approval. |
| `SUPPORT_GEMINI_MODEL` | unset | The verified allowlist contains `gemini-3.1-flash-lite`. |
| `SUPPORT_GEMINI_KEY` | unset | Dedicated private Gemini API credential. |
| `SUPPORT_GEMINI_RPM` | 12 | Individual requests in the preceding 60 seconds, range 1-12. |
| `SUPPORT_GEMINI_RPD` | 400 | Individual requests per assumed Pacific quota day, range 1-400. |
| `SUPPORT_TIMEOUT_SECONDS` | 6 | Shared deadline for both provider calls and the intervening tool read, 1 to 15 seconds. |
| `SUPPORT_PREP_SECONDS` | 1200 | Time since restaurant acceptance. |
| `SUPPORT_ASSIGNMENT_SECONDS` | 300 | Time ready with pending dispatch and no assignment. |
| `SUPPORT_PICKUP_SECONDS` | 600 | Time since assignment while ready. |
| `SUPPORT_DELIVERY_SECONDS` | 1800 | Time since pickup. |

Each stage limit accepts 60 to 86400 seconds. Thresholds are engineering assumptions. Compose forwards these settings only to the API. Leave the key unset while disabled. Supply a separate credential through an API-only runtime secret or process environment. For host development, avoid a shared environment file that would expose it to worker processes. Never commit secrets, print resolved Compose configuration or put keys in URLs. Container-inspection rights can expose environment values.

The process permits four concurrent exchanges, 30 starts per rolling minute and 15 starts per customer. Each of the two possible turns also needs a separate committed PostgreSQL charge. The shared six-second timeout includes accounting. Failed attempts remain charged. Disabled support uses local facts without contacting Gemini or writing charges.

Budget exhaustion (`budget`), unavailable accounting (`accounting_unavailable`) and shared HTTP 429 cooldowns (`rate_limited`) return deterministic fallback when authorized facts are available. There are no automatic retries. Pacific midnight is an unconfirmed policy assumption. These controls cover requests from this database only. They cannot enforce provider-wide tokens, costs or usage from other keys.

The pre-quota checkpoint passed 179 tests, matched 47 runtime files and passed eight HTTP fallback checks. Two live attempts were unsuccessful. The second confirmed timeout fallback. Credential-free GETs returned HTTP 403 in both clients. These earlier attempts did not verify live function calling. The updated quota implementation passed all 196 regression tests in 68.26 seconds with simulated provider responses and isolated PostgreSQL schemas. The pre-migration backup passed archive listing verification. Revision `0002_support_provider_attempts` was applied locally, all 50 runtime files matched, and the API and worker were synchronized. Phase 5 was published at `f974d2f`.

See [support architecture](ARCHITECTURE.md#phase-5-support) for tool boundaries and [validation status](ROADMAP.md#phase-5-evidence) for the distinction between mocked tests and live verification.

## Environment

POSTGRES_USER and POSTGRES_DB identify the dedicated role and database. POSTGRES_PASSWORD is a required private value. POSTGRES_TARGET defaults to local, which accepts only 127.0.0.1 port 5433 for host Python or tomatolive-db port 5432 for Compose. The separate railway mode accepts only the dedicated private hostname in the deployment guide. Never point the service at another project's database.

See [architecture](ARCHITECTURE.md), [roadmap](ROADMAP.md) and [AI usage](AI_USAGE_LOG.md).

## Phase 6 isolated dispatch simulator

From the repository root, use the existing development environment and local TomatoLive PostgreSQL on 127.0.0.1 port 5433. The CLI takes database settings from the ignored local .env, starts its own loopback HTTP server and runs the application worker loop against a new disposable schema. It requires permission to create schemas. No running API URL, production signing key, Gemini key or Docker change is needed.

Inspect options without launching a workload:

```powershell
.\.venv\Scripts\python.exe -B -m scripts.simulate_dispatch --help
```

Run each benchmark only after separate approval.

```powershell
.\.venv\Scripts\python.exe -B -m scripts.simulate_dispatch saturation
.\.venv\Scripts\python.exe -B -m scripts.simulate_dispatch throughput
.\.venv\Scripts\python.exe -B -m scripts.simulate_dispatch g2
```

| Preset | Workload | Success condition |
|---|---|---|
| saturation | 300 orders, 100 riders, capacity 2 | Hold 200 assignments and retain 100 unfinished jobs |
| throughput | 300 orders, 100 riders, 120 seconds maximum | Complete deliveries and drain jobs |
| g2 | 200 orders, 100 moving riders, 8 SSE subscribers, 180 seconds maximum | Observe real expiry, offline recovery, changing locations and ETA, then drain |

The competition specifies G2 scale and the separate 300-order, two-minute dispatch evaluation. Timing, saturation, stream counts and completion criteria here are local test choices. Defaults use one restaurant, 3 orders/s (G2 uses 2), 5 s pings, 5 m/s circular motion, 2 s polling, immediate acceptance and 5 s delivery after pickup (G2 uses 20). One G2 rider pauses until second 66. The first offer seen by a polling G2 rider is deliberately unanswered. The seed controls synthetic geography. UUIDs and scheduling vary.

Use `--riders`, `--orders`, `--capacity`, `--rate`, `--ping`, `--speed`, `--poll`, `--accept-delay`, `--delivery`, `--concurrency`, `--subscribers`, `--seed` and `--duration` to override defaults. Timing arguments are seconds. Set speed to zero for static non-G2 fixtures. Keep G2 long enough to observe 60 seconds of silence and recovery.

Standard output is JSON. Standard error carries a short summary and cleanup confirmation. Exit 0 means the checks passed, 1 indicates failed checks or a deadline, and 2 indicates execution or configuration failure. Check cleanup before another run. Hard termination may leave an isolated schema that needs separate investigation. Do not treat fixture timings as competition results.

### Local benchmark results

These runs used 100 riders with two slots each. The driver, API and dispatch loop shared a local process. Standalone production throughput remains unverified.

| Workload | Observed result |
|---|---|
| Saturation retest | In 100.89 s, all 300 orders reached READY. Holding 200 assignments left 100 recoverable jobs and zero pending reservations. |
| Throughput | **Failed the 120 s deadline and queue drainage.** The cutoff audit counted 145/300 deliveries, 69 active assignments, 34 outstanding jobs and 52 orders still before READY. No duplicate assignments or capacity violations were detected. |
| G2 moving riders | **200/200 delivered in 133.22 s** within the local 180 s limit. Zero audited correctness violations. One deliberately ignored offer expired, a silent rider went offline and recovered, and all eight SSE streams delivered terminal frames. The streams recorded 23 location changes and 15 ETA changes. |

The eight-permit default was retained. Increasing the limit to 16 reduced saturation throughput from 29.94 to 26.14 requests/s and increased missed location ticks from 34.9% to 52.4%.

The driver could not sustain five-second location updates at full scale. Throughput missed 1,162 of 2,300 scheduled ticks and G2 missed 713 of 2,553. G2 location ingestion p95 was 498 ms against a 250 ms internal target. Ping-to-SSE propagation p95 was 6.86 s over 23 matched changes against a 2 s target, including simulator admission delay.

### Reading the simulator report

Compare completed requests using `latency_ms` (HTTP after admission), `wait_ms` (queue delay for admitted requests) and `end_to_end_ms` (submission through response). Use the individual distributions, since percentiles do not add. Check cancellations and waiting counts alongside them. Compare planned arrivals with actual admission offsets and per-rider intervals. The report records skipped ticks and discovery polls suppressed for confirmed full riders. Occupied riders continue sending locations.

Inspect `database` and `violations` for the cutoff snapshot, then `post_shutdown` and `reconciliation` for late effects. A deadline miss always fails. Use the built-in database observer only. An external watchdog should monitor process resources and time without querying disposable tables during teardown. If shutdown is unconfirmed, investigate the retained schema before any further run.
