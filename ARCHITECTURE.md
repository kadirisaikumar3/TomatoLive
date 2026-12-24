# TomatoLive architecture

## Phase 3 boundary

Solid links describe implemented components. Dashed links show planned work.

```mermaid
flowchart LR
    Client --> API[FastAPI]
    API --> Errors[Request ID and error envelope]
    API --> Actors[Environment-gated actor creation]
    Actors --> JWT[HS256 token issuer]
    Actors --> Sessions[SQLAlchemy session]
    Auth[Reusable bearer and ownership checks] --> Sessions
    Sessions --> DB[(TomatoLive PostgreSQL)]
    Alembic --> DB
    API --> Auth
    Auth --> Orders[Order API]
    Auth --> Locations[Latest rider pings]
    API --> Payments[Signed webhook]
    Payments --> Sessions
    Locations --> Sessions
    Orders --> Sessions
    Orders --> Jobs[READY job in same transaction]
    Jobs --> DB
    Worker[Separate dispatch process] --> DB
    Auth --> Offers[Poll and accept rider offers]
    Offers --> Sessions
    API -.-> Tracking[Realtime tracking]
    API -.-> Support[Grounded support]
```

One API worker runs synchronous handlers in the FastAPI thread pool. Each request gets a short-lived session. The pool allows three persistent connections and one overflow. Local PostgreSQL is restricted to 127.0.0.1 port 5433 or tomatolive-db port 5432 in Compose. Readiness checks connectivity only. Schema checks belong in migration verification.

## Identity and provisioning

The evaluation route permits only customers, restaurants and riders. It generates fresh UUIDs, writes users before profiles, creates capacity slots and initial locations, and signs tokens before transaction exit. Any failed insert or signing failure rolls back the batch. Clients should treat returned tokens as credentials. Evaluation is disabled by default. Enabling it requires a signing key.

The JWT dependency pins HS256 and validates expiry, issuer, audience, issued time, subject, token ID and role. It loads the active user from PostgreSQL and rejects role changes. Rider pings require path ownership and an active rider profile. Order access uses the stored customer, restaurant or live assignment. An operator-provisioned admin can read and cancel orders. There is no password login or implicit admin override.

## Schema and invariants

```mermaid
erDiagram
    USERS ||--o| RIDERS : identifies
    USERS ||--o| RESTAURANTS : identifies
    USERS ||--o{ ORDERS : places
    RESTAURANTS ||--o{ ORDERS : receives
    RIDERS ||--o| RIDER_LOCATIONS : reports
    RIDERS ||--o{ RIDER_SLOTS : has
    ORDERS ||--o{ IDEMPOTENCY_RECORDS : references
    ORDERS ||--o| PAYMENTS : has
    ORDERS ||--o{ PAYMENT_EVENTS : receives
    ORDERS ||--o| DISPATCH_JOBS : schedules
    ORDERS ||--o{ ORDER_EVENTS : records
    ORDERS ||--o{ OFFERS : generates
    RIDER_SLOTS ||--o{ OFFERS : reserves
    RIDER_SLOTS ||--o{ ASSIGNMENTS : occupies
    OFFERS ||--o| ASSIGNMENTS : creates
```

- The shared user/profile key and generated role fields prevent creating rider or restaurant profiles under the wrong role. Orders require a customer role. The latest location has one row per rider with a version and receipt timestamp.
- Money is NUMERIC(14,2). Database timestamps are timezone-aware and application sessions use UTC. Orders constrain the status vocabulary. The service enforces legal transitions and successful payment before acceptance.
- Customer and key form the idempotency primary key. A linked order must belong to the same customer. Payment event IDs are unique. Each order has at most one payment row and one dispatch job. Order event sequence numbers are unique per order.
- Slot numbers start at one and cannot exceed the rider's database capacity. A composite foreign key binds each copy of capacity to its rider. Actor creation initializes every slot. A direct SQL insert of a rider alone does not populate slots.
- Partial unique indexes limit pending offers and active assignments individually to one per order and slot. Assignment references include the original offer, order, rider and slot. An offer cannot be assigned twice.
- A slot may reference a reservation or assignment or neither. Generated live IDs are null for historical rows. Reciprocal composite foreign keys match both directions for live records. Deferred validation permits several updates inside a transaction, while the slot check prevents both pointers from being set together. Replace both pointers in a single update when converting a reservation.
- Migration 0001 creates slots before offers and assignments. It adds the two reverse foreign keys last and removes them first during downgrade. A migration is independent of later ORM changes.

