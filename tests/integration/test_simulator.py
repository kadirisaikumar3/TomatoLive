"""Tiny CLI contract tests. Never launch the competition presets unchanged."""
import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock
from pathlib import Path
import subprocess
import sys

import pytest
from sqlalchemy import text

from scripts.simulator.metrics import distribution, outcome, audit, instrument
from scripts.simulator.scenarios import Config, paused, point
from scripts.simulator.scenarios import Scenario, next_tick, ping_schedule
from scripts.simulator.client import Admission, Client
from scripts.simulator.metrics import Metrics, EFFECTS, reconcile
from scripts.simulate_dispatch import CleanupUnsafe, Lifetime, stop_server


@pytest.fixture
def anyio_backend():
    return "asyncio"


def test_presets():
    sat = Config.preset("saturation")
    assert sat.orders == 300 and sat.riders * sat.capacity == 200
    assert (sat.riders, sat.capacity, sat.rate, sat.ping, sat.poll, sat.concurrency,
            sat.seed, sat.duration) == (100, 2, 3, 5, 2, 8, 42, 120)
    flow = Config.preset("throughput")
    assert (flow.duration, flow.ping, flow.orders, flow.riders) == (120,5,300,100)
    g2 = Config.preset("g2")
    assert g2.orders == 200 and g2.subscribers and g2.speed
    assert g2.duration > g2.orders/g2.rate + 30 + g2.delivery + 2*g2.poll
    assert paused(g2, 99, 65) and not paused(g2, 99, 66)
    assert not paused(flow, 99, 65)
    assert point(1, 0, 5) != point(1, 5, 5)
    assert point(1, 0, 0) == point(1, 5, 0)


@pytest.mark.parametrize("overrides", [
    {"concurrency": 0}, {"orders": 301}, {"duration": float("nan")},
    {"rate": 0}, {"poll": .01}, {"subscribers": 33}, {"capacity": 11},
])
def test_reject_unbounded(overrides):
    with pytest.raises(ValueError):
        Config.preset("throughput", **overrides)


def test_percentiles():
    assert distribution([])["p99"] is None
    assert distribution(range(100,0,-1)) == {"p50": 50, "p95": 95, "p99": 99, "max": 100, "n": 100}


def test_invariant_reporting():
    cfg = Config.preset("saturation")
    stats = dict(active=200, queue=100, orders=300, pending=0, delivered=0)
    counts = dict(cross_rider_rejected=1)
    assert not outcome(cfg,stats,{},counts)
    assert "capacity" in outcome(cfg,stats,{"capacity": 1},counts)
    assert "saturation" in outcome(cfg,dict(stats,queue=99),{},counts)
    assert "drainage" in outcome(Config.preset("throughput"),stats,{},counts)


def test_audit_detects_missing_effects(dispatch_sessions):
    from uuid import uuid4
    from app.models import User, Order, Restaurant
    uid, shop = uuid4(), uuid4()
    with dispatch_sessions.begin() as db:
        instrument(db.connection())
        db.add_all([User(id=uid,role="customer"),User(id=shop,role="restaurant")])
        db.flush()
        db.add(Restaurant(id=shop,lat=0,lng=0))
        db.flush()
        db.add(Order(customer_id=uid,restaurant_id=shop,total=100,status="READY"))
    _, faults, _ = audit(dispatch_sessions)
    assert faults["lost_job"] == faults["payment_effects"] == 1


