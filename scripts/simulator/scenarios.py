import asyncio
from collections import defaultdict
from dataclasses import dataclass
from math import ceil, cos, isfinite, sin
from random import Random
from time import perf_counter, process_time

from sqlalchemy import text

from app.modules.dispatch.worker import run_once
from app.modules.tracking.eta import metres
from app.modules.tracking.service import run_db
from scripts.simulator.metrics import audit

CENTER = {"lat": 12.9716, "lng": 77.5946}


@dataclass(frozen=True)
class Config:
    scenario: str
    riders: int = 100
    orders: int = 300
    capacity: int = 2
    rate: float = 3
    ping: float = 5
    speed: float = 5
    poll: float = 2
    accept_delay: float = 0
    delivery: float = 5
    concurrency: int = 8
    subscribers: int = 0
    seed: int = 42
    duration: float = 120

    @classmethod
    def preset(cls, scenario, **options):
        defaults = (dict(orders=200, subscribers=8, delivery=20, rate=2, duration=180)
                    if scenario == "g2" else {})
        return cls(scenario, **{**defaults, **options})

    def __post_init__(self):
        if self.scenario not in ("saturation", "throughput", "g2"):
            raise ValueError("Unknown scenario")
        for key, low, high in (
            ("riders", 1, 100), ("orders", 1, 300), ("capacity", 1, 10),
            ("rate", .1, 30), ("ping", 1, 30), ("speed", 0, 20),
            ("poll", .25, 10), ("accept_delay", 0, 29), ("delivery", 0, 120),
            ("concurrency", 1, 16), ("subscribers", 0, min(32, self.orders)),
            ("duration", 1, 240),
        ):
            value = getattr(self, key)
            if not isfinite(value) or not low <= value <= high:
                raise ValueError(f"{key} outside {low}..{high}")
        if self.scenario == "g2" and (self.riders < 2 or self.duration < 75
                                     or not self.subscribers or not self.speed):
            raise ValueError("G2 requires movement, subscribers, two riders and at least 75s")


def point(phase, seconds, speed):
    # Local circular path, 200 m radius, at approximately speed m/s.
    angle = phase + seconds*speed/200
    return dict(lat=CENTER["lat"] + .0018*sin(angle), lng=CENTER["lng"] + .00185*cos(angle))


