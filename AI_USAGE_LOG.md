# AI usage log

## December 23, 2026 - Phase 1

The developer provided scope, technology choices, deadlines, isolation constraints and a follow-up requiring port and syntax checks. OpenAI Codex inspected the initial repository (only an untracked .gitignore), wrote the application, configuration validation, session dependency, tests, Docker files, documentation and ignore rules. Codex used pip to resolve and freeze dependencies, ran Alembic init and adapted its environment to share the application engine.

Codex chose one Uvicorn worker with synchronous route handlers and a small connection pool for the available memory. Separate health and readiness routes distinguish process availability from database connectivity. A local address allowlist guards against accidental use of the occupied host port. Empty domain packages defer business assumptions until review of the official brief.

Validation performed by Codex in the local workspace:

- Checked Windows listeners before startup, verified Git ignores .env, generated private local settings, validated Compose quietly and started only the TomatoLive project.
- pip check passed. The initial ten tests passed with a Starlette test client deprecation warning. Codex replaced that adapter with HTTPX ASGITransport and reran pytest on Python 3.13.3. All ten passed in 1.95 seconds without warnings. The database failure case uses a simulated error.
- Both Compose services reported healthy. The API used Python 3.13.18 and UID 10001. No .env files were found under /srv. Root, health, readiness, Swagger, ReDoc and OpenAPI returned HTTP 200. Readiness used real PostgreSQL.
- Alembic upgrade head ran inside Compose and host alembic check detected no pending changes. There are no domain revisions to exercise yet.

No competition brief was supplied. No Gemini integration, paid API call, Railway deployment, Git commit or push was performed. Human review is pending.

## Phase 1 pre-commit review

Codex reused the existing virtual environment, reran pytest and reviewed the proposed Git files. Codex removed a machine-specific path from the PowerShell setup, extended secret exclusions and narrowed the Docker migration file selection. The initial build results above precede these ignore rule changes.

After the image check identified two unnecessary migration files, Codex corrected .dockerignore and verified all 17 expected application files in the rebuilt image. The developer authorized the Phase 1 commit and subsequent GitHub push. The checkpoint is 5451faee3d386bdee25cc263718c8e5c2deb3b2f.

## December 24, 2026 - Phase 2A and 2B

The developer supplied the official brief, approved a scoped plan and clarified capacity, recovery and evaluation safeguards. Codex mapped requirements to the existing foundation, checked PyJWT documentation, wrote the model definitions and generated a standalone Alembic revision offline. Codex implemented the evaluation route, JWT and authorization dependencies, operator provisioning, validation and sanitized API errors. Codex added unit and PostgreSQL integration tests, updated the readiness regression expectation for the new error envelope and revised the documentation.

The slot design uses deferred reciprocal foreign keys so that pending offers and active assignments must each reference their slot in both directions at commit. Capacity slots and per-request evaluation limits are design choices. Dispatch and payment behavior remain out of scope.

Static checks included Python parsing, offline upgrade and downgrade SQL rendering, migration dependency order, PowerShell example parsing, Compose configuration validation and a local password scan. Offline SQL rendering does not exercise a PostgreSQL server. No Gemini calls or deployment were made.
Offline pytest ran six tests for migration ordering, TTL bounds, secret separation, redaction and evaluation defaults. All six passed in 2.01 seconds. Pytest warned that the sandbox prevented a cache write.

After approval, Codex verified the official PyPI release and installed only PyJWT 2.15.1 in the project virtual environment. The first download was blocked by the sandbox. The approved retry succeeded and pip check found no broken requirements.

Codex moved the schema cleanup assertion into the fixture's finally block and added a deliberate database error test. The fixture checks the connected host, port and database before creating a UUID-named schema. The search path contains only that schema. Both normal rollback and the failure case checked that the schema disappeared.

