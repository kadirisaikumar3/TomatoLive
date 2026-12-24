"""Schema-local observations, independent of API success counters."""
from collections import Counter, defaultdict
from contextlib import contextmanager
from math import ceil
from threading import Lock
from time import perf_counter
from unittest.mock import patch

from sqlalchemy import event, text


def distribution(samples):
    """Nearest-rank percentiles in milliseconds. Missing observations are not zeros."""
    values = sorted(samples)
    return {"n": len(values), **{
        name: round(values[ceil(q * len(values)) - 1], 3) if values else None
        for name, q in (("p50", .5), ("p95", .95), ("p99", .99), ("max", 1))
    }}


# Measure availability inside the READY transaction and every actual retry.
# The production attempts counter saturates and is reset on reservation.
def instrument(conn):
    conn.exec_driver_sql("""
        CREATE TABLE sim_events (order_id uuid, at_time timestamptz, kind text);
    """)
    conn.exec_driver_sql("""
        CREATE FUNCTION sim_observe() RETURNS trigger LANGUAGE plpgsql AS $$
        DECLARE label text;
        BEGIN
          IF TG_OP = 'INSERT' THEN
            SELECT CASE WHEN count(*) = 0 THEN 'capacity'
                        WHEN count(*) FILTER (WHERE l.received_at > clock_timestamp() - interval '60 seconds'
                          AND u.is_active AND r.is_active AND
                          12742.0176 * asin(sqrt(least(1.0,
                            sin(radians(l.lat-p.lat)/2)^2 + cos(radians(p.lat))*cos(radians(l.lat))*
                            sin(radians(l.lng-p.lng)/2)^2))) <= 5) > 0 THEN 'eligible'
                        ELSE 'unavailable' END INTO label
            FROM rider_slots s JOIN riders r ON r.id=s.rider_id JOIN users u ON u.id=r.id
            LEFT JOIN rider_locations l ON l.rider_id=r.id
            JOIN orders o ON o.id=NEW.order_id JOIN restaurants p ON p.id=o.restaurant_id
            WHERE s.assignment_id IS NULL AND s.reserved_offer_id IS NULL;
          ELSIF NEW.state='RETRY' THEN
            label := CASE WHEN EXISTS (SELECT 1 FROM rider_slots WHERE assignment_id IS NULL
                       AND reserved_offer_id IS NULL) THEN 'retry' ELSE 'retry_capacity' END;
          ELSE RETURN NEW;
          END IF;
          INSERT INTO sim_events VALUES (NEW.order_id,clock_timestamp(),label);
          RETURN NEW;
        END $$;
    """)
    conn.exec_driver_sql("""CREATE TRIGGER sim_log AFTER INSERT OR UPDATE OF state
        ON dispatch_jobs FOR EACH ROW EXECUTE FUNCTION sim_observe()""")


