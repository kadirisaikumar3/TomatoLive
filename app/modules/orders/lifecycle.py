from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.errors import APIError
from app.modules.auth.models import Role, User
from app.modules.dispatch.models import Assignment, DispatchJob, Offer
from app.modules.orders.models import Order, OrderEvent
from app.modules.payments.models import Payment
from app.modules.riders.models import RiderSlot

STEPS = {
    "ACCEPTED": ("PLACED", Role.RESTAURANT),
    "READY": ("ACCEPTED", Role.RESTAURANT),
    "PICKED_UP": ("READY", Role.RIDER),
    "DELIVERED": ("PICKED_UP", Role.RIDER),
}


def visible_order(session: Session, order_id, user: User, *, lock=False) -> Order:
    query = select(Order).where(Order.id == order_id)
    if user.role == Role.CUSTOMER:
        query = query.where(Order.customer_id == user.id)
    elif user.role == Role.RESTAURANT:
        query = query.where(Order.restaurant_id == user.id)
    elif user.role == Role.RIDER:
        query = query.where(select(Assignment.id).where(
            Assignment.order_id == Order.id, Assignment.rider_id == user.id,
            Assignment.released_at.is_(None),
        ).exists())
    elif user.role != Role.ADMIN:
        raise APIError(403, "FORBIDDEN", "Role not permitted.")
    order = session.scalar(query.with_for_update() if lock else query)
    # Recheck after waiting for the order lock under READ COMMITTED.
    if order is None or (lock and user.role == Role.RIDER and not session.scalar(
        select(Assignment.id).where(Assignment.order_id == order_id,
                                    Assignment.rider_id == user.id,
                                    Assignment.released_at.is_(None))
    )):
        raise APIError(404, "NOT_FOUND", "Order unavailable.")
    return order


def record_status(session: Session, order: Order, actor: User):
    session.add(OrderEvent(order_id=order.id, sequence=order.version, type=order.status,
                           payload={"actor_id": str(actor.id)}))


def finish_dispatch(session: Session, order: Order, cancelled: bool):
    # Every occupancy writer must first own the order lock.
    job = session.scalar(select(DispatchJob).where(
        DispatchJob.order_id == order.id).with_for_update())
    if job:
        job.state = "CANCELLED" if cancelled else "COMPLETED"
        job.lease_token = job.lease_until = None
    pending = session.scalar(select(Offer).where(
        Offer.order_id == order.id, Offer.status == "PENDING"))
    active = session.scalar(select(Assignment).where(
        Assignment.order_id == order.id, Assignment.released_at.is_(None)))
    for item in (pending, active):
        if item is None:
            continue
        slot = session.get(RiderSlot, (item.rider_id, item.slot_number), with_for_update=True)
        if item is pending:
            slot.reserved_offer_id = None
            pending.status = "CANCELLED"
        else:
            slot.assignment_id = None
            active.released_at = func.clock_timestamp()


def check_transition(current: str, target: str, actor_role: str):
    if target == "PLACED":
        raise APIError(409, "INVALID_TRANSITION", "Cannot return an order to PLACED.")
    if target == "CANCELLED":
        allowed = {"PLACED", "ACCEPTED", "READY"}
        if actor_role == Role.CUSTOMER:
            allowed.remove("READY")
        elif actor_role not in (Role.RESTAURANT, Role.ADMIN):
            raise APIError(403, "FORBIDDEN", "Cannot cancel this order.")
    else:
        previous, role = STEPS[target]
        if actor_role != role:
            raise APIError(403, "FORBIDDEN", "Role cannot perform this transition.")
        allowed = {previous}
    if current not in allowed:
        raise APIError(409, "INVALID_TRANSITION", "Transition unavailable in current state.")


def transition(session: Session, order: Order, target: str, actor: User):
    check_transition(order.status, target, actor.role)
    if target in ("ACCEPTED", "CANCELLED"):
        payment = session.scalar(select(Payment).where(Payment.order_id == order.id))
        paid = payment and payment.status == "SUCCEEDED"
        if target == "ACCEPTED" and not paid:
            raise APIError(409, "PAYMENT_REQUIRED", "Successful payment required.")
        if target == "CANCELLED" and paid:
            payment.status = "REFUND_PENDING"
    if target == "READY":
        session.add(DispatchJob(order_id=order.id))
    if target in ("DELIVERED", "CANCELLED"):
        finish_dispatch(session, order, target == "CANCELLED")
    order.status = target
    order.version += 1
    order.updated_at = func.clock_timestamp()
    record_status(session, order, actor)