The complete approved pytest run passed 67 tests in 10.42 seconds, including all ten foundation cases, 18 identity tests, six offline checks, 14 evaluation and provisioning tests and 19 database tests. Pytest reported no failures, skips or warnings with warning details disabled. The official example produced 205 verified identities and 200 slots in the test transaction. Alembic upgrade, downgrade, re-upgrade and metadata comparison ran on real PostgreSQL. No persistent schema migration or Docker service change was made.

## Phase 2B infrastructure and pre-commit review

Following separate approvals, Codex verified the Phase 2B image against 30 runtime files and applied revision `0001_identity_core` to the persistent TomatoLive database. Alembic reported no pending changes. The public schema contained the revision table and 13 empty domain tables.

Docker could not resolve the original Phase 1 image ID for tagging. Codex built `tomatolive-api:phase1-rollback` from an in-memory archive of Phase 1 commit `5451faee3d386bdee25cc263718c8e5c2deb3b2f`. All 19 runtime files matched the archive. Compared with the intended 17-file manifest, it included the committed migration README and empty .gitkeep. Seven required files differed from their Git blobs solely by LF-to-CRLF conversion. The developer accepted this source-equivalent rebuild. It has a different image ID and does not reproduce the original image byte for byte.

The recovered image imported and started version 0.1.0 in a read-only, network-disabled container using synthetic settings. The original running Phase 1 service verified readiness against the migrated database. The recovered container never connected to that database. Recovery preserved the verified Phase 2B image.

With approval, Codex recreated only the API using the existing Phase 2B image. Both services were healthy. PostgreSQL retained its identity, start time, volume, network and migration revision. Health, readiness, Swagger UI and OpenAPI returned 200. Version 0.2.0 exposed the evaluation operation in OpenAPI while returning 404 at runtime, including for a valid zero-actor request. Error responses carried matching request IDs.

The final pre-commit review recorded 67 passes in 6.07 seconds with zero failures and zero skips. It identified two documentation issues. OpenAPI still described the default FastAPI validation error, and this log ended before the infrastructure work. Codex appended this chronology and added a shared Pydantic error envelope and request ID header to the applicable 404, 422 and 503 response declarations. Four regression cases compare OpenAPI and runtime responses. Runtime handlers were unchanged. The running image predates the OpenAPI correction.

After these corrections, one full run passed 71 tests in 6.13 seconds with zero failures and zero skips. PostgreSQL integration tests used the existing temporary schemas and rollback checks.

## Phase 2C development

The corrected Phase 2B API image was subsequently synchronized and verified. Phase 2B commit `11cd82ecee08fa044b2cd34522cd1777b32f53ff` was pushed to main. The existing containers were started after the break and the startup checks passed.

Codex reviewed the existing schema and generated FastAPI order, status, payment and rider routes, authorization checks, transaction logic, configuration, tests and documentation. The existing schema supports these changes. Project choices include a single mock meal price, the cancellation policy, webhook freshness tolerance and optional location observation times. A READY order creates a job. Dispatch selection and offer handling remain future work.

Codex added real PostgreSQL tests with independent sessions and a transaction barrier in an isolated schema. The first focused run passed 14 tests in 7.94 seconds. After further coverage, the full suite passed 88 tests in 16.75 seconds with no failures or skips. This run exercised the application in process and checked test schema removal. It did not measure production throughput or test a rebuilt API image. No persistent migration, deployment or external AI request was performed.

## Phase 2C pre-commit review

Codex reproduced a precision issue in optional JSON quotes before fingerprinting. Server prices and signed payment amounts already used decimal arithmetic. The correction compares the quote with the original decimal input and rejects duplicate JSON keys. The review also centralized transition checks and documented the allowed status values in OpenAPI.

Regression checks cover 144 role and state combinations, the exact 60-second offline cutoff, ambiguous input and the API contracts. The full PostgreSQL-backed suite passed 91 tests in 12.81 seconds with no failures or skips. Both schema cleanup checks passed. API image synchronization and live verification remain pending.

## Phase 3 dispatch