@pytest.mark.parametrize("scenario,orders,duration", [
    ("throughput", 1, 15), ("saturation", 3, 15), ("throughput", 1, 1), ("g2", 3, 95)
])
def test_loopback_and_cleanup(migrated, scenario, orders, duration):
    def schemas():
        with migrated[0].engine.connect() as conn:
            return set(conn.scalars(text("SELECT nspname FROM pg_namespace WHERE nspname ~ '^sim_tomatolive_'")))
    before = schemas()
    cmd = [sys.executable, "-B", "-m", "scripts.simulate_dispatch", scenario,
           "--orders", str(orders), "--riders", "4" if scenario=="g2" else "2",
           "--capacity", "1", "--duration", str(duration), "--poll", "0.5",
           "--delivery", "20" if scenario=="g2" or duration==1 else "0.5",
           "--subscribers", str(orders) if scenario=="g2" else "1"]
    proc = subprocess.run(cmd, cwd=Path.cwd(), capture_output=True, text=True,
                          timeout=duration + 55)
    assert schemas() == before
    if duration == 1:
        assert proc.returncode == 1, proc.stdout
        result = json.loads(proc.stdout)
        assert result["cleanup_verified"] and "deadline" in result["failures"]
        assert not result["passed"] and "post_shutdown" in result
        assert result["database"]["snapshot_delay_ms"] >= 0
        return
    assert proc.returncode == 0, proc.stdout
    result = json.loads(proc.stdout)
    assert result["cleanup_verified"] and result["passed"]
    assert result["counts"]["nearest_verified"] and result["counts"]["frames"]
    assert result["http"]["404"] == 1
    assert result["latency_ms"]["ready_to_offer_eligible"]["n"] > 0
    assert not any(result["violations"].values())
    assert not any(result["post_shutdown"]["violations"].values())
    assert result["database_probes_ms"]["pool_checkout"]["n"] > 0
    assert result["database_probes_ms"]["sql"]["n"] > 0
    assert result["pool_max_checked_out"] <= 4
    assert result["latency_ms"]["event_loop_lag"]["n"]
    assert result["wait_ms"]["create"]["n"] == result["end_to_end_ms"]["create"]["n"] == orders
    assert len(result["created_admission_offsets_ms"]) == orders
    assert all(rec["acknowledged"] == rec["cutoff"] == rec["settled"]
               for rec in result["reconciliation"].values())
    if scenario == "g2":
        assert result["latency_ms"]["ping_interval"]["n"] > 0
        assert result["database"]["expired"] >= 1 and result["database"]["delivered"] == 3
        assert result["latency_ms"]["tracking"]["n"] > 0
        assert result["counts"]["offline"] == result["counts"]["recovered"] == 1
        assert result["counts"]["eta_changes"] > 0
    elif scenario == "throughput":
        assert result["database"]["delivered"] == result["counts"]["terminal_frames"] == 1
    else:
        assert result["database"]["active"] == 2 and result["database"]["queue"] == 1


@pytest.mark.anyio
async def test_wait_and_http_and_end_to_end_are_separate(monkeypatch):
    from scripts.simulator import client as module, metrics as stats
    now = [1.]
    monkeypatch.setattr(module, "perf_counter", lambda: now[0])
    monkeypatch.setattr(stats, "perf_counter", lambda: now[0])
    m = Metrics()
    api = Client(1, Config.preset("throughput", concurrency=1), m, b"")
    async def answer(*args, **kwargs):
        now[0] += .25
        return SimpleNamespace(status_code=201, json=lambda: {})
    async with api.http:
        monkeypatch.setattr(api.http, "request", answer)
        async with api.gate.permit("offers"):
            task = asyncio.create_task(api.request("create", "/stub", expected=(201,), due=.5))
            await asyncio.sleep(0)
            assert api.gate.waiting()["create"] == 1
            now[0] += .5
        await task
    assert m.wait["create"] == [500] and m.times["create"] == [250]
    assert m.total["create"] == [750]
    assert m.arrivals == [1500] and m.times["create_schedule_lag"] == [500]
    assert m.times["create_admission_lag"] == [1000]


@pytest.mark.anyio
async def test_all_lanes_progress_under_continuous_demand():
    gate = Admission(1, Metrics())
    seen = []
    async def work(lane, i):
        async with gate.permit(lane):
            seen.append((lane, i))
            await asyncio.sleep(0)
    async with gate.permit("offers"):
        tasks = [asyncio.create_task(work(lane,i)) for lane in gate.queues for i in range(12)]
        await asyncio.sleep(0)
    await asyncio.gather(*tasks)
    for lane in gate.queues:
        assert [i for name,i in seen if name == lane] == list(range(12))
        assert lane in [name for name,_ in seen[:len(gate.rotation)]]
    assert gate.free == 1 and not any(gate.waiting().values())


@pytest.mark.anyio
async def test_work_conserving_and_cancelled_waiter():
    gate = Admission(8, Metrics())
    entered = asyncio.Event()
    release = asyncio.Event()
    async def hold():
        async with gate.permit("location"):
            if gate.free == 0:
                entered.set()
            await release.wait()
    tasks = [asyncio.create_task(hold()) for _ in range(9)]
    await asyncio.wait_for(entered.wait(), 1)
    assert gate.waiting()["location"] == 1
    tasks[-1].cancel()
    with pytest.raises(asyncio.CancelledError):
        await tasks[-1]
    release.set()
    await asyncio.gather(*tasks[:-1])
    assert gate.free == 8 and not any(gate.waiting().values())
    gate.close()
    with pytest.raises(asyncio.CancelledError):
        async with gate.permit("continue"):
            pytest.fail("admitted after cutoff")