## Assumptions and boundaries

The evaluation contract specifies the three actor groups and rider capacity. Per-request limits, coordinate jitter, identity sharing, decimal precision and token lifetime are implementation choices. Per-request bounds still require deployment-level abuse monitoring. The mock environment must be isolated from real customer data.

## Order transitions

| From | To | Authorized actor and condition |
| --- | --- | --- |
| New | PLACED | Customer creating own order |
| PLACED | ACCEPTED | Owning restaurant after verified payment |
| ACCEPTED | READY | Owning restaurant, queues one job |
| READY | PICKED_UP | Currently assigned rider |
| PICKED_UP | DELIVERED | Currently assigned rider, releases slot |
| PLACED or ACCEPTED | CANCELLED | Owning customer, owning restaurant or admin |
| READY | CANCELLED | Owning restaurant or admin |

All other transitions are rejected. Cancellation policy is a project choice. A paid cancellation marks REFUND_PENDING. No external refund is attempted. Terminal transitions close any job, clear its lease and release pending reservations or active assignments. Rider read access ends with release.

## Transaction boundaries

- The customer and key primary key arbitrates concurrent inserts. Under PostgreSQL READ COMMITTED a losing insert waits, then reads the committed response in a new statement. If the first writer rolls back, the competing insert can win. The SHA-256 fingerprint covers the parsed request including defaults, normalized UUID, two-place quote and sorted JSON keys. Supplying a quote versus omitting it changes the fingerprint. The claim, order, initial event and original snapshot commit together. No key expiry is implemented.
- Status and payment writers lock the same order row before making decisions. Each status change advances the order version and adds one event. READY creates its unique job in the same commit. No HTTP handler searches for riders. Assignment writers take the same order lock first. Rider transitions recheck assignment after acquiring it.
- Verify raw bytes with constant-time digest comparison before parsing payment JSON. A unique event ID and raw payload hash distinguish exact replay from conflicting bytes. An authenticated event for a known order records APPLIED or REJECTED. Only an unpaid PLACED order with an exact amount match can receive its single successful payment. Cancellation first prevents payment. Payment first requires refund handling on cancellation. Invalid signatures and unknown orders create no payment records.
- Rider pings use PostgreSQL UPSERT on the rider primary key. A newer observation advances the version and server receipt time. Initial evaluation rows have no observation timestamp. Optional device times must be newer than 60 seconds ago and at most five seconds ahead of database time. Untimestamped pings use server time, so original device ordering cannot be recovered for delayed packets. The indexed receipt time filters active candidates strictly newer than 60 seconds ago.

## Dispatch and recovery

The worker runs independently of FastAPI. PostgreSQL stores jobs, leases, deadlines, reservations and assignments. One worker executes one operation at a time, using one connection at a time. A second worker can claim other jobs concurrently.

