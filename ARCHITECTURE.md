# TomatoLive architecture

## Application boundary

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
    Auth --> Tracking[Customer SSE and travel estimates]
    Tracking --> Sessions
    Auth --> Support[Owner-only order support]
    Support --> Sessions
    Support --> Tracking
    Support -.-> Gemini[Optional Gemini tool calling]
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

## Phase 4 tracking

One lifespan-managed sampler per API process serves all tracking streams. The async route uses the shared JWT verifier, checks customer role and filters the initial SELECT by both order and owner before sending headers. The query joins only an unreleased assignment and a location belonging to an active rider with an active user account. It projects no rider identity or payment details. Batch reads check active customer membership and match each subscriber's owner again. A missing or revoked order closes the subscription. Token expiry bounds event delivery.

The initial read per connection and the shared batch use short-lived synchronous sessions in worker threads. A process-local lock serializes these reads so older results cannot overwrite newer observations. Admission waits up to five seconds for the lock. Tracking projections have a three-second local statement timeout. Healthy polling waits one second between batches and skips idle reads. One SELECT covers all distinct subscribed IDs, with no order or dispatch row locks. The existing three-plus-one API pool is unchanged. Dispatch remains an independent process. Simultaneous admissions can delay polling, so measure contention during the simulator.

[Validated process settings](README.md#tracking-defaults) default to 300 pending and active streams combined. At one stream per order the two-minute workload could exceed 256 by 44, even with only 200 simultaneous rider slots because waiting orders can also be tracked. The cap is a workload target. Duplicate tabs, reconnect overlap and the five-second gate deadline can still cause rejection. The upper configuration bound permits testing up to two subscriptions per order. Capacity at these levels remains unverified. Each subscriber retains one latest state and one overwriteable queued update. Whole-state comparison includes assignment, location version, freshness and ETA, since accepting an offer does not increment the order version. Slow readers can miss intermediate states. A ten-second ASGI send timeout bounds blocked application sends. Client disconnect, cancellation and response completion unregister the subscriber. A terminal snapshot ends delivery. Streams rotate after 300 seconds or at JWT expiry, whichever comes first. Five minutes spans the two-minute arrival window with room for early and late clients, while keeping a finite drain time. Lifespan shutdown wakes subscribers and waits for the sampler. Servers that drain connections before lifespan shutdown may wait for stream rotation.

Database failures after opening trigger retries at two, four and then eight seconds until success. Heartbeats continue independently and do not certify database availability. Clients must age last-known locations locally. Connections recover from a new PostgreSQL snapshot without an event log. HTTP proxy buffering and long-lived external connections still need deployment testing. See the [wire contract](README.md#event-contract).

The request ID middleware forwards ASGI messages directly. This puts the server send inside the timeout and avoids intermediate frame buffering. A detected revocation clears pending state, suppresses previously dequeued frames and cancels an in-progress application send. Already transmitted bytes cannot be withdrawn. Detection waits for the next successful read. JWT expiry is enforced separately during sends. Ordinary updates cannot replace a queued terminal state. A lost connection can recover the final state on reconnect.

A cancelled admission or poll waits for its shielded worker thread to close the session before releasing the lock. The three-second statement timeout covers user and tracking queries. Connection establishment and pool checkout have separate limits. Network failures can still delay shutdown. The one-second sampler targets five-second pings, and 15-second heartbeats use no SQL. The single queued state caps memory per slow client. The ten-second send budget is shorter than the heartbeat interval. These defaults require network and load validation.

### Travel estimate

The existing rider row holds one latest position. Sample only while an order is watched and keep at most 16 observations per tracked order and current assignment in process memory. Reset history on owner or assignment change and on restart. After the last ordinary disconnect retain samples for up to 30 seconds (half the freshness window), with at most one idle entry per configured stream slot. Check expiry on reuse and prune during polls. A reconnect first authenticates and reads PostgreSQL. Terminal state, detected access loss and shutdown discard active history. Separate replicas can have different histories. Repeated reads of the same row never create movement.

Both timestamps must be within the past 60 seconds. An observation can lead receipt by at most five seconds under the rider API clock tolerance but must have occurred by the query time. Require increasing observation time, receipt time and location version. Reject jumps above 35 m/s relative to the last accepted sample. Choose the most recent valid baseline at least two seconds earlier. Divide haversine displacement (Earth radius 6371.0088 km) by elapsed observation seconds. Below 0.5 m/s report stationary. These are filtering assumptions. There is no default travel speed.

Use the rider-to-restaurant plus restaurant-to-destination distance before pickup and rider-to-destination distance after pickup. Divide by unrounded measured speed and round remaining seconds upward. Report speed to three decimal places. A location can be fresh by receipt while its observation is unsuitable for ETA. Missing destination, insufficient observations and unreliable motion give explicit reasons. Straight-line displacement can understate road distance and speed along a curved path. GPS jitter can distort speed, and the estimate assumes constant future speed without preparation, traffic or multi-order delays. Polling may skip pings. There is no persistent location history.

## Phase 5 support

The [support endpoint](README.md#phase-5-customer-support) reads a bounded JSON body, checks the same JWT and active customer role as the order API and filters an order projection by authenticated owner and requested UUID. The support projection adds order update time, active assignment time, dispatch state and a boolean comparison against the exact no-slot retry code. Ordinary tracking reads retain their existing projection. Payment details, offer history, free-form dispatch errors and other orders are outside the tool interface.

The database read runs in a worker thread under a three-second local statement timeout. Its transaction ends before network I/O. The route verifies JWT expiry, activity, role and ownership before the provider exchange, before releasing any tool results and again before rendering the final answer. A changed order is rendered from the latest snapshot. An authorization failure discards the plan. Support returns only the requesting customer's classification. There is no cross-order support dashboard or additional role privilege.

### Delay evidence

PostgreSQL statement time is the reference. Order creation initializes `updated_at`, and the lifecycle transition code resets it when status changes. The reader uses that timestamp for ACCEPTED, READY before assignment, and PICKED_UP. Accepting an offer leaves the order READY, so the pickup clock starts at the active assignment's `assigned_at`. READY without an assignment requires dispatch state QUEUED, CLAIMED, WAITING_OFFER or RETRY. Only a RETRY with the stored NO_ELIGIBLE_SLOT marker supports a statement about the last attempt. It cannot establish current rider availability or a particular cause such as traffic.

At or above the configured elapsed-time threshold the response marks the stage for review. Below it the response reports no confirmed delay. PLACED, incomplete dispatch evidence, inconsistent stage evidence or missing/future timing inputs yield insufficient evidence. Terminal orders have no active delay. The code does not infer prior delays or claim a service-level violation. Location freshness is an independent receipt-time signal. A stale ping alone cannot prove that a rider stopped moving.

The support process copies compatible Phase 4 motion samples from active or recently disconnected tracking state without registering an SSE subscriber or mutating the tracker’s samples. It can also learn from successive support reads of different stored pings. The separate support cache is keyed by customer, order and assignment, holds up to 300 entries of at most 16 samples each and expires idle entries after 60 seconds. It creates no background location sampling. Freshness and movement checks still run on every read. A cold process with one usable point has no speed estimate. Restart clears both caches. Travel estimates retain all straight-line limitations above.

### Gemini boundary

The adapter uses Python asyncio TLS and the existing h11 dependency for HTTP/1.1 framing. Only the fixed Google host receives the API key in the x-goog-api-key header. The adapter uses the [generateContent endpoint](https://ai.google.dev/api/generate-content) and the [documented function-calling protocol](https://ai.google.dev/gemini-api/docs/function-calling). Google's [Gemini 3.1 Flash-Lite model page](https://ai.google.dev/gemini-api/docs/models/gemini-3.1-flash-lite) lists a stable model and function calling. Recheck the [model lifecycle](https://ai.google.dev/gemini-api/docs/deprecations) before enabling it. One live exchange succeeded. Provider-wide quota limits remain unverified.

Only recognized English order vocabulary is passed to Gemini. Raw messages, numbers, arbitrary identifiers, email addresses, tokens, coordinates and database rows are not sent. This filter can lose nuance, especially for other languages. The model can influence selection and ordering of approved sentences. It cannot supply factual values or invoke a business operation. Injection attempts that survive filtering have the same narrow capabilities.

| Zero-argument tool | Permitted result |
| --- | --- |
| `get_status` | Status and matching sentence |
| `get_rider` | Assignment and freshness category with explanation |
| `get_eta` | Measured travel seconds or reason and explanation |
| `get_delay` | Stage, elapsed seconds, threshold and dispatch evidence with explanation |

The first turn uses ANY mode and zero-argument declarations with the optional parameters schema omitted. Validate one to four distinct calls, empty or omitted arguments and unique optional call IDs. Follow Google's [thought signature rules](https://cloud.google.com/vertex-ai/generative-ai/docs/thought-signatures). Require a nonempty signature on the first call. Preserve all original function parts in one model turn, then return one user turn containing all matching function responses in order, echoing supplied IDs. Mixed prose and calls are deliberately unsupported.

The second turn disables calls and requests a JSON schema limited to topics justified by returned tools. Combining [structured outputs and tools](https://ai.google.dev/gemini-api/docs/structured-output#tools) worked for the [live rider assignment query](DEPLOYMENT.md#live-gemini-verification). Other tool combinations still need live verification. The model can distinguish kitchen activity, pickup, delivery and cancellation using status, or assignment and movement using rider facts. The server checks the plan for missing explicit topics and excessive breadth. Free text, blocked content, malformed or duplicate calls, unexpected arguments and non-STOP completions fall back locally. No tool permits generic database, network or command execution. Local answers use the same verified wording. Unrecognized questions request clarification. The vocabulary filter preserves selected negation, timing and uncertainty terms and corrects a few common typos. It cannot resolve every paraphrase.

Each exchange uses at most two HTTPS calls, minimal thinking, 512 output tokens per call, 32 KiB per provider request or response and a 512-character final plan. Reject redirects and compressed bodies, bound chunked reads and never retry automatically. The process allows four concurrent exchanges, 30 starts per rolling minute overall and 15 per customer. These per-process controls supplement a shared database limit.

### Provider request accounting

Before opening each TLS connection, the API runs a short independent session in a thread. A transaction-scoped advisory lock serializes all charges and 429 cooldown updates for this database. A fresh READ COMMITTED statement after the lock reads PostgreSQL wall time. Admission counts timestamps strictly newer than 60 seconds ago and timestamps at or after local midnight in `America/Los_Angeles`. This day boundary is an unverified provider-policy assumption. PostgreSQL accounts for 23- and 25-hour days.

Default ceilings are 12 requests per rolling minute and 400 per day. Each admission prunes at most 16 rows older than 48 hours without active cooldowns, inserts one charge and commits before network activity. A crash or cancellation may conservatively consume a charge without sending. No request session is committed by accounting. Pool wait, SQL, both turns and tool execution share the six-second deadline. PostgreSQL lock and statement timeouts are 750 ms and one second respectively. A cancelled thread may finish its own transaction, but cannot send a provider request.

HTTP 429 records a cooldown on the charge using the greater deadline. Admission checks the maximum across all rows. Retry-After is capped at one day with a 60-second default. Already admitted requests can finish. An accounting outage can prevent recording a new cooldown. Failed admissions produce local answers only after authorization. Only allowlisted numeric token counts are logged. They do not enforce token quotas or observe other clients in the same provider project.

One six-second deadline covers both model turns and the intervening tool lookup. Initial and final database reads are separate. Network cancellation aborts the transport and releases capacity in a finally block. A cancelled database read still drains its worker before releasing the session. Latency suitability requires live measurement. The adapter does not log prompts, responses, keys or provider errors. Sixteen fixed locks serialize same-order observation updates without holding a lock across network I/O. A change in customer or assignment, including terminal release, drops old support samples on the next read.

## Phase 6 simulator

The CLI uses a dedicated process, a Uvicorn thread bound to an ephemeral IPv4 loopback port and a separate asynchronous HTTPX driver. It generates ephemeral signing secrets, disables Gemini and enables actor provisioning inside that process only. The app, tracking hub, sampler and dispatch worker share the usual SQLAlchemy pool (three connections plus one overflow). A separate administrative connection owns schema setup and cleanup. The simulator calls the real claim-and-process loop through `run_once` off the event loop with a 250 ms idle wait. No Docker service is invoked.

The CLI rejects alternate hosts, ports, database names and libpq routing overrides. It creates a unique schema on the local TomatoLive database. Every application connection uses only that schema in its search path, and each transaction checks its physical target and effective schema. Alembic installs the approved revision on that connection. A finally block stops the local server, disposes the pool, drops only the newly created schema and checks its absence. Forced OS termination or loss of PostgreSQL can interrupt cleanup.

### Measurements and assumptions

- After actor setup and initial pings, order arrivals follow a monotonic schedule. One synthetic restaurant and seeded rider positions make the initial nearest-rider choice independently checkable using great-circle distance before movement starts. Subsequent offers use the real ranking policy. The simulator does not reconstruct every concurrent eligibility decision.
- Each free HTTP permit advances a rotating FIFO queue selector. In ten turns under full contention, ongoing lifecycle steps and locations each receive three, offer acceptance receives two, and creation and discovery each receive one. Empty queues are skipped. The eight permits are shared. Progress depends on permits returning. Only distinct confirmed assignments count toward full occupancy. Delivery starts discovery again before the release transaction. Pending offers never justify suppression.
- Polls and pings follow staggered absolute schedules. Each rider awaits its previous ping and skips missed periods. Initial positions remain fixed until the first nearest-rider check. Intentional G2 silence is excluded from missed pings. Admission lag includes scheduling and queueing. Separate distributions cover driver loop delay, pool acquisition including pre-ping, and successful SQL execution. Database probes include setup traffic after migration and cutoff observation. They add clock, locking and sample storage overhead and do not isolate PostgreSQL lock waits.
- Tracking uses separate bounded subscriber slots. JSON reports nearest-rank percentiles in milliseconds. HTTP measurements start after admission. Stream setup ends at response headers. Tracking lag runs from ping submission to receipt of a changed SSE location matched by receipt time, location version and coordinates. Unmatched or coalesced pings are excluded. The first snapshot is not a propagation sample.
- A schema-local trigger timestamps dispatch job insertion within the READY transaction, observes free slots, freshness and distance at insertion, and records transitions to RETRY. First-offer latency is grouped by observed eligibility. Full occupancy at insertion or an observed full-capacity retry before the first offer moves that order into the capacity group. These samples cannot prove continuous availability between observations. Trigger and search-path checks add benchmark overhead.
- Sampled queue depth includes all unfinished dispatch jobs. JSON includes final depth and observed peaks, worker polls and processed jobs, expiries, retries, status counts, process CPU seconds and sampled pool checkouts. CPU includes the simulator, API and worker, excluding the database. The deadline bounds the workload, with setup, cancellation, audit and cleanup outside the pacing window.
- Independent SQL checks inspect assignment history, active slot pointers, reservations, acceptance timestamps, actor IDs on rider transitions, payment effects and job state. The client also attempts cross-rider acceptance and requires rejection. Throughput and G2 require drainage. Saturation intentionally retains overflow. Only the first G2 offer observed by the polling driver is deliberately ignored. A separate silent rider may cause further expirations. G2 requires real expiration, observed offline recovery and changes in SSE location and ETA.

### Cutoff and shutdown

The driver seals admission on completion or timeout, cancels producers and callers, and takes a read-only REPEATABLE READ snapshot. The first snapshot may include commits during acquisition. The report exposes that delay and preserves the monotonic deadline decision. A second audit after shutdown reconciles aggregate client acknowledgements with committed lifecycle counts. Divergence or a late lifecycle change fails the run. Unpaid and pre-READY orders fail independently of missing jobs for READY or later orders.

The driver owns the sampler and worker. Its join limit is workload duration plus 30 seconds including setup. Server shutdown allows 12 seconds of grace and a 15-second join. Integration subprocesses have a duration plus 55-second ceiling. Driver and server termination and zero outstanding checkouts are required before schema removal. Errors during observation propagate. Use a resource-only external supervisor to avoid independent queries racing cleanup.

### Interpreting the Phase 6 runs

The eight-permit saturation retest reached all 200 slots with 100 recoverable overflow jobs. The 16-permit experiment increased median HTTP time from 223 to 478 ms and reduced completed requests per second. The default remains eight. Neither run sustained five-second pings.

In the separate 120-second throughput run, 300 orders were paid and 248 reached READY. The first audit recorded 145 deliveries, 69 active assignments and 34 unfinished jobs. The 52 earlier-stage orders had no obligation to have a dispatch job yet. The client acknowledged 144 deliveries. The snapshot was acquired about 99 ms after cutoff, so the exact commit time of the additional delivery relative to the deadline is uncertain. The settled lifecycle counts matched the first audit. The run failed deadline, acknowledgement and drainage checks.

G2 drained all 200 orders in 133.22 s. Eight SSE subscribers observed movement and changing ETA across the streams. The 6.86 s propagation p95 includes waiting for an HTTP permit. The location admission p95 across all G2 pings was 8.48 s. These samples cover different populations. Neither isolates server push latency. The shared process, instrumentation and missed pings limit extrapolation to standalone production throughput, which remains unverified.

## Deployment considerations

The [deployment guide](DEPLOYMENT.md) defines one public API and one private worker built from the same Dockerfile. Both use private PostgreSQL. Only the API release runs Alembic. The worker starts after schema verification. The local database allowlist remains the default. Railway mode accepts only `tomatolive-db.railway.internal:5432` and requires TLS. The API uses the platform port or 8000. Only the API gets evaluation, JWT and payment settings.

Consider a versioned location cache only after measuring a bottleneck. Before deployment, prepare private networking, limited database roles, TLS, worker supervision, health checks and recovery tests.
