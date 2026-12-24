"""Loopback-only API driver. No credentials, request bodies or actor IDs in reports."""
import asyncio
from collections import deque
from contextlib import asynccontextmanager
import hashlib
import hmac
import json
from time import perf_counter, time

import httpx


def auth(actor):
    return {"Authorization": "Bearer " + actor["token"]} if actor else {}


class Admission:
    """One rotating cursor, FIFO within each lane. Skip empty lanes without idling."""
    rotation = ("accept", "continue", "location", "create", "continue",
                "accept", "offers", "location", "continue", "location")

    def __init__(self, limit, metrics):
        self.queues = {lane: deque() for lane in self.rotation}
        self.free = limit
        self.cursor = 0
        self.metrics = metrics
        self.deadline = float("inf")
        self.closed = False

    def waiting(self):
        return {lane: len(q) for lane, q in self.queues.items()}

    def close(self):
        self.closed = True
        for queue in self.queues.values():
            while queue:
                queue.popleft().cancel()

    def pump(self):
        while self.free and not self.closed and perf_counter() < self.deadline:
            for _ in self.rotation:
                queue = self.queues[self.rotation[self.cursor]]
                self.cursor = (self.cursor + 1) % len(self.rotation)
                while queue and queue[0].cancelled():
                    queue.popleft()
                if queue:
                    self.free -= 1
                    queue.popleft().set_result(None)
                    break
            else:
                return

    @asynccontextmanager
    async def permit(self, lane):
        if self.closed or perf_counter() >= self.deadline:
            raise asyncio.CancelledError
        ticket = asyncio.get_running_loop().create_future()
        queue = self.queues[lane]
        queue.append(ticket)
        self.pump()
        counts = self.metrics.counts
        counts["peak_waiters"] = max(counts["peak_waiters"], sum(self.waiting().values()))
        try:
            await ticket
            if self.closed or perf_counter() >= self.deadline:
                raise asyncio.CancelledError
            yield
        finally:
            if ticket.cancelled():
                if ticket in queue:
                    queue.remove(ticket)
            else:
                self.free += 1
            self.pump()


class Client:
    def __init__(self, port, cfg, metrics, signing):
        self.metrics = metrics
        self.signing = signing
        self.gate = Admission(cfg.concurrency, metrics)
        self.http = httpx.AsyncClient(
            base_url=f"http://127.0.0.1:{port}", trust_env=False, follow_redirects=False,
            limits=httpx.Limits(max_connections=cfg.concurrency+cfg.subscribers),
            timeout=10)
        self.pings = {}

    async def request(self, label, path, actor=None, body=None, headers=None,
                      expected=(200,), raw=None, due=None, rider=None):
        lane = {"payment": "continue", "status": "continue", "actors": "create",
                "ownership_probe": "accept"}.get(label, label)
        stage = body["status"] if label == "status" else label
        submitted = perf_counter()
        m = self.metrics
        m.submitted[stage] += 1
        phase = "waiting"
        try:
            async with self.gate.permit(lane):
                start = perf_counter()
                m.admitted[stage] += 1
                m.wait[label].append((start-submitted)*1000)
                if due is not None:
                    m.arrival(label, due, submitted, start, rider)
                phase = "in_flight"
                response = await self.http.request(
                    "GET" if body is None and raw is None else "POST", path,
                    json=body, content=raw, headers={**auth(actor), **(headers or {})})
                m.record(label, start, response.status_code)
                m.total[label].append((perf_counter()-submitted)*1000)
                if response.status_code not in expected:
                    raise RuntimeError(f"{label} HTTP {response.status_code}")
                if response.status_code == 409:
                    return None
                if response.status_code < 300:
                    m.ack[stage] += 1
                    for key, value in m.lifecycle().items():
                        m.backlog[key] = max(m.backlog[key], value)
                return response.json()
        except asyncio.CancelledError:
            m.cancelled[f"{stage}.{phase}"] += 1
            raise

    async def pay(self, oid, index):
        raw = json.dumps({"id": f"sim-{index}", "type": "payment.succeeded",
                          "data": {"order_id": oid, "amount": 100}}).encode()
        stamp = str(int(time()))
        mac = hmac.new(self.signing, stamp.encode()+b"."+raw, hashlib.sha256).hexdigest()
        await self.request("payment", "/api/payments/webhook", raw=raw, headers={
            "Content-Type": "application/json", "X-Signature": f"t={stamp},v1={mac}"})

    async def status(self, oid, actor, status):
        data = await self.request("status", f"/api/orders/{oid}/status", actor, {"status": status})
        if data["status"] != status:
            raise RuntimeError("wrong status")

    async def ping(self, actor, point, due=None, rider=None):
        started = perf_counter()
        receipt = await self.request("location", f"/api/riders/{actor['id']}/location", actor,
                                     point, due=due, rider=rider)
        if not receipt["updated"]:
            raise RuntimeError("stale synthetic ping")
        self.pings[(receipt["received_at"].replace("Z", "+00:00"), receipt["version"],
                    point["lat"], point["lng"])] = started

    async def track(self, oid, customer):
        last_version = last_eta = None
        start = perf_counter()
        async with self.http.stream("GET", f"/api/orders/{oid}/track",
                                    headers=auth(customer), timeout=25) as response:
            self.metrics.record("sse_open", start, response.status_code)
            if response.status_code != 200:
                raise RuntimeError("SSE rejected")
            async for line in response.aiter_lines():
                if not line.startswith("data:"):
                    continue
                frame = json.loads(line[5:])
                if not frame:
                    continue
                if frame["order_id"] != oid:
                    raise RuntimeError("foreign SSE frame")
                self.metrics.counts["frames"] += 1
                loc = frame["location"]
                if loc and loc["version"] != last_version:
                    if last_version is not None:
                        self.metrics.counts["location_changes"] += 1
                        key = (loc["received_at"].replace("Z", "+00:00"), loc["version"],
                               loc["lat"], loc["lng"])
                        if key in self.pings:
                            self.metrics.times["tracking"].append((perf_counter()-self.pings[key])*1000)
                    last_version = loc["version"]
                eta = frame["eta"]["seconds"]
                if eta is not None:
                    if last_eta is not None and last_eta != eta:
                        self.metrics.counts["eta_changes"] += 1
                    last_eta = eta
                if frame["status"] == "DELIVERED":
                    self.metrics.counts["terminal_frames"] += 1
                    return
        raise RuntimeError("SSE ended early")
