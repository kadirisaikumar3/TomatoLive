# TomatoLive architecture

## Phase 2C boundary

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
    Worker[Dispatch worker] -.-> DB
    API -.-> Redis[Location index and notifications]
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
- Status and payment writers lock the same order row before making decisions. Each status change advances the order version and adds one event. READY creates its unique job in the same commit. No HTTP handler searches for riders. Future assignment writers must take the same order lock first. Rider transitions recheck assignment after acquiring it.
- Verify raw bytes with constant-time digest comparison before parsing payment JSON. A unique event ID and raw payload hash distinguish exact replay from conflicting bytes. An authenticated event for a known order records APPLIED or REJECTED. Only an unpaid PLACED order with an exact amount match can receive its single successful payment. Cancellation first prevents payment. Payment first requires refund handling on cancellation. Invalid signatures and unknown orders create no payment records.
- Rider pings use PostgreSQL UPSERT on the rider primary key. A newer observation advances the version and server receipt time. Initial evaluation rows have no observation timestamp. Optional device times must be newer than 60 seconds ago and at most five seconds ahead of database time. Untimestamped pings use server time, so original device ordering cannot be recovered for delayed packets. The indexed receipt time filters active candidates strictly newer than 60 seconds ago. This query prepares the candidate set only. Distance ranking, capacity selection and load benchmarks are pending.

## Location query limits

The rider primary key bounds storage to one latest row per rider. Each accepted ping also updates the receipt-time index. At five-second intervals, 100 moving riders imply an average of 20 pings per second. This is projected demand. Synchronized pings can arrive in bursts. The index filters by freshness only. Without a spatial index, ranking by distance could require evaluating every online candidate for each order. Measure write latency, query plans and pool contention under simulator load before choosing any additional infrastructure.

## Later phases

PostgreSQL remains authoritative for orders, payments, assignments and capacity. At capacity two, 100 riders have at most 200 occupied slots. Queue overflow orders durably. Lock order, job, rider, slot, offer and assignment consistently. Commit expired reservation release and requeue before returning a rejection. Dispatch races still need separate tests.

Version Redis writes, reject stale updates and repopulate missing cache entries from PostgreSQL. Recover realtime streams with snapshots. Render AI statements from validated backend facts. Before deployment, add an explicit cloud configuration separate from the local allowlist, private networking, limited database roles, TLS, health checks and recovery tests. No worker, Redis or AI service is running as part of this phase.
