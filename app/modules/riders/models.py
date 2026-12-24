from datetime import timedelta

from sqlalchemy import (
    BigInteger, Boolean, CheckConstraint, Computed, DateTime, Float, ForeignKey,
    ForeignKeyConstraint, Index, Integer, String, UniqueConstraint, Uuid, func, select, true,
)
from sqlalchemy.orm import mapped_column

from app.core.db import Base
from app.core.model_fields import coordinates, timestamp
from app.modules.auth.models import User

OFFLINE = timedelta(seconds=60)


class Restaurant(Base):
    __tablename__ = "restaurants"
    id = mapped_column(Uuid, primary_key=True)
    role = mapped_column(String(16), Computed("'restaurant'"), nullable=False)
    lat = mapped_column(Float, nullable=False)
    lng = mapped_column(Float, nullable=False)
    __table_args__ = (
        ForeignKeyConstraint(["id", "role"], ["users.id", "users.role"]),
        coordinates(),
    )


class Rider(Base):
    __tablename__ = "riders"
    id = mapped_column(Uuid, primary_key=True)
    role = mapped_column(String(16), Computed("'rider'"), nullable=False)
    capacity = mapped_column(Integer, nullable=False)
    is_active = mapped_column(Boolean, nullable=False, server_default=true())
    __table_args__ = (
        ForeignKeyConstraint(["id", "role"], ["users.id", "users.role"]),
        CheckConstraint("capacity > 0"),
        UniqueConstraint("id", "capacity"),
    )


class RiderLocation(Base):
    __tablename__ = "rider_locations"
    rider_id = mapped_column(ForeignKey("riders.id"), primary_key=True)
    lat = mapped_column(Float, nullable=False)
    lng = mapped_column(Float, nullable=False)
    observed_at = mapped_column(DateTime(timezone=True))
    received_at = timestamp()
    version = mapped_column(BigInteger, nullable=False, server_default="1")
    __table_args__ = (
        coordinates(), CheckConstraint("version > 0"),
        Index("ix_location_received", "received_at"),
    )


def online_locations(*, as_of=None):
    """Shared freshness and activity filter for the dispatch query."""
    now = func.statement_timestamp() if as_of is None else as_of
    return (
        select(RiderLocation)
        .join(Rider, Rider.id == RiderLocation.rider_id)
        .join(User, User.id == Rider.id)
        .where(User.is_active, Rider.is_active, RiderLocation.received_at > now - OFFLINE)
    )


class RiderSlot(Base):
    __tablename__ = "rider_slots"
    rider_id = mapped_column(Uuid, primary_key=True)
    slot_number = mapped_column(Integer, primary_key=True)
    capacity = mapped_column(Integer, nullable=False)
    reserved_offer_id = mapped_column(Uuid)
    assignment_id = mapped_column(Uuid)
    __table_args__ = (
        ForeignKeyConstraint(["rider_id", "capacity"], ["riders.id", "riders.capacity"]),
        CheckConstraint("slot_number BETWEEN 1 AND capacity"),
        CheckConstraint("reserved_offer_id IS NULL OR assignment_id IS NULL"),
        UniqueConstraint("rider_id", "slot_number", "reserved_offer_id"),
        UniqueConstraint("rider_id", "slot_number", "assignment_id"),
        # Add these two reverse links only after both target tables exist.
        ForeignKeyConstraint(
            ["rider_id", "slot_number", "reserved_offer_id"],
            ["offers.rider_id", "offers.slot_number", "offers.live_id"],
            name="fk_slot_pending_offer", use_alter=True, deferrable=True, initially="DEFERRED",
        ),
        ForeignKeyConstraint(
            ["rider_id", "slot_number", "assignment_id"],
            ["assignments.rider_id", "assignments.slot_number", "assignments.live_id"],
            name="fk_slot_active_assignment", use_alter=True, deferrable=True, initially="DEFERRED",
        ),
    )
