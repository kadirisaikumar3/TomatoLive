# TomatoLive delivery plan (IST)

The conservative submission target is December 26, 2026 at 11:59 PM IST. This is a planning target pending final portal confirmation.

| Date | Scope and exit check |
| --- | --- |
| Dec 23 | Phase 1 published. Preserve the original foundation commit and local database volume. |
| Dec 24 | Phase 2B published with identity, evaluation actors, core schema, configuration and isolated migration tests. |
| Dec 24-25 | Phase 2C, Phase 3 and Phase 4 published. Phase 4 images synchronized locally. |
| Dec 25 | Phase 5 support implemented and reviewed locally with simulated provider responses. Live AI and updated runtime verification await separate approval. |
| Dec 26 | Exercise 200-order simulation and 300 orders in two minutes with 100 riders. Check queued overflow, zero duplicate assignments and capacity limits. With approval, deploy, test externally and submit early. |
| Dec 27 | Contingency only if the official portal confirms an extension. |

Prioritize mandatory scoring categories. Only consider rate limiting, surge-aware assignment or batching after core acceptance. Keep the live application accessible through January 31, 2027 once deployed. Check funding, backups, monitoring and recovery. No hosting changes have been made.

## Phase 3 evidence

| Requirement | Implementation and evidence |
| --- | --- |
| M1 and evaluator hooks | Rider JWT, ownership, exact offer list and acceptance routes. API tests cover unauthenticated, wrong-role and cross-rider access. |
| M2 and M6 integration | The evaluation workflow test pays, reaches READY, verifies no inline offers, invokes the worker, accepts concurrently and cancels. Delivery also releases capacity. |
| M3 | Existing PostgreSQL freshness filter, 60-second exclusion and restaurant-based haversine ranking. Tests exercise inactive riders, ties, radius and date-line crossing. |
| M4 and G1 | PostgreSQL race tests exercise distinct connections, movement after ranking, claim loss, interruption, stale offers, slot contention, cancellation and the exact deadline. The review suite passed 118 tests in 30.71 seconds. |
| M5, M7 and G2 | Tracking, ETA, AI support and the 200-order moving-rider simulator remain pending. The separate 100-rider, 300-order, two-minute benchmark remains mandatory. |

The synchronization suite passed 121 tests in 31.57 seconds. Two worker threads handled 12 prepared READY jobs in 0.575 seconds. Four riders at capacity two received eight reservations and four orders remained in RETRY. All eight offers were accepted afterward. Timing excludes setup and acceptance. This measures a small local run only.

## Phase 4 evidence

M5 now has authenticated owner-only SSE, assignment and status updates, location freshness, measured ETA, terminal frames and snapshot recovery. The complete local regression run passed 139 tests in 47.32 seconds, including 18 new tests and existing dispatch and payment coverage. Temporary PostgreSQL schema cleanup assertions passed.

An in-process ASGI smoke test opened 32 concurrent subscriptions across four orders in 0.766 seconds including initial snapshots. After one cancellation committed, a manually triggered batch used one order SELECT and delivered eight terminal frames in 0.023 seconds. Total elapsed time including teardown was 0.854 seconds. Checked-out connections returned to baseline and no subscriptions or histories remained. This excludes normal polling delay from the update measurement and bypasses network and proxy overhead.

### Focused review

After corrections the complete suite passed 149 tests in 43.91 seconds. The 28 tracking cases include blocked delivery, expiry, revocation, ownership transfer, pending admissions, cancellation during SQL, query errors, history isolation, reconnect and coordinate boundaries. The normal one-second sampler opened 32 ASGI streams across four orders in 1.010 seconds. One post-commit SELECT covered all four orders and all eight affected clients received terminal frames within 0.976 seconds of commit. Total elapsed time was 2.059 seconds. The separate manual batch delivered eight frames in 0.030 seconds. Both checks returned pool checkouts to baseline. Timing depends on the polling phase. Neither test includes external networking.

Phase 4 was subsequently synchronized and published at `6608de1`. The verified image contained 43 matching runtime files. A loopback HTTP test in an isolated process verified authorized streaming, reconnection and terminal closure. Persistent signing remains unconfigured. The 200-order moving-rider simulation and separate 100-rider, 300-order two-minute benchmark remain outstanding.

## Phase 5 evidence

The supplied M7 scope includes customer status and delay answers, actual function calling and delay classification. The local implementation includes the Gemini REST exchange, owner-bound tools and a deterministic fallback. No separate authoritative JSON contract was found in the repository. Confirm field compatibility against any additional official evaluator examples before submission.

The complete local regression suite passed 170 tests in 77.77 seconds. The 21 added cases cover authentication and authorization, tool exchange with mocked HTTPS, adversarial arguments and text, response validation, request limits, timeouts and concurrency, status changes, dispatch evidence, stage boundaries, ETA reuse and unavailable facts. PostgreSQL fixtures verified removal of their isolated schemas. Compose configuration validation passed. At that checkpoint the containers still used Phase 4.

The focused review suite passed 179 tests in 54.59 seconds, including 30 support cases. Coverage includes parallel calls with a single first-part signature, malformed and blocked responses, redirected or compressed HTTP, stalled reads, cancellation, authorization changes, timing inconsistencies, cache isolation and question-specific answers. Simulated responses verify the exchange logic. Live model behavior, account access and evaluator compatibility remain unverified.

### Phase 5 synchronization and deferred provider verification

After the 179-test checkpoint, 47/47 runtime files matched and eight HTTP fallback checks passed. Two authorized attempts produced no HTTP status. The second timed out waiting for headers and the support endpoint returned HTTP 200 with deterministic fallback. Two credential-free clients received HTTP 403. Live Gemini function calling remains unverified. Preserve the remaining two attempts and the separate local accounting journal. The previous harness pins the earlier adapter and needs review before reuse.

The PostgreSQL quota change still needs separately approved persistent migration and image synchronization. Phase 6 remains pending, including the 200-order moving-rider simulator and the 300-order, 100-rider two-minute benchmark.

Quota finalization passed 47 focused checks in 25.86 seconds. The full suite recorded 195 passes and one failure in 70.88 seconds. After the approved count correction, the isolated migration round-trip passed in 1.51 seconds. The full regression suite passed all 196 tests in 68.26 seconds with no failures or skips. Persistent migration and Docker synchronization remain pending.
