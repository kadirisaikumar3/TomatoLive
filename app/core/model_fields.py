from uuid import uuid4

from sqlalchemy import CheckConstraint, DateTime, Numeric, Uuid, func
from sqlalchemy.orm import mapped_column


def identifier():
    return mapped_column(Uuid, primary_key=True, default=uuid4)


def timestamp():
    return mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


def coordinates(lat="lat", lng="lng"):
    return CheckConstraint(f"{lat} BETWEEN -90 AND 90 AND {lng} BETWEEN -180 AND 180")


def money():
    return mapped_column(Numeric(14, 2), nullable=False)
