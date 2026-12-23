from random import uniform
from typing import Annotated
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import insert
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.core.db import get_session
from app.core.errors import APIError, error_response
from app.modules.auth.models import Role, User
from app.modules.auth.security import issue_token
from app.modules.riders.models import Restaurant, Rider, RiderLocation, RiderSlot

router = APIRouter()
Count = Annotated[int, Field(strict=True, ge=0, le=500)]


class Point(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    lat: float = Field(ge=-90, le=90, allow_inf_nan=False)
    lng: float = Field(ge=-180, le=180, allow_inf_nan=False)

    def nearby(self):
        return {
            "lat": max(-90, min(90, self.lat + uniform(-0.002, 0.002))),
            "lng": max(-180, min(180, self.lng + uniform(-0.002, 0.002))),
        }


class ActorRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    riders: Count
    restaurants: Count
    customers: Count
    near: Point
    rider_capacity: int = Field(strict=True, ge=1, le=10)


class Actor(BaseModel):
    id: UUID
    token: str = Field(repr=False)


class RiderActor(Actor):
    capacity: int


class Actors(BaseModel):
    riders: list[RiderActor]
    restaurants: list[Actor]
    customers: list[Actor]


def evaluation_settings(settings: Annotated[Settings, Depends(get_settings)]) -> Settings:
    if not settings.enable_eval_endpoints:
        raise APIError(404, "NOT_FOUND", "Resource not found.")
    return settings


@router.post(
    "/api/eval/actors",
    response_model=Actors,
    responses={
        404: error_response("Evaluation endpoint disabled"),
        422: error_response("Invalid actor request"),
        503: error_response("Database or authentication unavailable"),
    },
)
def create_actors(
    body: ActorRequest, response: Response,
    settings: Annotated[Settings, Depends(evaluation_settings)],
    session: Annotated[Session, Depends(get_session)],
) -> Actors:
    response.headers["Cache-Control"] = "no-store"
    riders = [uuid4() for _ in range(body.riders)]
    restaurants = [uuid4() for _ in range(body.restaurants)]
    customers = [uuid4() for _ in range(body.customers)]
    groups = [(Role.RIDER, riders), (Role.RESTAURANT, restaurants), (Role.CUSTOMER, customers)]
    users = [{"id": uid, "role": role.value} for role, ids in groups for uid in ids]
    capacity = body.rider_capacity

    with session.begin():
        if users:
            session.execute(insert(User), users)
        if restaurants:
            session.execute(insert(Restaurant), [{"id": i, **body.near.nearby()} for i in restaurants])
        if riders:
            session.execute(insert(Rider), [{"id": i, "capacity": capacity} for i in riders])
            session.execute(insert(RiderSlot), [
                {"rider_id": i, "slot_number": n, "capacity": capacity}
                for i in riders for n in range(1, capacity + 1)
            ])
            session.execute(insert(RiderLocation), [
                {"rider_id": i, **body.near.nearby()} for i in riders
            ])
        return Actors(
            riders=[RiderActor(id=i, capacity=capacity, token=issue_token(i, Role.RIDER, settings))
                    for i in riders],
            restaurants=[Actor(id=i, token=issue_token(i, Role.RESTAURANT, settings))
                         for i in restaurants],
            customers=[Actor(id=i, token=issue_token(i, Role.CUSTOMER, settings))
                       for i in customers],
        )