Phase 2C image synchronization and publication subsequently completed at commit `d62fff46cfc822402bb39c2310910106ed6305e8`. Codex checked that checkpoint and the running services, reviewed migration 0001 and reused the existing PostgreSQL tables. It generated the standalone worker, SQL distance ranking, lease and reservation transitions, rider routes, configuration, documentation and integration tests. The developer required PostgreSQL authority, separate asynchronous execution, capacity safety and strict deadline enforcement.

The first focused run passed nine tests in 9.85 seconds. An expanded run passed 16 tests in 15.91 seconds. Its two-thread smoke test processed 12 jobs in 0.437 seconds. Subsequent changes included capped retry counters, shared freshness filtering, additional recovery cases and an evaluation-to-cancellation test.

After interruption, the full-suite result was unavailable. Codex found the README contained only zero bytes and reconstructed it from the published file and the Phase 3 additions. A resumed run reported 36 passes and 74 setup errors because the dedicated database was stopped. Codex started the existing TomatoLive database container only. One test schema existed before the successful rerun and remained afterward. It was left untouched. The new fixtures verified removal of their own schemas.

The final suite passed 110 tests in 25.35 seconds with no failures or skips. Two worker threads processed 12 prepared jobs in 0.550 seconds, reserving eight slots and deferring four orders. Eight subsequent acceptances succeeded without exceeding two assignments per rider. This exercise used independent PostgreSQL transactions and excluded acceptance time from the measurement. The official load benchmark, production process supervision and live image verification remain pending. No persistent migration, new dependency, Redis, deployment or paid API call was required.

## Phase 3 pre-commit review

Codex compared the reconstructed README against the Phase 2C commit and reviewed the dispatch paths and PostgreSQL constraints. Read-only catalog checks found one pre-existing race-test schema consistent with the isolated fixture. Its exact origin was unconfirmed. No other TomatoLive client connection was observed. The schema remained untouched.

A new test moved a rider outside the radius on another connection after slot ranking. It reproduced an incorrect reservation before the fix. The worker now rechecks eligibility after locking the slot and applies lock and statement timeouts during claims as well as processing. Eight added test cases cover this race, timeout settings, skipped locks, acceptance rollback, concurrent expiry and cancellation, and overflow recovery after delivery.

The full review run passed 118 tests in 30.71 seconds with zero failures or skips. Its two-worker smoke run dispatched 12 prepared jobs in 0.550 seconds. Eight reservations were accepted afterward and four jobs remained in retry. Cleanup checks passed. Docker synchronization and the competition workload remain pending.

## Phase 3 Docker synchronization

Codex preserved the Phase 2C rollback image, configured one Compose worker using the API image and added a standard-library progress probe. Three new tests cover idle and working iterations, stale or invalid timestamps and failed polls. The isolated suite passed 121 tests in 31.57 seconds with no failures or skips. The bounded smoke run processed 12 jobs in 0.575 seconds with eight reservations and four retries. Acceptance followed separately.

One build produced 40 matching runtime files including the new health module. Local checks verified both services, unauthorized offer requests, disabled evaluation, heartbeat progress, clean worker exit and restart. The existing PostgreSQL container, public schema metadata and business counts were unchanged. The pre-existing test schema remained untouched. No competition-scale benchmark or cloud deployment was performed.

## December 24, 2026 - Phase 4 local implementation

The developer approved customer tracking and dynamic ETA after startup verification. Codex implemented the async SSE response, extracted the existing authentication logic to reuse verified token expiry, and added owner-filtered snapshots and one batched PostgreSQL sampler per API process. Assignment acceptance can leave the order version unchanged, so full snapshots include the assignment ID and location version. The service coalesces pending state per subscriber and reconnects from current state without replay.

Codex chose a bounded in-memory history of up to 16 samples per watched order and active assignment because the database keeps only the latest ping. This avoids a schema change. The speed thresholds and sampling interval are engineering assumptions pending workload measurements. Missing or unreliable inputs produce null estimates. Codex documented the event contract, restart behavior and straight-line travel limitations.

