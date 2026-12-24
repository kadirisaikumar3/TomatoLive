"""One read-only PostgreSQL sampler per application process."""
import asyncio
from dataclasses import dataclass, field
import logging
from time import monotonic, time
from uuid import UUID

import anyio
from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import and_, func, select, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import aliased

from app.core.db import SessionFactory
from app.core.errors import APIError
from app.modules.auth.models import Role, User
from app.modules.auth.security import active_user, verified_claims
from app.modules.dispatch.models import Assignment, DispatchJob
from app.modules.orders.models import Order
from app.modules.riders.models import OFFLINE, Restaurant, Rider, RiderLocation
from app.modules.tracking.eta import Motion, Sample, estimate, valid_point

TERMINAL = {"DELIVERED", "CANCELLED"}
logger = logging.getLogger(__name__)


class TrackingLimits(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="TRACKING_", allow_inf_nan=False)
    max_streams: int = Field(300, ge=1, le=600)
    lifetime_seconds: int = Field(300, ge=30, le=3600)
    poll_seconds: float = Field(1, ge=.25, le=5)
    heartbeat_seconds: int = Field(15, ge=5, le=30)
    query_seconds: int = Field(3, ge=1, le=10)
    send_seconds: int = Field(10, ge=1, le=30)


async def run_db(fn, *args):
    """Keep the tracking lock until the thread has actually closed its session."""
    work = asyncio.create_task(asyncio.to_thread(fn, *args))
    try:
        return await asyncio.shield(work)
    except asyncio.CancelledError:
        with anyio.CancelScope(shield=True):
            while not work.done():
                try:
                    await asyncio.shield(work)
                except asyncio.CancelledError:
                    continue
                except Exception:
                    break
            if not work.cancelled():
                work.exception()
        raise


def read_orders(db, ids, owner=None, *, support=False):
    rider_user = aliased(User)
    query = (
        select(Order.id, Order.customer_id, Order.status, Order.version,
               Order.delivery_lat, Order.delivery_lng,
               Restaurant.lat.label("pickup_lat"), Restaurant.lng.label("pickup_lng"),
               Assignment.id.label("assignment"), RiderLocation.lat, RiderLocation.lng,
               RiderLocation.version.label("location_version"), RiderLocation.observed_at,
               RiderLocation.received_at, func.statement_timestamp().label("now"))
        .select_from(Order)
        .join(User, User.id == Order.customer_id)
        .join(Restaurant, Restaurant.id == Order.restaurant_id)
        .outerjoin(Assignment, and_(Assignment.order_id == Order.id,
                                    Assignment.released_at.is_(None)))
        .outerjoin(Rider, and_(Rider.id == Assignment.rider_id, Rider.is_active))
        .outerjoin(rider_user, and_(rider_user.id == Rider.id, rider_user.is_active))
        .outerjoin(RiderLocation, RiderLocation.rider_id == rider_user.id)
        .where(Order.id.in_(ids), User.is_active, User.role == Role.CUSTOMER)
    )
    if owner is not None:
        query = query.where(Order.customer_id == owner)
    if support:
        query = query.outerjoin(DispatchJob, DispatchJob.order_id == Order.id).add_columns(
            Order.created_at, Order.updated_at, Assignment.assigned_at,
            DispatchJob.state.label("dispatch_state"),
            (DispatchJob.last_error == "NO_ELIGIBLE_SLOT").label("no_slot"),
        )
    return {row.id: row for row in db.execute(query)}


def snapshot(row, motion):
    terminal = row.status in TERMINAL
    location = None
    fresh = False
    eta = None
    if terminal:
        reason = "terminal"
    elif not row.assignment:
        reason = "unassigned"
    elif row.received_at is None:
        reason = "location_unavailable"
    elif not valid_point((row.lat, row.lng)):
        reason = "invalid_location"
    else:
        observed = row.observed_at
        location = dict(lat=row.lat, lng=row.lng, version=row.location_version,
                        observed_at=observed.isoformat() if observed else None,
                        received_at=row.received_at.isoformat())
        fresh = row.now - OFFLINE < row.received_at <= row.now
        if not fresh or (observed and observed <= row.now - OFFLINE):
            reason = "stale_location"
        elif not observed:
            reason = "missing_timestamp"
        else:
            point = (row.lat, row.lng)
            speed, reason = motion.measure(
                Sample(point, observed, row.received_at, row.location_version), row.now)
            if not valid_point((row.delivery_lat, row.delivery_lng)):
                reason = "missing_destination"
            elif row.status != "PICKED_UP" and not valid_point((row.pickup_lat, row.pickup_lng)):
                reason = "missing_pickup"
            elif speed is not None:
                eta = estimate(speed, point, (row.pickup_lat, row.pickup_lng),
                               (row.delivery_lat, row.delivery_lng), row.status == "PICKED_UP")
    return dict(order_id=str(row.id), status=row.status, version=row.version,
                assignment_id=str(row.assignment) if row.assignment and not terminal else None,
                location=location, fresh=fresh, eta=eta or dict(
                    seconds=None, speed_mps=None, basis=None, reason=reason))