@pytest.mark.anyio
async def test_cancellation_stage_and_permit_return(monkeypatch):
    m = Metrics()
    api = Client(1, Config.preset("throughput", concurrency=1), m, b"")
    sending = asyncio.Event()
    async def block(*args, **kw):
        sending.set()
        await asyncio.Event().wait()
    async with api.http:
        monkeypatch.setattr(api.http, "request", block)
        active = asyncio.create_task(api.request("payment", "/stub"))
        await asyncio.wait_for(sending.wait(), 1)
        queued = asyncio.create_task(api.request("offers", "/stub"))
        await asyncio.sleep(0)
        api.gate.close()
        active.cancel()
        await asyncio.gather(active, queued, return_exceptions=True)
    assert m.cancelled == {"payment.in_flight": 1, "offers.waiting": 1}
    assert api.gate.free == 1 and not m.http


@pytest.mark.anyio
async def test_full_suppression_resume_and_movement():
    rider = {"id":"test", "capacity":2}
    api = SimpleNamespace(metrics=Metrics(), request=AsyncMock(return_value={"offers":[]}),
                          ping=AsyncMock())
    scenario = Scenario(Config.preset("saturation", riders=1), None, api)
    scenario.held["test"].add("first")
    assert not scenario.full(rider)
    scenario.held["test"].add("second")
    scenario.elapsed = lambda: 0
    ticks = 0
    async def advance(at):
        nonlocal ticks
        ticks += 1
        if ticks == 2:
            scenario.held["test"].remove("second")
        if ticks > 2:
            raise asyncio.CancelledError
    scenario.wait_until = advance
    with pytest.raises(asyncio.CancelledError):
        await scenario.poll(rider,0)
    assert api.metrics.counts["polls_suppressed_full"] == 1
    api.request.assert_awaited_once()
    scenario.held["test"].add("second")
    ticks = 0
    scenario.first_offer.set()
    with pytest.raises(asyncio.CancelledError):
        await scenario.move(rider,0,0)
    assert api.ping.await_count == 2


@pytest.mark.anyio
async def test_only_acknowledged_assignments_suppress_and_release_resumes():
    rider = {"id": "r", "capacity": 1}
    api = SimpleNamespace(metrics=Metrics(), request=AsyncMock())
    scenario = Scenario(Config.preset("throughput", riders=1, capacity=1, delivery=0), None, api)
    offer = {"offer_id":"a", "order_id":"o"}
    api.request.return_value = None
    await scenario.cycle(rider,offer)
    assert not scenario.full(rider)
    api.request.return_value = offer
    observed = []
    async def transition(oid, actor, status):
        observed.append((status,scenario.full(actor)))
    api.status = transition
    await scenario.cycle(rider,offer)
    assert observed == [("PICKED_UP",True), ("DELIVERED",False)]


def test_ping_cadence_no_replay_and_schedule_lag():
    assert next_tick(5,16.5,5) == (20,2)
    assert next_tick(20,20.4,5) == (25,0)
    cfg = Config.preset("saturation")
    assert ping_schedule(cfg,0,120) == 23
    assert ping_schedule(Config.preset("g2"),99,65) == 0
    m = Metrics()
    m.arrival("location", 5, 5, 6, 0)
    m.arrival("location", 10, 10, 17, 0)
    assert m.intervals[0] == [11000] and m.ping_lag[0] == [1000,7000]
    assert ping_schedule(cfg,0,17)-len(m.ping_lag[0]) == 1


def test_late_commit_does_not_repair_failed_deadline():
    stats = dict.fromkeys(EFFECTS.values(),0)
    report = dict(database=stats, failures=["deadline","missing_payment"], acknowledgements={})
    reconcile(report,(dict(stats,paid=1),{},[]))
    assert not report["passed"] and "deadline" in report["failures"]
    assert report["reconciliation"]["payment"]["late_delta"] == 1
    assert "late_commit" in report["failures"] and "acknowledgement_mismatch" in report["failures"]


def test_62_incomplete_orders_cannot_pass():
    cfg = Config.preset("saturation")
    stats = dict(orders=300,active=196,queue=42,pending=4,delivered=0)
    faults = dict(pre_ready_backlog=62, missing_payment=6, lost_job=0)
    failed = outcome(cfg,stats,faults,dict(cross_rider_rejected=1))
    assert set(failed)=={"pre_ready_backlog","missing_payment","saturation"}