The initial focused test collection exposed duplicate test module names. Codex renamed the unit module, ran 16 focused tests successfully, added deactivation and blocked-send coverage and ran the complete suite. All 139 tests passed in 47.32 seconds. The 32-stream, four-order ASGI smoke run opened in 0.766 seconds, delivered eight cancellation frames from one manual batch in 0.023 seconds and finished in 0.854 seconds with no pool checkout increase. Integration fixtures verified their own temporary schema removal. A final read-only check found one remaining test schema, public revision 0001_identity_core, the original volume and three healthy services. The unidentified schema was left alone.

No new dependencies, persistent migrations, image rebuilds, publication or deployment were performed. Docker still serves Phase 3. Focused review and competition-scale validation remain outstanding.

## December 24, 2026 - Phase 4 focused pre-commit review

Codex inspected the changed source, tests and documentation. The initial implementation could send an already captured frame after detecting revocation, and its thread could retain a session after cancellation released the tracking lock. Codex added revocation and expiry checks during sends, protected terminal queue entries and kept the lock until database work drains. The request ID middleware now forwards ASGI sends directly so server backpressure falls within the send timeout. Tracking query timeouts include the active user lookup. Tests exercised a blocked ASGI sender, a real ownership transfer, cancellation during admission and polling, and a PostgreSQL statement failure.

Codex added coordinate validation and geographic boundary cases, a 30-second bounded reconnect cache and validated process settings. A 300-stream default covers one slot per workload order on paper. A 300-second rotation avoids compulsory churn during a two-minute arrival window. Neither choice establishes competition capacity.

The first latency probe counted the cancellation writer's order lookup. Codex restricted query counting to the post-commit polling window. The corrected focused suite passed 28 tests. The full suite passed 149 tests in 43.91 seconds. During that run normal polling delivered eight terminal frames in 0.976 seconds after commit using one batch for four orders and 32 subscribers. The separate manual batch took 0.030 seconds. No pool checkout increase remained. Both runs used in-process ASGI and isolated PostgreSQL schemas. The pre-existing schema identity, public revision, mounted volume and service health were unchanged. Docker synchronization, publication, deployment and Phase 6 benchmarking remain pending.

## December 24, 2026 - Phase 5 local implementation

Following Phase 4 publication the developer authorized M7 implementation and local testing. Codex reviewed the repository and Google model and API documentation. The supplied M7 route and goals were available, but no independent JSON field specification was found. Codex chose order_id and question, a structured facts object and explicit source and fallback fields.

Codex implemented a fixed-host Gemini REST adapter with standard-library HTTPS. Gemini selects zero-argument tools and orders verified explanations. The backend authorizes reads, computes delay indicators and renders the final sentences after checking current facts again. Codex chose restricted English vocabulary to minimize transmitted user data, bounded concurrency and a two-turn exchange. These limit expressiveness and may increase fallback frequency. The four stage thresholds are configurable assumptions. A stale position is a separate signal. The only specific dispatch failure projected is a boolean for the stored no-slot retry. A short-lived cache and copies of compatible Phase 4 observations support ETA questions without a live stream or a new schema.

Codex wrote deterministic tests with a mocked HTTPS connection and isolated PostgreSQL fixtures. An initial privacy assertion matched a word in the fixed instructions. The corrected assertion inspects message contents and tool exchanges. The complete suite passed 170 tests in 77.77 seconds. Compose configuration validation passed. No real provider request, credential configuration, dependency installation, persistent migration, image rebuild, Git publication or Phase 6 work was performed. Live Gemini behavior and cost remain unverified.

## December 24, 2026 - Phase 5 focused pre-commit review