1. A short transaction locks one due QUEUED, RETRY or WAITING_OFFER job, or an abandoned CLAIMED job, using `FOR UPDATE SKIP LOCKED`. Jobs sort by availability and UUID. It commits a new UUID lease token and ten-second deadline. This transaction never requests an order lock.
2. A separate transaction locks order then job and verifies the token, deadline and current order state. A stale owner cannot apply a replaced claim. While this transaction holds the job lock, even a worker observing an expired lease must skip it. An active assignment ends dispatch. An existing pending offer is checked for expiry before any search.
3. Selection joins active users and riders, fresh locations and unoccupied slots. SQL computes great-circle distance from the restaurant with the haversine formula and mean Earth radius 6371.0088 km. It clamps rounding error, handles the date line and includes the radius boundary. This estimates straight-line distance, independent of traffic and delivery coordinates.
4. Offer history defines rounds per order. Eligible riders with fewer prior offers go first, then distance, rider UUID and slot number. A five-second cooldown after expiry avoids immediately reoffering to a lone rider. A moving rider can change rank between queries. The worker locks only one free slot using `FOR UPDATE OF rider_slots SKIP LOCKED`. A contended slot can be skipped even if geographically closer.
5. After locking the slot, the worker checks both occupancy pointers and repeats the selected rider's activity, freshness and radius filters in a new READ COMMITTED statement. This catches movement committed since ranking. Subsequent pings can still change the rider's position. One transaction saves the reservation, PENDING offer and WAITING_OFFER job due at the same exact 30-second deadline. A miss schedules RETRY after 1, 2, 4 then 8 seconds. The counter saturates at four. Slow retries continue while READY so capacity overflow remains recoverable. A successful reservation resets backoff. Due-time ordering and offer history limit repeated work but cannot guarantee a maximum wait under sustained overload.

### Locking and failure cases

- Writers that touch multiple resources lock order, job, then slot before changing the offer or assignment. Capacity lives in slots, so dispatch needs no rider-wide lock. The claim-only transaction has no reverse lock dependency. Expiry commits before another search, avoiding holding two riders' slots across reassignment. Both worker transactions set a two-second lock timeout and five-second statement timeout. These limits apply to individual waits and statements.
- Polling and acceptance require a current rider JWT and path ownership. Polling hides expired offers. Acceptance looks up immutable keys by rider and offer, then locks and rechecks the reservation. PostgreSQL wall time after lock acquisition must be strictly earlier than expiry. At or after the deadline, the API commits EXPIRED, slot release and QUEUED before returning 409. The worker performs the same transition for unanswered offers. Physical release can lag if every worker is stopped.
- Acceptance swaps the two slot pointers in one update, marks the offer ACCEPTED, inserts the assignment and completes the job. Order state stays READY until pickup. Repeated success returns the original assignment ID. Cancellation first invalidates the offer. Cancellation after acceptance releases the assignment and blocks acceptance replays. Delivery and cancellation close the job and release capacity in the order transaction. The shared order lock serializes these decisions. Unique live rows and reciprocal foreign keys guard the final committed state.
- A crash before claim commit leaves the original job. A crash during processing rolls back every occupancy change. The next claimant can replace an abandoned token on lease expiry. A crash after commit leaves durable results. Processing may run again, so uniqueness and state checks protect effects. Idle polling waits 250 ms and SQL errors trigger bounded backoff up to eight seconds. SIGINT and SIGTERM request shutdown after the current iteration. Unexpected process exits require an operator or supervisor to restart the worker.

## Worker operations

Compose runs the API and one worker from the same image. The worker uses a separate command, no published ports, a healthy database dependency and a 20-second shutdown grace period. Only database and dispatch settings reach the worker. After a successful poll or job iteration, the worker replaces its heartbeat on a private 64 KiB tmpfs. Failed transactions leave the prior timestamp untouched. A standard-library module checks freshness without opening a database connection. This proves recent loop progress, including idle operation. It does not establish that every job succeeds. Monitor queue age, repeated errors and unhealthy containers separately.

## Location query limits

The rider primary key bounds storage to one latest row per rider. Each accepted ping also updates the receipt-time index. At five-second intervals, 100 moving riders imply an average of 20 pings per second. This is projected demand. Synchronized pings can arrive in bursts. The index filters by freshness only. Without a spatial index, ranking by distance could require evaluating every online candidate for each order. Measure write latency, query plans and pool contention under simulator load before choosing any additional infrastructure.

## Later phases

At capacity two, 100 riders have at most 200 simultaneous reservations and assignments combined. The 300-order benchmark must check overflow, capacity release, reassignment latency and zero duplicate assignments. The small concurrency smoke test only exercises local correctness.

Tracking, ETA and AI remain planned. Recover realtime streams with snapshots and render AI statements from validated backend facts. Consider a versioned location cache only after measuring a bottleneck. Before deployment, prepare private networking, limited database roles, TLS, worker supervision, health checks and recovery tests.
