import asyncio
from datetime import datetime, timedelta, timezone
from time import time
from uuid import uuid4

import pytest

from app.modules.tracking.eta import Motion, Sample, estimate, metres
from app.modules.tracking.router import events
from app.modules.tracking.service import Subscription, TrackingHub
from app.modules.tracking import router

NOW = datetime.now(timezone.utc)


def sample(lng, age, version):
    stamp = NOW - timedelta(seconds=age)
    return Sample((0, lng), stamp, stamp, version)


def test_distance_and_route():
    assert metres((0, 179.999), (0, -179.999)) == pytest.approx(222.39, abs=.01)
    args = (10, (0, .001), (0, 0), (0, .003))
    assert estimate(*args, False)["seconds"] == 45
    assert estimate(*args, True)["seconds"] == 23


@pytest.mark.parametrize("second,reason", [
    (sample(0, 5, 2), "stationary"),
    (sample(.001, 10, 2), "out_of_order"),
    (sample(.001, 11, 2), "out_of_order"),
    (sample(.001, 5, 1), "out_of_order"),
    (sample(1, 5, 2), "implausible_speed"),
    (sample(.001, 60, 2), "invalid_time"),
    (sample(.001, -1, 2), "invalid_time"),
    (sample(.00001, 9, 2), "insufficient_history"),
])
def test_motion_rejections(second, reason):
    motion = Motion()
    first = sample(0, 10, 1)
    assert motion.measure(first, NOW) == motion.measure(first, NOW) == (None, "insufficient_history")
    assert motion.measure(second, NOW) == (None, reason)


def test_motion_ages_out_and_recovers_from_jump():
    motion = Motion()
    motion.measure(sample(0, 59, 1), NOW)
    assert motion.measure(sample(1, 56, 2), NOW)[0] is None
    good = sample(.0005, 54, 3)
    assert motion.measure(good, NOW)[0] == pytest.approx(11.1195, abs=.001)
    assert motion.measure(good, NOW + timedelta(seconds=1))[0] is None


def test_queue_heartbeat_and_expiry():
    async def run():
        sub = Subscription(uuid4(), uuid4(), int(time()) + 30, {"status": "READY"})
        stream = events(sub, sub.last, heartbeat=.02)
        assert "event: snapshot" in await anext(stream)
        sub.publish(dict(sub.last))
        assert sub.queue.empty()
        assert "event: heartbeat" in await asyncio.wait_for(anext(stream), 1)
        for n in range(100):
            sub.publish({"status": "READY", "version": n})
        assert sub.queue.qsize() == sub.queue.maxsize == 1
        assert '"version":99' in await anext(stream)
        sub.expiry = time() - 1
        assert await anext(stream, None) is None

    asyncio.run(run())


def test_blocked_send_releases_subscription():
    async def run():
        hub = TrackingHub()
        hub.limits = hub.limits.model_copy(update={"send_seconds": .03})
        sub = Subscription(uuid4(), uuid4(), int(time()) + 30, {"status": "READY"})
        hub.subscribers.add(sub)
        blocked = asyncio.Event()

        async def send(message):
            if message["type"] == "http.response.body":
                await blocked.wait()

        response = router.TrackingResponse(hub, sub)
        await asyncio.wait_for(response({}, asyncio.Queue().get, send), 1)
        assert not hub.subscribers

    asyncio.run(run())

def test_coordinate_edges_and_minimum_interval():
    assert metres((0, -180), (0, 180)) == 0
    assert metres((90, -45), (90, 135)) == 0
    assert metres((-90, 0), (90, 180)) == pytest.approx(20015114, abs=1)
    assert estimate(5, (0, 0), None, (0, 0), True)["seconds"] == 0
    for point in [(float("nan"), 0), (0, float("inf")), (91, 0), (0, -181)]:
        with pytest.raises(ValueError):
            metres(point, (0, 0))
    for speed in (0, -1, float("nan"), float("inf")):
        with pytest.raises(ValueError):
            estimate(speed, (0, 0), None, (0, 0), True)
    motion = Motion()
    motion.measure(sample(0, 3, 1), NOW)
    assert motion.measure(sample(.0001, 1, 2), NOW)[0] == pytest.approx(5.55975, abs=.001)


def test_snapshot_inputs_and_history_isolation():
    from types import SimpleNamespace
    from app.modules.tracking.service import snapshot

    row = SimpleNamespace(id=uuid4(), customer_id=uuid4(), version=1, status="READY",
                          assignment=uuid4(), now=NOW, received_at=NOW, observed_at=NOW,
                          lat=0, lng=0, location_version=2, pickup_lat=0, pickup_lng=0,
                          delivery_lat=0, delivery_lng=.003)
    hub = TrackingHub()
    hub.render(row)
    history = hub.history[row.id][2]
    assert len(history.samples) == 1
    row.assignment = uuid4()
    assert hub.render(row)["eta"]["reason"] == "insufficient_history"
    assert history is not hub.history[row.id][2]
    row.received_at = NOW - timedelta(seconds=60)
    assert not snapshot(row, Motion())["fresh"]
    row.received_at = NOW
    row.pickup_lat = None
    assert snapshot(row, Motion())["eta"]["reason"] == "missing_pickup"
    row.status = "PICKED_UP"
    assert snapshot(row, Motion())["eta"]["reason"] == "insufficient_history"
    row.lng = float("nan")
    state = snapshot(row, Motion())
    assert state["location"] is None and state["eta"]["reason"] == "invalid_location"


def test_terminal_pressure_and_revocation():
    async def run():
        initial = {"status": "READY"}
        sub = Subscription(uuid4(), uuid4(), int(time()) + 30, initial)
        stream = events(sub, initial)
        await anext(stream)
        for status in ["PICKED_UP", "DELIVERED", "READY"]:
            sub.publish({"status": status})
        assert sub.queue.qsize() == 1
        final = await anext(stream)
        assert "event: terminal" in final and "DELIVERED" in final
        assert await anext(stream, None) is None
        sub = Subscription(uuid4(), uuid4(), int(time()) + 30, initial)
        stream = events(sub, initial)
        sub.publish({"status": "PICKED_UP"})
        sub.publish(None)
        assert await anext(stream, None) is None

    asyncio.run(run())


def test_blocked_jwt_expiry_and_terminal_backpressure():
    async def run(expiring):
        hub = TrackingHub()
        sub = Subscription(uuid4(), uuid4(), time() + (.1 if expiring else 30), {"status": "READY"})
        hub.subscribers.add(sub)
        waiting, release = asyncio.Event(), asyncio.Event()
        frames = []

        async def send(message):
            if message.get("body"):
                waiting.set()
                await release.wait()
                frames.append(message["body"])

        task = asyncio.create_task(router.TrackingResponse(hub, sub)({}, asyncio.Queue().get, send))
        await asyncio.wait_for(waiting.wait(), 1)
        for i in range(50):
            sub.publish({"status": "READY", "version": i})
        sub.publish({"status": "CANCELLED"})
        if not expiring:
            release.set()
        await asyncio.wait_for(task, 2)
        assert not hub.subscribers
        if expiring:
            assert not frames
        else:
            assert len(frames) == 2 and b"event: terminal" in frames[-1]

    asyncio.run(run(False))
    asyncio.run(run(True))