# Check current pointers and historical intervals, including already delivered assignments.
CHECKS = {
    "duplicate_order": """SELECT order_id FROM assignments GROUP BY order_id HAVING count(*)>1""",
    "capacity": """SELECT a.id FROM assignments a JOIN riders r ON a.rider_id=r.id
        WHERE (SELECT count(*) FROM assignments b WHERE b.rider_id=r.id
          AND b.assigned_at<=a.assigned_at AND (b.released_at IS NULL OR b.released_at>a.assigned_at))
          > r.capacity""",
    "slot_overlap": """SELECT a.id FROM assignments a JOIN assignments b ON
        a.id<b.id AND a.rider_id=b.rider_id AND a.slot_number=b.slot_number
        AND tstzrange(a.assigned_at,a.released_at) && tstzrange(b.assigned_at,b.released_at)""",
    "slot_pointer": """SELECT s.rider_id FROM rider_slots s
        LEFT JOIN assignments a ON a.rider_id=s.rider_id AND a.slot_number=s.slot_number
          AND a.released_at IS NULL
        LEFT JOIN offers f ON f.rider_id=s.rider_id AND f.slot_number=s.slot_number
          AND f.status='PENDING'
        WHERE (a.id IS NOT NULL AND f.id IS NOT NULL)
          OR s.assignment_id IS DISTINCT FROM a.id OR s.reserved_offer_id IS DISTINCT FROM f.id""",
    "late_acceptance": """SELECT a.id FROM assignments a JOIN offers f ON f.id=a.offer_id
        WHERE a.assigned_at>=f.expires_at OR a.assigned_at<f.offered_at OR f.status!='ACCEPTED'""",
    "offer_state": """SELECT f.id FROM offers f LEFT JOIN assignments a ON a.offer_id=f.id
        WHERE (f.status='ACCEPTED')!=(a.id IS NOT NULL)
           OR f.expires_at-f.offered_at!=interval '30 seconds'""",
    "reservation_overlap": """SELECT a.id FROM assignments a JOIN offers f ON
        f.rider_id=a.rider_id AND f.slot_number=a.slot_number AND f.id!=a.offer_id
        WHERE f.offered_at>=a.assigned_at AND (a.released_at IS NULL OR f.offered_at<a.released_at)""",
    "cross_rider": """SELECT a.id FROM assignments a JOIN offers f ON f.id=a.offer_id
        WHERE a.rider_id!=f.rider_id OR a.order_id!=f.order_id
        UNION ALL SELECT e.order_id FROM order_events e LEFT JOIN assignments a ON a.order_id=e.order_id
        WHERE e.type IN ('PICKED_UP','DELIVERED')
          AND e.payload->>'actor_id' IS DISTINCT FROM a.rider_id::text""",
    "payment_effects": """SELECT o.id FROM orders o
        WHERE (SELECT count(*) FROM payments p WHERE p.order_id=o.id AND p.status='SUCCEEDED'
            AND p.amount=o.total)!=1 OR (SELECT count(*) FROM payment_events e
            WHERE e.order_id=o.id AND e.outcome='APPLIED')!=1""",
    "missing_payment": """SELECT o.id FROM orders o WHERE
        NOT EXISTS (SELECT 1 FROM payments p WHERE p.order_id=o.id AND p.status='SUCCEEDED'
                    AND p.amount=o.total) OR NOT EXISTS (SELECT 1 FROM payment_events e
                    WHERE e.order_id=o.id AND e.outcome='APPLIED')""",
    "duplicate_payment": """SELECT order_id FROM payment_events WHERE outcome='APPLIED'
        GROUP BY order_id HAVING count(*)>1 UNION SELECT order_id FROM payments
        WHERE status='SUCCEEDED' GROUP BY order_id HAVING count(*)>1""",
    "pre_ready_backlog": """SELECT id FROM orders WHERE status IN ('PLACED','ACCEPTED')""",
    "lost_job": """SELECT o.id FROM orders o LEFT JOIN dispatch_jobs j ON j.order_id=o.id
        WHERE o.status IN ('READY','PICKED_UP','DELIVERED') AND j.id IS NULL""",
    "invalid_job_state": """SELECT o.id FROM orders o JOIN dispatch_jobs j ON j.order_id=o.id
        LEFT JOIN assignments a ON a.order_id=o.id
        WHERE o.status NOT IN ('READY','PICKED_UP','DELIVERED') OR j.state='CANCELLED'
          OR (j.state='COMPLETED')!=(a.id IS NOT NULL)
          OR (j.state!='CLAIMED' AND (j.state='WAITING_OFFER')!=EXISTS
              (SELECT 1 FROM offers f WHERE f.order_id=o.id AND f.status='PENDING'))
          OR (o.status IN ('PICKED_UP','DELIVERED') AND a.id IS NULL)
          OR (o.status='DELIVERED')!=(a.released_at IS NOT NULL)""",
    "unrecoverable_job": """SELECT id FROM dispatch_jobs
        WHERE (state='CLAIMED' AND (lease_until<=now() OR NOT isfinite(lease_until)))
           OR (state IN ('RETRY','QUEUED','WAITING_OFFER') AND NOT isfinite(available_at))""",
}


