from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Response
from pydantic import BaseModel
from sqlalchemy import func, select

from app.core.contracts import Database, ERRORS
from app.core.errors import error_response, APIError
from app.modules.auth.models import Role, User
from app.modules.auth.security import require_self
from app.modules.dispatch.models import Offer
from app.modules.dispatch.service import accept
from app.modules.orders.models import Order
from app.modules.riders.models import Rider

router = APIRouter(prefix="/api/riders/{id}/offers", responses=ERRORS)
Owner = Annotated[User, Depends(require_self(Role.RIDER))]


class Item(BaseModel):
    offer_id: UUID
    order_id: UUID


class Offers(BaseModel):
    offers: list[Item]


class Accepted(Item):
    assignment_id: UUID


@router.get("")
def list_offers(id: UUID, user: Owner, session: Database, response: Response) -> Offers:
    response.headers["Cache-Control"] = "no-store"
    rows = session.execute(
        select(Offer.id, Offer.order_id)
        .join(Rider, Rider.id == Offer.rider_id)
        .join(Order, Order.id == Offer.order_id)
        .where(Offer.rider_id == id, Rider.is_active, Offer.status == "PENDING",
               Order.status == "READY", Offer.expires_at > func.statement_timestamp())
        .order_by(Offer.expires_at, Offer.id)
    )
    return Offers(offers=[Item(offer_id=oid, order_id=order_id) for oid, order_id in rows])


@router.post("/{offerId}/accept", responses={409: error_response("Offer expired or unavailable")})
def accept_offer(id: UUID, offerId: UUID, user: Owner, session: Database) -> Accepted:
    assignment_id = accept(session, id, offerId)
    if assignment_id is None:
        # HTTP error handling must not roll back the release and retry.
        session.commit()
        raise APIError(409, "OFFER_EXPIRED", "Offer acceptance deadline passed.")
    result = Accepted(assignment_id=assignment_id, offer_id=offerId,
                      order_id=session.get(Offer, offerId).order_id)
    session.commit()
    return result
