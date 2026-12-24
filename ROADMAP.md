# TomatoLive delivery plan (IST)

The conservative submission target is December 26, 2026 at 11:59 PM IST. This is a planning target pending final portal confirmation.

| Date | Scope and exit check |
| --- | --- |
| Dec 23 | Phase 1 published. Preserve the original foundation commit and local database volume. |
| Dec 24 | Phase 2B published with identity, evaluation actors, core schema, configuration and isolated migration tests. |
| Dec 24-25 | Phase 2C and Phase 3 published. Phase 4 customer tracking and ETA implemented and tested locally. Focused review complete. Image synchronization awaits approval. |
| Dec 25 | Grounded AI support remains separate upcoming work. Prepare private deployment settings and migration checks progressively. |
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

The next gate is separately approved Docker image synchronization. Image synchronization, real network streaming, the 200-order moving-rider simulation and the separate 100-rider, 300-order two-minute benchmark remain outstanding. Measure admission delay, polling latency, ETA availability and pool contention under load. M7 remains separate.