def audit(factory, ignored=None, cutoff=None):
    with factory.begin() as db:
        db.connection(execution_options={"isolation_level": "REPEATABLE READ",
                                         "postgresql_readonly": True})
        db.execute(text("SELECT 1"))
        captured = perf_counter()
        violations = {k: db.scalar(text(f"SELECT count(*) FROM ({query}) faults"))
                      for k, query in CHECKS.items()}
        if ignored:
            violations["unanswered_not_expired"] = int(not db.scalar(text(
                "SELECT EXISTS(SELECT 1 FROM offers WHERE id=CAST(:id AS uuid) AND status='EXPIRED')"
            ), {"id": ignored}))
        stats = dict(db.execute(text("""
          SELECT (SELECT count(*) FROM orders) AS orders,
            (SELECT count(*) FROM orders WHERE status='DELIVERED') AS delivered,
            (SELECT count(*) FROM orders WHERE status IN ('ACCEPTED','READY','PICKED_UP','DELIVERED')) AS restaurant_accepted,
            (SELECT count(*) FROM orders WHERE status IN ('READY','PICKED_UP','DELIVERED')) AS ready,
            (SELECT count(*) FROM orders WHERE status IN ('PICKED_UP','DELIVERED')) AS picked_up,
            (SELECT count(*) FROM payment_events WHERE outcome='APPLIED') AS paid,
            (SELECT count(*) FROM assignments) AS accepted,
            (SELECT count(*) FROM rider_slots WHERE reserved_offer_id IS NOT NULL) AS reserved,
            (SELECT count(*) FROM sim_events WHERE kind='capacity') AS capacity_at_ready,
            (SELECT count(*) FROM assignments WHERE released_at IS NULL) AS active,
            (SELECT count(*) FROM dispatch_jobs WHERE state!='COMPLETED') AS queue,
            (SELECT count(*) FROM offers WHERE status='EXPIRED') AS expired,
            (SELECT count(*) FROM sim_events WHERE kind LIKE 'retry%') AS retries,
            (SELECT count(*) FROM offers WHERE status='PENDING') AS pending
        """)).mappings().one())
        stats["jobs"] = dict(db.execute(text(
            "SELECT state,count(*) FROM dispatch_jobs GROUP BY state")).all())
        if cutoff is not None:
            stats["snapshot_delay_ms"] = round(1000*(captured-cutoff), 3)
        stats["waiting_age_ms"] = distribution(list(db.scalars(text("""
            SELECT 1000*extract(epoch FROM now()-e.at_time)::float8 FROM sim_events e
            JOIN dispatch_jobs j USING(order_id) WHERE j.state!='COMPLETED'
            AND e.kind IN ('eligible','capacity','unavailable')
        """))))
        times = db.execute(text("""
          WITH first_offer AS (SELECT order_id,min(offered_at) AS t FROM offers GROUP BY order_id)
          SELECT CASE WHEN e.kind='capacity' OR EXISTS (SELECT 1 FROM sim_events r
            WHERE r.order_id=e.order_id AND r.kind='retry_capacity' AND r.at_time<f.t)
            THEN 'capacity' ELSE e.kind END,
            extract(epoch FROM f.t-e.at_time)*1000
          FROM sim_events e JOIN first_offer f USING(order_id)
          WHERE e.kind IN ('eligible','capacity','unavailable')
        """)).all()
    return stats, violations, times


def outcome(cfg, stats, violations, counts):
    failures = [key for key, n in violations.items() if n]
    if stats["orders"] != cfg.orders:
        failures.append("order_count")
    if cfg.scenario == "saturation":
        target = min(cfg.orders, cfg.riders * cfg.capacity)
        if (stats["active"] != target or stats["queue"] != cfg.orders-target or stats["delivered"]
                or stats["pending"] or stats.get("reserved", 0)):
            failures.append("saturation")
    elif stats["delivered"] != cfg.orders or stats["queue"] or stats["active"] or stats["pending"]:
        failures.append("drainage")
    if cfg.riders > 1 and not counts.get("cross_rider_rejected"):
        failures.append("ownership_probe")
    if cfg.scenario == "g2":
        for key in ("offline", "recovered", "ignored", "eta_changes", "location_changes"):
            if not counts.get(key):
                failures.append(key)
        if not stats["expired"]:
            failures.append("expiry")
    return failures