def test_pre_ready_missing_and_duplicate_effects(dispatch_sessions):
    from uuid import uuid4
    from app.models import User, Order, Restaurant, Payment, PaymentEvent
    uid, shop, oid = uuid4(), uuid4(), uuid4()
    with dispatch_sessions.begin() as db:
        instrument(db.connection())
        db.add_all([User(id=uid,role="customer"), User(id=shop,role="restaurant")])
        db.flush()
        db.add(Restaurant(id=shop,lat=0,lng=0))
        db.flush()
        db.add(Order(id=oid,customer_id=uid,restaurant_id=shop,total=100,status="PLACED"))
    _, faults, _ = audit(dispatch_sessions)
    assert faults["pre_ready_backlog"] == faults["missing_payment"] == 1
    assert faults["lost_job"] == faults["duplicate_payment"] == 0
    with dispatch_sessions.begin() as db:
        db.add(Payment(order_id=oid,amount=100,status="SUCCEEDED"))
        for i in range(2):
            db.add(PaymentEvent(provider_event_id=str(i), order_id=oid, payload_hash="a"*64,
                                outcome="APPLIED"))
    _, faults, _ = audit(dispatch_sessions)
    assert faults["duplicate_payment"] == faults["payment_effects"] == 1
    assert faults["missing_payment"] == faults["lost_job"] == 0


def test_join_timeout_blocks_cleanup():
    life = Lifetime(server_stopped=False)
    server = SimpleNamespace(should_exit=False)
    bounds = []
    thread = SimpleNamespace(join=lambda timeout:bounds.append(timeout),is_alive=lambda:True)
    with pytest.raises(CleanupUnsafe):
        stop_server(server,thread,life)
    assert server.should_exit and bounds == [15]
    with pytest.raises(CleanupUnsafe):
        life.verify()
    thread.is_alive = lambda:False
    stop_server(server,thread,life)
    life.connections = 1
    with pytest.raises(CleanupUnsafe):
        life.verify()
    life.connections = 0
    life.verify()


def test_observer_closed_and_errors_propagate(dispatch_sessions):
    from sqlalchemy.exc import ProgrammingError
    pool = dispatch_sessions.kw["bind"].pool
    initial = pool.checkedout()
    with pytest.raises(ProgrammingError):
        audit(dispatch_sessions)  # No simulator observation table in this new schema.
    assert pool.checkedout() == initial
    with dispatch_sessions.begin() as db:
        instrument(db.connection())
    audit(dispatch_sessions)
    assert pool.checkedout() == initial


def test_driver_timeout_retains_schema(monkeypatch):
    from scripts import simulate_dispatch as cli
    bounds = []
    driver = SimpleNamespace(start=lambda: None, join=lambda timeout: bounds.append(timeout),
                             is_alive=lambda: True)
    monkeypatch.setattr(cli, "Thread", lambda **kw: driver)
    life = Lifetime()
    with pytest.raises(CleanupUnsafe):
        cli.bounded_driver(life, 1, Config.preset("saturation"), None, b"")
    assert bounds == [150]
    with pytest.raises(CleanupUnsafe):
        life.verify()


def test_cutoff_snapshot_is_repeatable(dispatch_sessions):
    from sqlalchemy import event
    from uuid import uuid4
    from app.models import User, Order, Restaurant
    uid, shop = uuid4(), uuid4()
    with dispatch_sessions.begin() as db:
        instrument(db.connection())
        db.add_all([User(id=uid, role="customer"), User(id=shop, role="restaurant")])
        db.flush()
        db.add(Restaurant(id=shop, lat=0, lng=0))
    engine = dispatch_sessions.kw["bind"]
    inserted = False

    def concurrent_commit(conn, cursor, statement, *args):
        nonlocal inserted
        if not inserted and "faults" in statement:
            inserted = True
            with dispatch_sessions.begin() as other:
                other.add(Order(customer_id=uid, restaurant_id=shop, total=100, status="PLACED"))

    event.listen(engine, "after_cursor_execute", concurrent_commit)
    try:
        stats, faults, _ = audit(dispatch_sessions)
    finally:
        event.remove(engine, "after_cursor_execute", concurrent_commit)
    assert inserted and stats["orders"] == faults["pre_ready_backlog"] == 0
    settled, faults, _ = audit(dispatch_sessions)
    assert settled["orders"] == faults["pre_ready_backlog"] == 1
