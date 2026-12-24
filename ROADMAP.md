# TomatoLive delivery plan (IST)

The conservative submission target is December 26, 2026 at 11:59 PM IST. This is a planning target pending final portal confirmation.

| Date | Scope and exit check |
| --- | --- |
| Dec 23 | Phase 1 published. Preserve the original foundation commit and local database volume. |
| Dec 24 | Phase 2B published with identity, evaluation actors, core schema, configuration and isolated migration tests. |
| Dec 24-25 | Phase 2C source reviewed and tested locally for orders, customer idempotency, payment verification, location writes and transactional READY jobs. API image synchronization and live checks await approval. Prepare private deployment settings and migration checks progressively. |
| Dec 25 | Implement durable asynchronous dispatch, capacity reservations, late acceptance handling and PostgreSQL race tests. Follow with authenticated tracking, ETA and grounded AI support. |
| Dec 26 | Exercise 200-order simulation and 300 orders in two minutes with 100 riders. Check queued overflow, zero duplicate assignments and capacity limits. With approval, deploy, test externally and submit early. |
| Dec 27 | Contingency only if the official portal confirms an extension. |

Prioritize mandatory scoring categories. Only consider rate limiting, surge-aware assignment or batching after core acceptance. Keep the live application accessible through January 31, 2027 once deployed. Check funding, backups, monitoring and recovery. No hosting changes have been made.
