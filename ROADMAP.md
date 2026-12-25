# TomatoLive delivery plan (IST)

The conservative submission target is December 26, 2026 at 11:59 PM IST. This is a planning target pending final portal confirmation.

| Date | Scope and exit check |
| --- | --- |
| Dec 23 | Phase 1 published. Preserve the original foundation commit and local database volume. |
| Dec 24 | Phase 2B published with identity, evaluation actors, core schema, configuration and isolated migration tests. |
| Dec 24-25 | Phase 2C, Phase 3 and Phase 4 published. Phase 4 images synchronized locally. |
| Dec 25 | Phase 5 published at `f974d2f`. Local migration and image synchronization verified. Live Gemini deferred. |
| Dec 26 | Target early submission. Review the deployed API evidence, remaining gaps, hosting coverage and walkthrough. |
| Dec 27 | Contingency before the stated 11:59 PM IST submission deadline. |

Prioritize mandatory scoring categories. No bonus features are claimed. The deployed application must remain accessible through January 31, 2027.

## Submission checklist

- [x] Public [GitHub repository](https://github.com/kadirisaikumar3/TomatoLive), [API](https://tomatolive-api-production.up.railway.app) and [Swagger UI](https://tomatolive-api-production.up.railway.app/docs). Phase 7A was published at `929fbc4`.
- [x] M1, M2 and M6 implemented. JWT roles, validation, consistent errors, lifecycle rules, idempotency and payment verification have automated coverage. [Cloud checks](DEPLOYMENT.md#cloud-verification) exercised the paid order path, replay protection and ownership rejection.
- [x] M3–M5 implemented. PostgreSQL stores current locations and dispatch jobs. A separate worker manages offers and capacity. Customer SSE showed moving locations and changing ETA. G1 race tests and the G2 simulator are included.
- [ ] Disclose the [benchmark limitations](README.md#local-benchmark-results). The 300-order run missed the deadline and failed to drain. Five-second location cadence and tracking latency targets were missed at scale. Standalone production throughput remains unverified.
- [x] M7 evidence includes deterministic status and delay answers and [one live Gemini rider assignment query](DEPLOYMENT.md#live-gemini-verification). Broader provider reliability, positive delay classification in the cloud and official evaluator compatibility remain unverified. Do not claim live AI answers.
- [ ] Compare the official unlock time with GitHub creation on December 23, 2026 at 21:51 IST. The repository must have been created after unlock.
- [ ] Confirm [hosting continuity](DEPLOYMENT.md#availability-through-january-31-2027), including credits, worker supervision and backups.
- [ ] Publish the Gemini documentation update, check the public links and submit before the portal deadline. Prepare to explain slot locking, late acceptance and location write costs.

## Submission details

- Project name — TomatoLive
- GitHub repository — <https://github.com/kadirisaikumar3/TomatoLive>
- Live application — <https://tomatolive-api-production.up.railway.app>

### Three-line submission description

TomatoLive tracks orders from signed payment to delivery using FastAPI and PostgreSQL.<br>
A dedicated worker reserves rider capacity while customers follow live locations and changing ETAs over SSE.<br>
Gemini calls read-only tools to answer order questions, with deterministic fallback grounded in the same verified facts.

## Phase 3 evidence

| Requirement | Implementation and evidence |
| --- | --- |
| M1 and evaluator hooks | Rider JWT, ownership, exact offer list and acceptance routes. API tests cover unauthenticated, wrong-role and cross-rider access. |
| M2 and M6 integration | The evaluation workflow test pays, reaches READY, verifies no inline offers, invokes the worker, accepts concurrently and cancels. Delivery also releases capacity. |
| M3 | Existing PostgreSQL freshness filter, 60-second exclusion and restaurant-based haversine ranking. Tests exercise inactive riders, ties, radius and date-line crossing. |
| M4 and G1 | PostgreSQL race tests exercise distinct connections, movement after ranking, claim loss, interruption, stale offers, slot contention, cancellation and the exact deadline. The review suite passed 118 tests in 30.71 seconds. |
| M5, M7 and G2 | These were pending at Phase 3. See the later evidence below for tracking, AI support and simulator results. |

The synchronization suite passed 121 tests in 31.57 seconds. Two worker threads handled 12 prepared READY jobs in 0.575 seconds. Four riders at capacity two received eight reservations and four orders remained in RETRY. All eight offers were accepted afterward. Timing excludes setup and acceptance. This measures a small local run only.

## Phase 4 evidence

M5 now has authenticated owner-only SSE, assignment and status updates, location freshness, measured ETA, terminal frames and snapshot recovery. The complete local regression run passed 139 tests in 47.32 seconds, including 18 new tests and existing dispatch and payment coverage. Temporary PostgreSQL schema cleanup assertions passed.

An in-process ASGI smoke test opened 32 concurrent subscriptions across four orders in 0.766 seconds including initial snapshots. After one cancellation committed, a manually triggered batch used one order SELECT and delivered eight terminal frames in 0.023 seconds. Total elapsed time including teardown was 0.854 seconds. Checked-out connections returned to baseline and no subscriptions or histories remained. This excludes normal polling delay from the update measurement and bypasses network and proxy overhead.

### Focused review

After corrections the complete suite passed 149 tests in 43.91 seconds. The 28 tracking cases include blocked delivery, expiry, revocation, ownership transfer, pending admissions, cancellation during SQL, query errors, history isolation, reconnect and coordinate boundaries. The normal one-second sampler opened 32 ASGI streams across four orders in 1.010 seconds. One post-commit SELECT covered all four orders and all eight affected clients received terminal frames within 0.976 seconds of commit. Total elapsed time was 2.059 seconds. The separate manual batch delivered eight frames in 0.030 seconds. Both checks returned pool checkouts to baseline. Timing depends on the polling phase. Neither test includes external networking.

Phase 4 was subsequently synchronized and published at `6608de1`. The verified image contained 43 matching runtime files. A loopback HTTP test in an isolated process verified authorized streaming, reconnection and terminal closure. Persistent signing was unconfigured at that checkpoint. Phase 6 covered the two larger workloads.

## Phase 5 evidence

The supplied M7 scope includes customer status and delay answers, actual function calling and delay classification. The local implementation includes the Gemini REST exchange, owner-bound tools and a deterministic fallback. No separate authoritative JSON contract was found in the repository. Confirm field compatibility against any additional official evaluator examples before submission.

The complete local regression suite passed 170 tests in 77.77 seconds. The 21 added cases cover authentication and authorization, tool exchange with mocked HTTPS, adversarial arguments and text, response validation, request limits, timeouts and concurrency, status changes, dispatch evidence, stage boundaries, ETA reuse and unavailable facts. PostgreSQL fixtures verified removal of their isolated schemas. Compose configuration validation passed. At that checkpoint the containers still used Phase 4.

The focused review suite passed 179 tests in 54.59 seconds, including 30 support cases. Coverage includes parallel calls with a single first-part signature, malformed and blocked responses, redirected or compressed HTTP, stalled reads, cancellation, authorization changes, timing inconsistencies, cache isolation and question-specific answers. Simulated responses verify the exchange logic. These simulations did not verify live model behavior, account access or evaluator compatibility.

### Phase 5 synchronization and deferred provider verification

After the 179-test checkpoint, 47/47 runtime files matched and eight HTTP fallback checks passed. Two authorized attempts produced no HTTP status. The second timed out waiting for headers and the support endpoint returned HTTP 200 with deterministic fallback. Two credential-free clients received HTTP 403. Live function calling was still unverified at this checkpoint. Two attempts remained in the separate local accounting journal. The previous harness pins the earlier adapter and needs review before reuse.

Phase 5 was published at `f974d2f`. The binary backup passed archive listing verification. The persistent database reached `0002_support_provider_attempts`, all 50 runtime files matched and the API and worker synchronized.

Quota finalization passed 47 focused checks in 25.86 seconds. The full suite recorded 195 passes and one failure in 70.88 seconds. After the approved count correction, the isolated migration round-trip passed in 1.51 seconds. The full regression suite passed all 196 tests in 68.26 seconds with no failures or skips. These regression results predate the successful persistent migration and Docker synchronization.

## Phase 6 gates

- 6A simulator implemented. The 15 focused tests and 80 selected regressions passed. The G2 deadline adjustment passed its preset check.
- 6B smoke passed with 30 deliveries from 30 orders and 10 riders.
- 6C saturation failed. Of 300 orders, 238 reached READY, 196 had assignments and four had pending reservations. Location p95 reached 460.68 ms against a 250 ms internal target. The cause of the latency remains unresolved.
- 6C.2 through 6C.4 corrected scheduling and measurement. The 20-rider check passed. The full retest reached 300 READY, 200 assigned and 100 recoverable overflow orders. Dispatch safety passed, but the driver missed 34.9% of location ticks.
- 6C.5 and 6C.6 retained eight permits after the 16-permit comparison reduced throughput and worsened location cadence.
- 6D failed the 120-second deadline and drainage checks. The cutoff snapshot showed 145/300 delivered and 34 outstanding jobs. The driver missed 50.5% of location ticks.
- 6E delivered 200/200 in 133.22 seconds with zero audited correctness violations. Offer expiry, offline recovery, SSE and dynamic ETA were observed. Missed ticks reached 27.9% and tracking p95 was 6.86 seconds.
- 6F regression passed all 225 tests in 190.58 seconds. The regression suite uses small fixtures. The Phase 6D deadline failure remains open.
- All planned local workloads are complete. Standalone production throughput remains unverified. See [local benchmark results](README.md#local-benchmark-results).
- Deployment and single-order cloud checks followed in Phase 7. A subsequent [live Gemini check](DEPLOYMENT.md#live-gemini-verification) verified one workflow. Production optimization remains a separate decision.