Codex compared the REST exchange with Google documentation on model support, signatures, function responses and structured output. The review found acceptance of a missing first signature, a possible provider slot retained by a slow blocking read, insufficient checks of model response shape, lost question meaning and unnecessarily broad fallback answers. Codex switched to cancellable asyncio TLS with the already pinned h11 parser, added rolling process and customer budgets, checked authorization before releasing tool results and limited the final JSON topic choices to validated tools. The default deadline remains six seconds pending live measurements. Optional configuration placeholders were added to the example environment file only.

Codex corrected classification chronology, cache cleanup and handling of negation, uncertainty, movement and timing. The first focused run caught rejection of the short question "When?" and Codex restored recognition of short timing questions. Simulated wire responses tested parallel calls, rejection of invalid signatures, blocked results, redirects, oversized or compressed bodies, stalled connections and ownership or credential changes. The full suite passed 179 tests in 54.59 seconds. No real provider request was made. The proposed live verification plan remains unexecuted.

## December 24, 2026 - Phase 5 synchronization and request accounting

After the 179-test review, the Phase 5 Docker synchronization matched 47/47 runtime files and passed eight HTTP fallback checks. The user ran two manual isolated attempts. Neither received an HTTP status. The first ended near six seconds. The second reached the response-header wait and timed out near 30 seconds. The API returned HTTP 200 with source fallback and reason timeout. Both runs reported temporary table cleanup. Credential-free curl and Python GETs received HTTP 403. Live Gemini function calling remains unverified.

Codex implemented separate PostgreSQL charges for each turn, a shared cooldown, bounded pruning and numeric token observation. The original six-second production timeout and disabled default remain. The focused suite passed 47 tests in 25.86 seconds with synthetic data and simulated HTTPS. No live attempts were used for quota testing.

The single full regression run finished with 195 passes and one failure in 70.88 seconds. The existing migration round-trip test expects 14 tables including Alembic. The added table raises the count to 15. That assertion was outside the approved file inventory and was left unchanged. The new isolated upgrade, metadata comparison and downgrade with synthetic business records passed. No persistent migration or image update was performed.

With approval, Codex changed only the expected table count in the schema test from 14 to 15. All 14 previous tables including alembic_version remain expected, with support_provider_attempts added. The isolated round-trip passed in 1.51 seconds, including downgrade, re-upgrade and metadata comparison. The subsequent full suite passed 196 tests in 68.26 seconds with no failures or skips. The public revision remained 0001_identity_core and the pre-existing test schema inventory matched before and after. No additional Gemini requests were made.

## Phase 5 completion and Phase 6A simulator

Following the 196/196 regression checkpoint, the approved PostgreSQL custom archive was created and its listing verified without a restore. Revision `0002_support_provider_attempts` was applied to TomatoLive. The rebuilt image matched all 50 expected files. The API and worker were synchronized and disabled-provider fallback was verified with temporary records. Phase 5 was published at `f974d2fc64a138d8278ae0df11380d6ed6b9aee4`. Live Gemini function calling remains unverified.

Codex added the isolated loopback simulator, seeded workload presets, real dispatch loop, SQL observations and focused tests. The expanded suite passed 15 tests in 98.92 seconds, including small isolated HTTP trials, a deliberate deadline, real offer expiry, offline recovery and SSE updates. The actor, workflow, dispatch and tracking suites passed 80 tests in 52.93 seconds. The G2 preset deadline was subsequently increased to 180 seconds to leave room for the last arrival, polling, expiry and delivery. Its updated preset check passed in 0.79 seconds. The throughput preset retains 120 seconds. These are test durations only. No Phase 6B or competition-sized run was performed.


## Phase 6B through 6C.2

The isolated smoke run delivered 30 of 30 orders in 21.4185 seconds. The original 120-second saturation run failed. It recorded 300 creations, 294 applied payment events, 293 webhook acknowledgements, 238 READY orders, 196 assignments and four reservations. The 62 incomplete lifecycles were consistent with upstream backlog. The earlier observer also encountered UndefinedTable during teardown. These measurements do not establish the cause of the location latency or prove throughput at competition scale.

