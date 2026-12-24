from datetime import timedelta
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends
from pydantic import AwareDatetime, BaseModel
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert

from app.core.contracts import Database, ERRORS
from app.core.errors import APIError
from app.modules.auth.models import Role, User
from app.modules.auth.security import require_self
from app.modules.riders.models import OFFLINE, Rider, RiderLocation
from app.modules.riders.schemas import Point

router = APIRouter(responses=ERRORS)


class Ping(Point):
    observed_at: AwareDatetime | None = None


class Receipt(BaseModel):
    updated: bool
    version: int
    received_at: AwareDatetime


@router.post("/api/riders/{id}/location")
def report_location(
    id: UUID, body: Ping, session: Database,
    user: Annotated[User, Depends(require_self(Role.RIDER))],
) -> Receipt:
    now = session.scalar(select(func.clock_timestamp()).where(Rider.id == id, Rider.is_active))
    if now is None:
        raise APIError(404, "NOT_FOUND", "Rider unavailable.")
    observed = body.observed_at or now
    if not now - OFFLINE < observed <= now + timedelta(seconds=5):
        raise APIError(422, "INVALID_TIMESTAMP", "Location timestamp outside allowed window.")

    write = insert(RiderLocation).values(
        rider_id=id, lat=body.lat, lng=body.lng, observed_at=observed, received_at=now,
    )
    # PostgreSQL tests the predicate against the locked, latest committed row.
    newer = write.on_conflict_do_update(
        index_elements=[RiderLocation.rider_id],
        set_={"lat": body.lat, "lng": body.lng, "observed_at": observed,
              "received_at": func.greatest(now, RiderLocation.received_at),
              "version": RiderLocation.version + 1},
        where=(RiderLocation.observed_at.is_(None) | (RiderLocation.observed_at < observed)),
    )
    row = session.scalar(newer.returning(RiderLocation))
    updated = row is not None
    if not updated:
        row = session.get(RiderLocation, id)
    result = Receipt(updated=updated, version=row.version, received_at=row.received_at)
    session.commit()
    return result
