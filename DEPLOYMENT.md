# TomatoLive evaluation deployment

Railway hosts the [public API](https://tomatolive-api-production.up.railway.app) and [Swagger UI](https://tomatolive-api-production.up.railway.app/docs). The dedicated dispatch worker and PostgreSQL service are private. Keep this environment limited to synthetic competition data. The actor endpoint issues credentials without authentication and the evaluator knows the test payment secret.

## Cloud verification

Three separate single-order smoke checks exercised the public HTTPS API. They do not measure standalone production throughput or guarantee future uptime.

- **Phase 7C.** Health, readiness, OpenAPI and actor creation returned 200. Order creation and its idempotent replay returned the same order with 201. The signed payment returned 200 and replay returned 409. Missing authentication returned 401 and another customer's order lookup returned 404. The restaurant accepted the order and marked it READY. The first poll saw the worker's offer 260 ms after the READY response, including network time. The rider accepted and picked up the order. Authenticated SSE showed movement, measured ETA changing from 205 to 170 seconds, then a DELIVERED terminal frame with location and ETA cleared.
- **Phase 7D.** With `SUPPORT_PROVIDER=disabled`, customer questions returned 200 with `source=fallback` and `fallback_reason=disabled`. Answers matched PICKED_UP, an assigned rider with a fresh location, and a measured ETA of 170 seconds verified independently and repeated unchanged. The short delivery stage correctly returned `no_confirmed_delay`. Cross-customer support access returned 404. The order was delivered. Positive delay classification was not exercised in the cloud. Neither Phase 7C nor Phase 7D called Gemini.

### Live Gemini verification

With `gemini-3.1-flash-lite` configured, `/health`, `/ready`, `/docs` and `/openapi.json` returned HTTP 200. A synthetic customer asked “Is a rider assigned?” through `POST /api/support/ask`. The endpoint returned HTTP 200 in **1,362 ms** end to end, with `source=gemini_tools` and `fallback_reason=null`.

The validated exchange used two provider requests. Gemini selected `get_rider`, the server executed it on the authorized snapshot, and Gemini returned a response plan using the tool result. The server answered “Your order has been placed. No rider is currently assigned.” This matched the independently checked PLACED order and its unassigned state. The unpaid order was then cancelled.

This verifies one live rider assignment workflow. Broader provider reliability and typical latency remain unverified.

## Railway dashboard sequence for a new environment

1. Before provisioning, confirm the availability and funding plan below. Use one isolated project and environment. Create the persistent [PostgreSQL service](https://docs.railway.com/databases/postgresql) first. Name it exactly `tomatolive-db`. Verify the volume is mounted at the template's data path, the database is healthy, private DNS is `tomatolive-db.railway.internal` and the internal port is 5432. Keep public networking and TCP proxy off. Configure scheduled backups where available and keep an encrypted export outside the provider. Verify restoration on a disposable database before relying on the backup.
2. Add an empty service named `tomatolive-api`. Before deploying, set its [custom config file](https://docs.railway.com/config-as-code) to `/railway.api.toml`, use repository root as build context, and enter the variables below. Connect the reviewed TomatoLive GitHub revision. Keep automatic deploys off while sequencing releases. Leave Start Command empty to use the Dockerfile. Verify the resolved API pre-deploy command and health path before approving the deployment. Keep public networking off until both services are ready.
3. Deploy the API first. The API [pre-deploy step](https://docs.railway.com/deployments/pre-deploy-command) runs `python -m alembic upgrade 0002_support_provider_attempts` once per API deployment on the private network. Already-applied revisions are skipped. Use a 120-second pre-deploy timeout where available. Never run migrations in the build, worker, or container restart command. Do not launch overlapping releases. For an existing database, first verify its identity, backup and revision. Stop on unknown revisions or drift.
4. Require successful migration logs and HTTP 200 from `/ready` within 120 seconds. Readiness checks connectivity only. In the API service shell, verify `python -m alembic current` reports `0002_support_provider_attempts` and `python -m alembic check` reports no drift. On any failure keep the worker and public domain offline, preserve the volume and diagnose before retrying. Do not automatically downgrade.
5. Add `tomatolive-worker` using the same reviewed revision, root Dockerfile and `/railway.worker.toml`. Set only shared database and worker variables. Configure the Health Command below before starting. Verify no pre-deploy command, public domain or TCP proxy. Start one replica only after step 4. The two services may build independently from the same Dockerfile. Verify their source revisions match.
6. Keep one replica per service. Disable idle sleep for continuous availability. Use [On Failure](https://docs.railway.com/deployments/restart-policy) with 10 retries for both app services and monitor for exhausted restarts. Verify the database service restart policy too. Expose HTTPS only on the API under Settings → Networking → Generate Domain, targeting the assigned port. Record and retain this URL. Check external behavior before submission.

## Service variables

Use Railway's reference editor for both app services. The service name in a reference must match exactly. These are [private DNS](https://docs.railway.com/networking/domains/working-with-domains) and PostgreSQL references, with no public connection string.

| Variable | API and worker |
|---|---|
| `POSTGRES_TARGET` | `railway` |
| `POSTGRES_HOST` | `${{tomatolive-db.RAILWAY_PRIVATE_DOMAIN}}` |
| `POSTGRES_PORT` | `${{tomatolive-db.PGPORT}}` |
| `POSTGRES_DB` | `${{tomatolive-db.PGDATABASE}}` |
| `POSTGRES_USER` | `${{tomatolive-db.PGUSER}}` |
| `POSTGRES_PASSWORD` | `${{tomatolive-db.PGPASSWORD}}` |
| `RAILWAY_DEPLOYMENT_DRAINING_SECONDS` | `20` for SIGTERM handling ([reference](https://docs.railway.com/variables/reference)) |

Railway mode requires encrypted PostgreSQL transport (`sslmode=require`). This alone does not verify the server hostname. Keep the connection on the private network. Do not set `PGSERVICE`, `PGHOSTADDR`, `PGOPTIONS` or a public database URL. The supplied references use the template role. Restrict database access to these two services and review role privileges before any broader use.

**API only**

- Railway supplies `PORT`. The image runs `exec uvicorn app.main:app --host 0.0.0.0 --port "${PORT:-8000}"` through a shell. Keep one Uvicorn process. Local Compose still uses 8000.
- Generate `JWT_SECRET_KEY` once in a password manager from at least 32 random bytes. Store it privately in the API service and retain it across deployments and host changes. Never put secrets in Git, image layers, commands or logs. Keep `JWT_ISSUER=tomatolive`, `JWT_AUDIENCE=tomatolive-api` and `JWT_ACCESS_TTL_SECONDS=86400` stable.
- Set `ENABLE_EVAL_ENDPOINTS=true` only in this evaluation environment. Set `PAYMENT_WEBHOOK_SECRET` privately to the exact evaluator test value from the official brief. Check both before opening access. Use a distinct JWT key. Keep the actor hook available throughout evaluation.
- For deterministic support, set `SUPPORT_PROVIDER=disabled` and leave `SUPPORT_GEMINI_KEY` and `SUPPORT_GEMINI_MODEL` unset. For live tool calling, use `SUPPORT_PROVIDER=gemini`, `SUPPORT_GEMINI_MODEL=gemini-3.1-flash-lite` and a private `SUPPORT_GEMINI_KEY`. Retain `SUPPORT_GEMINI_RPM=12`, `SUPPORT_GEMINI_RPD=400` and `SUPPORT_TIMEOUT_SECONDS=6`. PostgreSQL quota accounting, shared cooldown and fallback apply to live support.

**Worker only**

- Start with `python -m app.modules.dispatch.worker`. Set `DISPATCH_RADIUS_KM=5` and `DISPATCH_HEARTBEAT_PATH=/srv/run/heartbeat` in this service only. The image provides an ephemeral directory writable by UID 10001. No signing or AI credentials are required.
- In Settings → Deploy → [Healthchecks](https://docs.railway.com/deployments/healthchecks), select Health Command and enter `python -m app.modules.dispatch.health`. It requires a successful dispatch iteration within 15 seconds, including an idle database poll. If unavailable, use the same command through host supervision and alert on stale heartbeats. Never publish a worker port.

## Release checks

Monitor API `/health`, database-backed `/ready`, worker progress, database storage, restart counts and usage independently. A successful API probe cannot establish worker health. Verify `/docs` and `/openapi.json`, unauthorized access rejection, actor provisioning and signed payments with synthetic data only. Verify a READY order receives an offer and reaches delivery via the worker.

Test authenticated `GET /api/orders/{id}/track` through the public HTTPS URL. Require an initial snapshot, incremental location and ETA changes, heartbeat during idle periods, terminal delivery and reconnection. Forward the Authorization header on reconnect. Each connection gets a fresh snapshot and ignores Last-Event-ID. Disable intermediary response buffering, caching and compression for SSE. Keep the existing 15-second heartbeat and 300-second stream rotation. Railway's [HTTP limits](https://docs.railway.com/networking/public-networking/specs-and-limits) allow up to 15 minutes with continued transfers. Reconnect on stream closure and verify external delivery timing.

## Availability through January 31, 2027

**Continuity remains an open submission risk.** Verify the actual credit balance, expiration date and projected spend in the dashboard. Assign an operator to monitor the submitted URL, worker heartbeat, backups and usage through January 31. Agree on funded coverage or a tested fallback before the earliest projected interruption. Preserve the public URL and avoid unnecessary redeployments during evaluation.

### Railway trial-to-Free runbook (December 26, 2026)

Hosting is required through **January 31, 2027**. On December 26, 2026, Railway's automated support assistant said that changing plans preserves the existing service domain, but deployments stop at trial expiry until the operator manually activates Free. Plan for downtime. This transition has not been tested on TomatoLive.

1. **Before expiry**, check the Railway dashboard daily for remaining trial credits, recent daily spend and the exact expiry time. Plan around the earlier of projected credit exhaustion and expiry. Record the existing project, environment, API domain and PostgreSQL volume attachment. Confirm a recent restorable backup is available. Check the volume retention deadline and act promptly to avoid data loss after expiry.
2. **After trial expiry**, manually select **Downgrade to Free** in the existing workspace's billing settings. Confirm the active plan and available credits. If the option is missing or the dashboard requires a purchase, stop and contact Railway support.
3. **Recover in place.** Do not delete or recreate any service, detach or replace the persistent volume, or regenerate the public domain. Resume only stopped services using the existing deployments. Start with `tomatolive-db`. Confirm the original volume is mounted, PostgreSQL is healthy and expected data is present. Stop and investigate any mismatch before allowing writes.
4. **Check the API** on the existing `tomatolive-api` service. Resume it if needed. At the [submitted URL](https://tomatolive-api-production.up.railway.app), require HTTP 200 from both `GET /health` and `GET /ready`. Readiness verifies API connectivity to PostgreSQL. Investigate failures before resuming dispatch.
5. **Test the worker on Free.** Resume `tomatolive-worker` if needed. With no new orders for more than five minutes, verify that one worker stays active, its heartbeat advances and PostgreSQL polling continues without errors. Then repeat the [Phase 7C smoke check](#cloud-verification) with synthetic data and an available rider. Verify a READY order receives a worker-generated offer, then accept it and complete delivery.
6. **Continue daily monitoring** through January 31. Check the [Free plan](https://docs.railway.com/pricing/free-plan) monthly allowance, remaining balance and reset date in the dashboard. Services may stop if monthly credits run out before reset. Escalate a projected shortfall while there is still time to arrange approved coverage.

**App Sleeping.** Railway's automated support assistant said inactivity is measured by outbound traffic, including PostgreSQL queries and private-network requests. A service becomes eligible for sleep after at least five minutes without outbound traffic. According to the assistant, regular PostgreSQL polling should keep the worker active. This remains independently unverified on Free. Run step 5 after transition and budget for continued usage even when no orders arrive.

### Cost estimates and fallback hosting

Illustrative aggregate usage for all three services, based on [published rates](https://docs.railway.com/pricing), in USD per 30 days. These are planning assumptions, not measurements.

| Resource | Assumed average or total | Estimated cost |
|---|---|---|
| RAM | 0.5–1.0 GB combined | $5–10 |
| CPU | 0.05–0.20 vCPU combined | $1–4 |
| Volume | 0.5 GB used | $0.075 |
| Public egress | 1–5 GB | $0.05–0.25 |

Estimated total $6.13–14.33 per 30 days before taxes, backups or extra usage. At those rates $5 could last only about 10–24 days. Recalculate from actual metrics after deployment. Monitor daily, set early usage alerts and arrange coverage before either credit or time expires. No purchase or billing activation is authorized. For continuous service, obtain explicit approval for funded always-on hosting before relying on the submitted URL. An in-place plan upgrade on the same Railway project and API service offers the best chance to preserve its domain. Check the URL after any transition.

For a portable fallback, use an approved always-on Docker host. Build one image and run it twice with the API and worker commands above. On an isolated Docker network use a persistent PostgreSQL service named `tomatolive-db`, `POSTGRES_TARGET=local`, `POSTGRES_HOST=tomatolive-db` and `POSTGRES_PORT=5432`. Supply the database name, user and password privately. Publish only the API through an HTTPS proxy supporting unbuffered SSE. Keep the local Compose development port mappings off the public host. Run the pinned migration once as a release task before starting either process. Preserve the same evaluator settings, heartbeat checks, restart supervision and signing key.

If moving hosts, prepare and test the destination first. Use database replication or a coordinated write freeze and verified final backup/restore. Ensure only one writable database and worker set during cutover. A freeze can interrupt availability, so prefer an in-place transition. A provider-assigned Railway URL cannot be moved to another host. If an owned domain is available and supported, use it from submission and switch DNS only after verifying TLS and streaming. Otherwise confirm that the organizer accepts a URL change before moving.
