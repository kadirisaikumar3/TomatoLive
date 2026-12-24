import hashlib
import json
from decimal import Decimal
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Request
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert

from app.core.contracts import Database, ERRORS, Money, unique_fields
from app.core.errors import APIError, error_response
from app.modules.auth.models import Role, User
from app.modules.auth.security import current_user, require_roles
from app.modules.orders.lifecycle import record_status, transition, visible_order
from app.modules.orders.models import IdempotencyRecord, Order
from app.modules.riders.models import Restaurant
from app.modules.riders.schemas import Point

router = APIRouter(prefix="/api/orders", responses=ERRORS)
Actor = Annotated[User, Depends(current_user)]
MEAL_PRICE = Decimal("100.00")


class CreateOrder(BaseModel, extra="forbid"):
    restaurant_id: UUID
    quantity: int = Field(default=1, strict=True, ge=1, le=100)
    delivery_location: Point | None = None
    total: Money | None = None


Status = Literal["PLACED", "ACCEPTED", "READY", "PICKED_UP", "DELIVERED", "CANCELLED"]


class StatusChange(BaseModel, extra="forbid"):
    status: Status


class OrderView(BaseModel, from_attributes=True):
    id: UUID
    status: Status
    total: Money


async def checked_order(request: Request, body: CreateOrder) -> CreateOrder:
    # FastAPI decodes fractional JSON numbers as floats. Check the original
    # decimal before treating two requests as the same checkout.
    try:
        raw = json.loads(await request.body(), parse_float=Decimal, object_pairs_hook=unique_fields)
        if body.total is not None and Decimal(raw["total"]) != body.total:
            raise ValueError("Inexact quote")
    except (ValueError, ArithmeticError, RecursionError):
        raise APIError(422, "VALIDATION_ERROR", "Ambiguous order or inexact total.") from None
    return body


def fingerprint(body: CreateOrder) -> str:
    data = body.model_dump(mode="json")
    if body.total is not None:
        data["total"] = format(body.total, ".2f")
    if body.delivery_location:
        data["delivery_location"] = {
            k: v or 0.0 for k, v in data["delivery_location"].items()
        }
    canonical = json.dumps(data, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode()).hexdigest()


@router.post("", status_code=201, responses={409: error_response("Idempotency conflict")})
def create_order(
    body: Annotated[CreateOrder, Depends(checked_order)], session: Database, request: Request,
    customer: Annotated[User, Depends(require_roles(Role.CUSTOMER))],
    key: Annotated[str, Header(alias="Idempotency-Key", pattern=r"^[!-~]{1,255}$")],
) -> OrderView:
    if len(request.headers.getlist("idempotency-key")) != 1:
        raise APIError(422, "INVALID_KEY", "Supply exactly one idempotency key.")
    digest = fingerprint(body)
    # A competing insert waits for commit or rollback of the winning transaction.
    claim = insert(IdempotencyRecord).values(
        customer_id=customer.id, key=key, request_hash=digest,
    ).on_conflict_do_nothing().returning(IdempotencyRecord)
    record = session.scalar(claim)
    if record is None:
        existing = session.get(IdempotencyRecord, (customer.id, key))
        if existing.request_hash != digest:
            raise APIError(409, "IDEMPOTENCY_CONFLICT", "Key already used for another request.")
        return OrderView.model_validate(existing.response_body)

    total = MEAL_PRICE * body.quantity
    if body.total is not None and body.total != total:
        raise APIError(422, "INVALID_TOTAL", "Quoted total does not match the server price.")
    if not session.scalar(select(Restaurant.id).join(User, User.id == Restaurant.id).where(
            Restaurant.id == body.restaurant_id, User.is_active)):
        raise APIError(404, "NOT_FOUND", "Restaurant unavailable.")
    point = body.delivery_location
    order = Order(customer_id=customer.id, restaurant_id=body.restaurant_id, total=total,
                  delivery_lat=point.lat if point else None, delivery_lng=point.lng if point else None)
    session.add(order)
    session.flush()
    record_status(session, order, customer)
    result = OrderView.model_validate(order)
    record.order_id = order.id
    record.response_status = 201
    record.response_body = result.model_dump(mode="json")
    session.commit()
    return result


@router.get("/{id}")
def get_order(id: UUID, session: Database, actor: Actor) -> OrderView:
    return OrderView.model_validate(visible_order(session, id, actor))


@router.post("/{id}/status", responses={409: error_response("Invalid transition or unpaid order")})
def change_status(id: UUID, body: StatusChange, session: Database, actor: Actor) -> OrderView:
    order = visible_order(session, id, actor, lock=True)
    transition(session, order, body.status, actor)
    result = OrderView.model_validate(order)
    session.commit()
    return result