Codex added bounded weighted admission, full-rider discovery suppression, cadence and timing instrumentation, separate payment and job diagnostics, a consistent cutoff audit, post-shutdown reconciliation and guarded teardown. All 15 original simulator cases and 14 new cases passed across two runs. The first stopped after 27 passes and one test-double failure in 98.28 seconds. The fake join did not accept the timeout keyword. After correcting that test double, the timeout and remaining concurrent snapshot checks passed in 2.08 seconds. The existing actor, workflow, dispatch and tracking suites passed 80 tests in 44.49 seconds. Only tiny simulator fixtures ran during this correction. Performance validation and the full saturation retest await approval.

## Phase 6C.3 through 6F

Codex ran the approved isolated workloads and compared the saved reports. After the 20-rider check, full saturation reached 300 READY orders, 200 assignments and 100 recoverable overflow jobs. The 16-permit experiment lowered throughput and increased missed ticks. Eight permits remain the default.

The 120-second throughput run failed deadline and drainage checks. The audit counted 145/300 deliveries, the client acknowledged 144 and 34 jobs remained. G2 delivered 200/200 in 133.22 seconds with zero audited correctness violations. The ignored offer expired, the silent rider recovered after going offline and eight SSE streams ended with delivery. The streams recorded 23 location changes and 15 ETA changes. Both runs missed scheduled five-second pings and G2 tracking p95 reached 6.86 seconds.

For Phase 6F, Codex reviewed the saved evidence, updated documentation and ran the full isolated regression suite once. All 225 collected tests passed in 190.58 seconds with no failures or skips. No benchmark was repeated. Standalone production throughput and live Gemini function calling remain unverified.

## Phase 7 deployment and Phase 8A submission review

Codex prepared the Docker port and heartbeat settings, private PostgreSQL validation, Railway service configurations and deployment guide. All 116 selected tests passed in 15.62 seconds, including 15 new deployment checks. Phase 7A was published at `929fbc4`. The user deployed the services on Railway and confirmed that Gemini was disabled.

Codex ran two bounded [cloud checks](DEPLOYMENT.md#cloud-verification) with synthetic data. Phase 7C exercised payment replay protection, background dispatch, authenticated tracking, changing ETA and delivery. Phase 7D verified grounded fallback answers, repeatable ETA, a no-delay classification and rejection of another customer. Both orders reached delivery. Neither check called Gemini or established production throughput.

For Phase 8A, Codex compared the official brief with the implementation and saved evidence, verified public GitHub metadata and prepared the submission checklist and description. The review retained the failed throughput result, cadence and latency limitations, unverified live tool calling and the January hosting risk. No workloads or provider requests were repeated.

## Final live Gemini verification

Codex sent one synthetic rider assignment question to the public support endpoint. The [verified exchange](DEPLOYMENT.md#live-gemini-verification) used two provider requests and executed `get_rider`. HTTP 200 arrived in 1,362 ms with `source=gemini_tools` and `fallback_reason=null`. The answer matched the placed order with no assigned rider. Codex cancelled the unpaid order. This single workflow does not establish broader provider reliability. The subsequent documentation review used the recorded result without additional provider calls.

## December 26, 2026 — Railway hosting continuity

Codex added a [trial-to-Free runbook](DEPLOYMENT.md#railway-trial-to-free-runbook-december-26-2026) based on Railway's automated support guidance. It covers credit monitoring, manual downgrade, recovery of the existing services with the same URL and database volume, and API, database and dispatch checks. It records downtime and credit exhaustion risks through January 31, 2027.

Using the user's summary of Railway's automated support response, Codex documented domain preservation, the deployment pause at trial expiry and how private PostgreSQL polling affects App Sleeping. The runbook includes a post-transition worker test because behavior on Free remains unverified.

Codex reviewed the documentation diff and ran `git diff --check`. No Railway settings changed, no deployment was triggered and no live transition or smoke check was performed.
