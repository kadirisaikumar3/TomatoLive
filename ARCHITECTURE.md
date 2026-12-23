# TomatoLive architecture

Solid arrows show the Phase 1 request and migration paths. Dashed arrows are proposals.

```mermaid
flowchart LR
    C[Local client] --> A[FastAPI]
    A --> S[SQLAlchemy session]
    S --> P[(TomatoLive PostgreSQL)]
    M[Alembic CLI] --> P
    A -.-> D[Domain modules]
    D -.-> S
    D -.-> H[Support adapter]
    H -.-> G[Gemini]
```

## Implemented boundary

One process, one worker and one database minimize memory and operational cost on an 8 GB machine. A modular monolith also lets dispatch and orders share a transaction. Modules share a failure domain and cannot scale independently. Split only if measured demand justifies the cost. PostgreSQL is the intended source of truth. There is no Redis or message broker.

FastAPI runs synchronous handlers in its thread pool. Each database request gets its own SQLAlchemy session. Closing releases the connection and rolls back outstanding work. Future writes must use explicit transaction scopes. The pool permits three persistent connections and one overflow per worker. More workers multiply that budget. Checkout and connection timeouts limit waiting, and pre-ping checks reused connections at the cost of a round trip. Readiness probes connectivity only. Schema compatibility needs a separate migration check.

## Proposed model and responsibilities

All business modules are empty packages. These candidate entities and relationships require review against the competition brief. No business tables, mandatory routes, transitions or AI tools are defined yet.

| Module | Responsibility | Candidate data |
| --- | --- | --- |
| auth | Identity and access checks | users(id, role, password_hash) |
| orders | Validate order changes and ownership | orders(id, customer_id FK users, status, total_minor, currency, version) |
| riders | Availability and profile | riders(id, user_id unique FK users, available) |
| dispatch | Select and reserve a rider | assignments(id, order_id FK orders, rider_id FK riders, ended_at) |
| tracking | Record time-ordered updates | locations(id, assignment_id FK assignments, recorded_at, latitude, longitude) |
| payments | Deduplicate payment attempts | payments(id, order_id FK orders, idempotency_key, amount_minor, status) |
| support | Authorize access and minimize model context | conversations(id, user_id FK users, optional order_id FK orders) |

## Planned consistency and security

- Lock the order then the rider in a short transaction, recheck eligibility and enforce any confirmed exclusivity rules with unique constraints. Test competing requests against real PostgreSQL. Version checks can reject stale updates. Never hold locks during external calls.
- Scope payment keys to the caller and enforce uniqueness in PostgreSQL. Compare request payloads on retries. Reconcile ambiguous provider outcomes before retrying.
- Require object-level authorization for every operation. Hash passwords if password login is selected. Limit retention of precise locations. Treat model output as untrusted and validate every proposed action server-side. Keep provider credentials and personal data out of prompts and logs.
- Local Compose uses the database bootstrap role for simplicity. Before Railway, separate migration and restricted runtime roles, configure TLS and approved database targets, review documentation exposure, rotate secrets and test backups. Local address validation currently prevents remote deployment.