def next_tick(due, now, period):
    """Keep the original phase without replaying a backlog."""
    missed = max(0, int((now-due)//period))
    return due+(1+missed)*period, missed


def ping_schedule(cfg, rider, elapsed):
    """Count scheduled ticks through the cutoff, excluding deliberate silence."""
    first = cfg.ping*(1+rider/cfg.riders)
    ticks = max(0, ceil((elapsed-first)/cfg.ping))
    if paused(cfg, rider, 0):
        ticks -= min(ticks, max(0, ceil((66-first)/cfg.ping)))
    return ticks


def paused(cfg, index, seconds):
    return cfg.scenario == "g2" and index == cfg.riders-1 and seconds < 66


def snapshot(factory, silent):
    with factory() as db:
        return db.execute(text("""
            SELECT (SELECT count(*) FROM dispatch_jobs WHERE state!='COMPLETED'),
                   (SELECT count(*) FROM assignments WHERE released_at IS NULL),
                   (SELECT count(*) FROM orders WHERE status='DELIVERED'),
                   received_at<=clock_timestamp()-interval '60 seconds'
            FROM rider_locations WHERE rider_id=CAST(:id AS uuid)
        """), {"id": silent}).one()


def nearest(factory):
    with factory() as db:
        pickup = db.execute(text("SELECT lat,lng FROM restaurants")).one()
        return str(min((metres(pickup, (lat,lng)), rider) for rider,lat,lng in
                       db.execute(text("SELECT rider_id,lat,lng FROM rider_locations")))[1])


def first_rider(factory):
    with factory() as db:
        return str(db.scalar(text("SELECT rider_id FROM offers ORDER BY offered_at LIMIT 1")))


class Scenario:
    def __init__(self, cfg, factory, client):
        self.cfg, self.factory, self.api = cfg, factory, client
        self.m = client.metrics
        self.stop = asyncio.Event()
        self.first_offer = asyncio.Event()
        self.claimed = set()
        self.ignored = set()
        self.started = 0
        self.checked_owner = False
        self.finished = False
        self.held = defaultdict(set)

    def full(self, rider):
        return len(self.held[rider["id"]]) == rider["capacity"] == self.cfg.capacity

    async def lag(self):
        while True:
            due = perf_counter()+.1
            await asyncio.sleep(.1)
            self.m.times["event_loop_lag"].append(max(0, perf_counter()-due)*1000)

    def elapsed(self):
        return perf_counter()-self.started

    async def wait_until(self, at):
        await asyncio.sleep(max(0, at-self.elapsed()))

    async def worker(self):
        while not self.stop.is_set():
            worked = await run_db(run_once, self.factory, 5.0)
            self.m.counts["worker_polls"] += 1
            if worked:
                self.m.counts["worker_processed"] += 1
                if not self.first_offer.is_set():
                    if await run_db(first_rider, self.factory) != self.closest:
                        raise RuntimeError("First offer not nearest")
                    self.m.counts["nearest_verified"] = 1
                    self.first_offer.set()
            else:
                await asyncio.sleep(.25)

    async def create(self, i):
        await self.wait_until(i/self.cfg.rate)
        customer = self.actors["customers"][i % self.cfg.riders]
        shop = self.actors["restaurants"][0]
        result = await self.api.request("create", "/api/orders", customer,
            {"restaurant_id": shop["id"], "delivery_location": {"lat": 12.976, "lng": 77.601}},
            {"Idempotency-Key": f"sim-{i}"}, expected=(201,), due=self.started+i/self.cfg.rate)
        oid = result["id"]
        self.m.counts["created"] += 1
        if i < self.cfg.subscribers:
            self.spawn(self.api.track(oid, customer))
        await self.api.pay(oid, i)
        await self.api.status(oid, shop, "ACCEPTED")
        await self.api.status(oid, shop, "READY")
        self.m.counts["ready"] += 1

    async def cycle(self, rider, offer):
        oid = offer["order_id"]
        url = f"/api/riders/{rider['id']}/offers/{offer['offer_id']}/accept"
        if not self.checked_owner and self.cfg.riders > 1:
            self.checked_owner = True
            other = next(x for x in self.actors["riders"] if x != rider)
            await self.api.request("ownership_probe", url, other, {}, expected=(404,))
            self.m.counts["cross_rider_rejected"] += 1
        await asyncio.sleep(self.cfg.accept_delay)
        accepted = await self.api.request("accept", url, rider, {}, expected=(200,409))
        if accepted is None:
            self.m.counts["accept_conflicts"] += 1
            return
        if accepted["order_id"] != oid or accepted["offer_id"] != offer["offer_id"]:
            raise RuntimeError("offer mismatch")
        self.m.counts["accepted"] += 1
        self.held[rider["id"]].add(oid)
        if self.cfg.scenario != "saturation":
            await self.api.status(oid, rider, "PICKED_UP")
            await asyncio.sleep(self.cfg.delivery)
            # Resume discovery before the release transaction can commit.
            self.held[rider["id"]].discard(oid)
            await self.api.status(oid, rider, "DELIVERED")
            self.m.counts["delivered"] += 1

    async def poll(self, rider, i):
        cfg = self.cfg
        due = i*cfg.poll/cfg.riders
        while True:
            await self.wait_until(due)
            if self.full(rider):
                self.m.counts["polls_suppressed_full"] += 1
            elif not paused(cfg, i, self.elapsed()):
                data = await self.api.request("offers", f"/api/riders/{rider['id']}/offers",
                                              rider, due=self.started+due)
                for offer in data["offers"]:
                    key = offer["offer_id"]
                    if key in self.claimed:
                        continue
                    self.claimed.add(key)
                    if cfg.scenario == "g2" and not self.ignored:
                        self.ignored.add(key)
                        self.m.counts["ignored"] += 1
                    else:
                        self.spawn(self.cycle(rider, offer))
            due, skipped = next_tick(due, self.elapsed(), cfg.poll)
            self.m.counts["poll_ticks_missed"] += skipped

    async def move(self, rider, i, phase):
        cfg = self.cfg
        due = cfg.ping*(1+i/cfg.riders)
        while True:
            await self.wait_until(due)
            elapsed = self.elapsed()
            if not paused(cfg, i, elapsed):
                # Keep the initial nearest-rider reference stable even on a slow first offer.
                position_time = elapsed if self.first_offer.is_set() else 0
                await self.api.ping(rider, point(phase, position_time, cfg.speed), self.started+due, i)
            else:
                self.m.counts["intentional_silent_ticks"] += 1
            due, _ = next_tick(due, self.elapsed(), cfg.ping)

    async def monitor(self):
        c = self.m.counts
        cfg = self.cfg
        while True:
            queue, active, delivered, offline = await run_db(
                snapshot, self.factory, self.actors["riders"][-1]["id"])
            c["peak_queue_sampled"] = max(c["peak_queue_sampled"], queue)
            c["peak_active_sampled"] = max(c["peak_active_sampled"], active)
            c["pool_peak_sampled"] = max(c["pool_peak_sampled"], self.factory.kw["bind"].pool.checkedout())
            if cfg.scenario == "g2":
                if offline:
                    c["offline"] = 1
                elif c["offline"]:
                    c["recovered"] = 1
                if not c["recovered"]:
                    await asyncio.sleep(.5)
                    continue
            if cfg.scenario == "saturation":
                target = min(cfg.orders, cfg.capacity*cfg.riders)
                done = (c["ready"] == cfg.orders and active == target and c["accepted"] == target
                        and queue == cfg.orders-target and (not cfg.subscribers or c["frames"]))
            else:
                done = (delivered == c["delivered"] == cfg.orders and not queue
                        and c["terminal_frames"] == cfg.subscribers)
            if done:
                self.finished = True
                return
            await asyncio.sleep(.5)

    async def run(self):
        cfg = self.cfg
        self.actors = await self.api.request("actors", "/api/eval/actors", body={
            "riders": cfg.riders, "customers": cfg.riders, "restaurants": 1,
            "near": CENTER, "rider_capacity": cfg.capacity})
        rng = Random(cfg.seed)
        phases = [rng.uniform(0, 6.283185307) for _ in range(cfg.riders)]
        riders = self.actors["riders"]
        async with asyncio.TaskGroup() as initial:
            for rider, phase in zip(riders, phases, strict=True):
                initial.create_task(self.api.ping(rider, point(phase, 0, cfg.speed)))
        self.closest = await run_db(nearest, self.factory)
        # Keep setup outside the measured interval.
        self.m = self.api.metrics = self.api.gate.metrics = type(self.m)()
        self.started = self.m.start = perf_counter()
        gate = self.api.gate
        gate.deadline = self.started + cfg.duration
        cpu = process_time()
        async with asyncio.TaskGroup() as tasks:
            running = []
            def spawn(coro):
                running.append(tasks.create_task(coro))
            self.spawn = spawn
            spawn(self.worker())
            spawn(self.lag())
            for i,rider in enumerate(riders):
                spawn(self.poll(rider, i))
                spawn(self.move(rider, i, phases[i]))
            for i in range(cfg.orders):
                spawn(self.create(i))
            monitor = tasks.create_task(self.monitor())
            try:
                await asyncio.wait([monitor], timeout=max(0, gate.deadline-perf_counter()))
            finally:
                stopped = perf_counter()
                elapsed = stopped-self.started
                cpu = process_time()-cpu
                self.finished = self.finished and stopped < gate.deadline
                if not self.finished:
                    self.m.counts["deadline"] = 1
                waiting = gate.waiting()
                in_flight = cfg.concurrency-gate.free
                gate.close()
                self.stop.set()
                monitor.cancel()
                for task in running:
                    task.cancel()
            # Begin a consistent read while cancelled callers unwind.
            final = await run_db(audit, self.factory, next(iter(self.ignored), None),
                                 min(stopped, gate.deadline))
        for i in range(cfg.riders):
            scheduled = ping_schedule(cfg, i, min(elapsed, cfg.duration))
            self.m.counts["scheduled_ping_ticks"] += scheduled
            self.m.missed[i] = max(0, scheduled-len(self.m.ping_lag[i]))
        report = self.m.report(cfg, final, elapsed, cpu)
        report["scheduling"] = dict(policy="weighted round robin, FIFO within lanes",
            rotation=gate.rotation, waiting_at_stop=waiting, permits_in_use_at_stop=in_flight,
            suppression="only fully acknowledged capacity until delivery starts")
        report["counts"].setdefault("polls_suppressed_full", 0)
        report["counts"]["missed_ping_ticks"] = sum(self.m.missed.values())
        if not self.finished:
            report["failures"].append("deadline")
        report["passed"] = not report["failures"]
        return report