class Metrics:
    def __init__(self):
        self.times = defaultdict(list)
        self.http = Counter()
        self.counts = Counter()
        self.wait = defaultdict(list)
        self.total = defaultdict(list)
        self.submitted = Counter()
        self.admitted = Counter()
        self.ack = Counter()
        self.cancelled = Counter()
        self.arrivals = []
        self.last_ping = {}
        self.intervals = defaultdict(list)
        self.missed = Counter()
        self.ping_lag = defaultdict(list)
        self.backlog = Counter()
        self.start = 0

    def arrival(self, label, due, submitted, start, rider):
        self.times[label+"_schedule_lag"].append(1000*(submitted-due))
        self.times[label+"_admission_lag"].append(1000*(start-due))
        if label == "create":
            self.arrivals.append(round(1000*(start-self.start), 3))
        elif label == "location":
            self.ping_lag[rider].append(1000*(start-due))
            if rider in self.last_ping:
                gap = 1000*(start-self.last_ping[rider])
                self.times["ping_interval"].append(gap)
                self.intervals[rider].append(gap)
            self.last_ping[rider] = start

    def lifecycle(self):
        a = self.ack
        return {"created_unpaid": a["create"]-a["payment"],
                "paid_unaccepted": a["payment"]-a["ACCEPTED"],
                "accepted_not_ready": a["ACCEPTED"]-a["READY"]}

    def record(self, name, start, status):
        elapsed = (perf_counter()-start)*1000
        self.http[str(status)] += 1
        self.times["requests"].append(elapsed)
        self.times[name].append(elapsed)

    def report(self, cfg, final, elapsed, cpu):
        stats, violations, samples = final
        for kind in ("eligible", "capacity", "unavailable"):
            self.times["ready_to_offer_" + kind] = [float(v) for k, v in samples if k == kind]
        failures = outcome(cfg, stats, violations, self.counts)
        offsets = self.arrivals
        self.times["create_interval"] = [b-a for a,b in zip(offsets, offsets[1:])]
        return dict(passed=not failures, failures=failures, config=vars(cfg),
                    wait_ms={k: distribution(v) for k,v in self.wait.items()},
                    end_to_end_ms={k: distribution(v) for k,v in self.total.items()},
                    created_admission_offsets_ms=self.arrivals,
                    admitted_creates_per_s=(round(1000*(len(offsets)-1)/(offsets[-1]-offsets[0]), 3)
                                            if offsets and offsets[-1] > offsets[0] else None),
                    per_rider={i: {"interval_ms": distribution(self.intervals[i]),
                                   "lateness_ms": distribution(self.ping_lag[i]),
                                   "missed": self.missed[i]} for i in range(cfg.riders)},
                    submitted=dict(self.submitted), admitted=dict(self.admitted),
                    acknowledgements=dict(self.ack), cancelled=dict(self.cancelled),
                    client_backlog=self.lifecycle(), peak_backlog=dict(self.backlog),
                    duration_s=round(elapsed, 4), process_cpu_s=round(cpu, 4),
                    requests_per_s=round(sum(self.http.values())/elapsed, 3),
                    orders_per_s=round(stats["orders"]/elapsed, 3),
                    delivered_per_s=round(stats["delivered"]/elapsed, 3),
                    http=dict(self.http), counts=dict(self.counts), database=stats,
                    violations=violations, latency_ms={k: distribution(v) for k,v in self.times.items()})


EFFECTS = {"create": "orders", "payment": "paid", "ACCEPTED": "restaurant_accepted",
           "READY": "ready", "accept": "accepted", "PICKED_UP": "picked_up",
           "DELIVERED": "delivered"}


def reconcile(report, final):
    """Post-window commits can reveal failures but can never repair a failed run."""
    stats, violations, _ = final
    before = report["database"]
    ack = report["acknowledgements"]
    report["post_shutdown"] = {"database": stats, "violations": violations}
    report["reconciliation"] = {
        stage: {"acknowledged": ack.get(stage, 0), "cutoff": before[key],
                "settled": stats[key], "late_delta": stats[key]-before[key]}
        for stage, key in EFFECTS.items()
    }
    if any(violations.values()):
        report["failures"].append("post_shutdown_invariants")
    if any(ack.get(stage, 0) != stats[key] for stage, key in EFFECTS.items()):
        report["failures"].append("acknowledgement_mismatch")
    if any(stats[key] != before[key] for key in EFFECTS.values()):
        report["failures"].append("late_commit")
    report["passed"] = not report["failures"]


@contextmanager
def measure_database(engine, metrics):
    """Time the real pool acquisition including pre-ping, and individual SQL executions."""
    pool = engine.pool
    acquire = pool.connect
    lock = Lock()

    def checkout():
        start = perf_counter()
        try:
            return acquire()
        finally:
            with lock:
                metrics.times["pool_checkout"].append(1000*(perf_counter()-start))
                metrics.counts["pool_peak_sampled"] = max(
                    metrics.counts["pool_peak_sampled"], pool.checkedout())

    def begin(conn, cursor, statement, parameters, context, many):
        context.sim_started = perf_counter()

    def end(conn, cursor, statement, parameters, context, many):
        duration = 1000*(perf_counter()-context.sim_started)
        with lock:
            metrics.times["sql"].append(duration)

    event.listen(engine, "before_cursor_execute", begin)
    event.listen(engine, "after_cursor_execute", end)
    try:
        with patch.object(pool, "connect", checkout):
            yield
    finally:
        event.remove(engine, "after_cursor_execute", end)
        event.remove(engine, "before_cursor_execute", begin)
