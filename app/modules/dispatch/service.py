"""Reservation transitions. All writers serialize on the order before the job."""
from datetime import datetime, timedelta
from uuid import UUID, uuid4

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.errors import APIError
from app.modules.dispatch.models import Assignment, DispatchJob, Offer
from app.modules.orders.models import Order
from app.modules.riders.models import Restaurant, Rider, RiderSlot, online_locations

LIFETIME = timedelta(seconds=30)
EARTH_KM = 6371.0088
RETRY_SECONDS = (1, 2, 4, 8)


def lock_order_job(db: Session, order_id: UUID):
    order = db.get(Order, order_id, with_for_update=True, populate_existing=True)
    job = db.scalar(select(DispatchJob).where(DispatchJob.order_id == order_id)
                    .with_for_update().execution_options(populate_existing=True))
    return order, job


def schedule(job: DispatchJob, state: str, when: datetime):
    job.lease_token = job.lease_until = None
    job.available_at = when
    job.state = state
    job.last_error = None


def eligible_riders(pickup: Restaurant, radius_km: float):
    fresh = online_locations().subquery()
    lat, lng = fresh.c.lat, fresh.c.lng
    # Haversine on a sphere. Clamp the intermediate for roundoff at antipodes.
    a = (func.power(func.sin(func.radians(lat - pickup.lat) / 2.0), 2)
         + func.cos(func.radians(pickup.lat)) * func.cos(func.radians(lat))
         * func.power(func.sin(func.radians(lng - pickup.lng) / 2.0), 2))
    km = 2.0 * EARTH_KM * func.asin(func.sqrt(func.least(1.0, func.greatest(0.0, a))))
    return select(fresh.c.rider_id, km.label("km")).where(km <= radius_km).subquery()


def nearest_slot(db: Session, order: Order, eligible):
    history = (select(Offer.rider_id, func.count().label("tries"),
                      func.max(Offer.expires_at).label("last_expiry"))
               .where(Offer.order_id == order.id)
               .group_by(Offer.rider_id).subquery())
    # Each round favors riders with the fewest prior offers for this order.
    # A short cooldown prevents immediately recycling a lone timed-out rider.
    query = (
        select(RiderSlot)
        .join(eligible, eligible.c.rider_id == RiderSlot.rider_id)
        .outerjoin(history, history.c.rider_id == RiderSlot.rider_id)
        .where(RiderSlot.assignment_id.is_(None), RiderSlot.reserved_offer_id.is_(None),
               (history.c.last_expiry.is_(None)
                | (history.c.last_expiry <= func.statement_timestamp() - timedelta(seconds=5))))
        .order_by(func.coalesce(history.c.tries, 0), eligible.c.km,
                  RiderSlot.rider_id, RiderSlot.slot_number)
        .limit(1).with_for_update(of=RiderSlot, skip_locked=True)
    )
    return db.scalar(query.execution_options(populate_existing=True))


def reserve(db: Session, order: Order, job: DispatchJob, radius_km: float):
    eligible = eligible_riders(db.get(Restaurant, order.restaurant_id), radius_km)
    slot = nearest_slot(db, order, eligible)
    # The slot lock protects capacity, not concurrent pings. Under READ COMMITTED
    # a second statement sees movement and activity changes since ranking.
    now = None
    if slot is not None and slot.assignment_id is None and slot.reserved_offer_id is None:
        now = db.scalar(select(func.clock_timestamp()).select_from(eligible)
                        .where(eligible.c.rider_id == slot.rider_id))
    if now is None:
        now = db.scalar(select(func.clock_timestamp()))
        delay = RETRY_SECONDS[min(job.attempts, len(RETRY_SECONDS)) - 1]
        schedule(job, "RETRY", now + timedelta(seconds=delay))
        job.last_error = "NO_ELIGIBLE_SLOT"
        return

    offer = Offer(id=uuid4(), order_id=order.id, rider_id=slot.rider_id,
                  slot_number=slot.slot_number, status="PENDING",
                  offered_at=now, expires_at=now + LIFETIME)
    db.add(offer)
    slot.reserved_offer_id = offer.id
    job.attempts = 0
    schedule(job, "WAITING_OFFER", offer.expires_at)


def lock_reservation(db: Session, offer_id: UUID, rider_id: UUID, number: int):
    slot = db.get(RiderSlot, (rider_id, number), with_for_update=True, populate_existing=True)
    offer = db.get(Offer, offer_id, with_for_update=True, populate_existing=True)
    return slot, offer


def expire(job, slot, offer, now):
    if offer.status != "PENDING" or slot.reserved_offer_id != offer.id:
        raise RuntimeError("Reservation invariant violated")
    offer.status = "EXPIRED"
    slot.reserved_offer_id = None
    schedule(job, "QUEUED", now)


def accept(db: Session, rider_id: UUID, offer_id: UUID, *, clock=func.clock_timestamp):
    """Return the assignment ID or None for an expiry that the caller must commit."""
    # Discover immutable keys only. Never rely on status read before the order lock.
    keys = db.execute(select(Offer.order_id, Offer.slot_number)
                      .where(Offer.id == offer_id, Offer.rider_id == rider_id)).one_or_none()
    if keys is None:
        raise APIError(404, "NOT_FOUND", "Offer unavailable.")
    order, job = lock_order_job(db, keys.order_id)
    if not db.scalar(select(Rider.is_active).where(Rider.id == rider_id)):
        raise APIError(403, "FORBIDDEN", "Inactive rider.")
    slot, offer = lock_reservation(db, offer_id, rider_id, keys.slot_number)
    invalid = APIError(409, "INVALID_OFFER", "Offer is no longer available.")
    if order.status == "CANCELLED" or not job:
        raise invalid
    if offer.status == "ACCEPTED":
        query = select(Assignment.id).where(Assignment.offer_id == offer.id)
        if order.status != "DELIVERED":
            query = query.where(Assignment.released_at.is_(None))
        existing = db.scalar(query)
        if existing:
            return existing
        raise invalid
    if (order.status != "READY" or offer.status != "PENDING"
            or job.state not in ("WAITING_OFFER", "CLAIMED")
            or slot.reserved_offer_id != offer.id or slot.assignment_id is not None):
        raise invalid
    now = db.scalar(select(clock()))
    if now >= offer.expires_at:
        expire(job, slot, offer, now)
        return None

    assignment = Assignment(id=uuid4(), order_id=order.id, rider_id=rider_id,
                            slot_number=slot.slot_number, offer_id=offer.id, assigned_at=now)
    offer.status = "ACCEPTED"
    slot.reserved_offer_id, slot.assignment_id = None, assignment.id
    db.add(assignment)
    schedule(job, "COMPLETED", now)
    return assignment.id