@dataclass(eq=False)
class Subscription:
    order: UUID
    owner: UUID
    expiry: int
    last: dict | None
    queue: asyncio.Queue = field(default_factory=lambda: asyncio.Queue(maxsize=1))
    revoked: asyncio.Event = field(default_factory=asyncio.Event)
    sending: anyio.CancelScope | None = None

    def publish(self, value):
        if value is None:
            self.revoked.set()
            if self.sending is not None:
                self.sending.cancel()
        elif self.revoked.is_set() or self.last["status"] in TERMINAL or value == self.last:
            return
        if self.queue.full():
            self.queue.get_nowait()
        self.queue.put_nowait(value)
        self.last = value


class TrackingHub:
    def __init__(self, factory=SessionFactory, interval=None, limit=None):
        self.factory = factory
        self.limits = TrackingLimits()
        self.interval = interval or self.limits.poll_seconds
        self.limit = limit or self.limits.max_streams
        self.timeout = text(f"SET LOCAL statement_timeout = '{self.limits.query_seconds}s'")
        self.subscribers = set()
        self.history = {}
        self.recent = {}
        self.opening = 0
        self.gate = asyncio.Lock()
        self.stopped = asyncio.Event()

    async def __aenter__(self):
        self.task = asyncio.create_task(self.run())
        return self

    async def __aexit__(self, *args):
        self.stopped.set()
        for sub in tuple(self.subscribers):
            if sub.last["status"] not in TERMINAL:
                sub.publish(None)
            self.remove(sub)
        self.recent.clear()
        await self.task
        async with self.gate:
            pass  # Drain any admission already executing in a thread.

    def prune(self):
        now = monotonic()
        while self.recent:
            order = next(iter(self.recent))
            if len(self.recent) <= self.limit and self.recent[order][0] > now:
                break
            del self.recent[order]

    def remove(self, sub):
        self.subscribers.discard(sub)
        if not any(other.order == sub.order for other in self.subscribers):
            entry = self.history.pop(sub.order, None)
            if (entry and entry[2].samples and not self.stopped.is_set()
                    and not sub.revoked.is_set() and sub.last["status"] not in TERMINAL):
                self.recent[sub.order] = (monotonic() + 30, entry)
                self.prune()

    def render(self, row):
        self.prune()
        cached = self.recent.pop(row.id, (None, None))[1]
        entry = self.history.get(row.id, cached)
        if not entry or entry[:2] != (row.customer_id, row.assignment):
            entry = (row.customer_id, row.assignment, Motion())
        self.history[row.id] = entry
        return snapshot(row, entry[2])

    def initial(self, order, credentials, settings):
        uid, role, expiry = verified_claims(credentials, settings)
        with self.factory() as db:
            db.execute(self.timeout)
            user = active_user(db, uid, role)
            if user.role != Role.CUSTOMER:
                raise APIError(403, "FORBIDDEN", "Role not permitted.")
            row = read_orders(db, [order], user.id).get(order)
            if not row:
                raise APIError(404, "NOT_FOUND", "Order unavailable.")
            return row, expiry

    async def subscribe(self, order, credentials, settings):
        if self.opening + len(self.subscribers) >= self.limit:
            raise APIError(503, "TRACKING_BUSY", "Tracking capacity reached.")
        self.opening += 1
        try:
            # Serialize sampler and admissions so an older read cannot regress history.
            async with asyncio.timeout(5) as waiting, self.gate:
                waiting.reschedule(None)
                if self.stopped.is_set():
                    raise APIError(503, "TRACKING_BUSY", "Tracking unavailable.")
                row, expiry = await run_db(self.initial, order, credentials, settings)
                if expiry <= time():
                    raise APIError(401, "UNAUTHENTICATED", "Valid bearer token required.")
                if self.stopped.is_set():
                    raise APIError(503, "TRACKING_BUSY", "Tracking unavailable.")
                sub = Subscription(order, row.customer_id, expiry, self.render(row))
                self.subscribers.add(sub)
                return sub
        except TimeoutError:
            raise APIError(503, "TRACKING_BUSY", "Tracking unavailable.") from None
        finally:
            self.opening -= 1

    def batch(self, ids):
        with self.factory() as db:
            db.execute(self.timeout)
            return read_orders(db, ids)

    async def poll(self):
        async with self.gate:
            self.prune()
            ids = {s.order for s in self.subscribers}
            if not ids:
                return
            rows = await run_db(self.batch, ids)
            values = {}
            for sub in tuple(self.subscribers):
                row = rows.get(sub.order)
                if not row or row.customer_id != sub.owner:
                    sub.publish(None)
                    self.remove(sub)
                    continue
                if row.id not in values:
                    values[row.id] = self.render(row)
                sub.publish(values[row.id])

    async def run(self):
        delay = self.interval
        while not self.stopped.is_set():
            try:
                await asyncio.wait_for(self.stopped.wait(), delay)
                return
            except TimeoutError:
                pass
            try:
                await self.poll()
                delay = self.interval
            except SQLAlchemyError:
                logger.warning("Tracking database unavailable, retrying")
                delay = min(delay * 2, 8)
