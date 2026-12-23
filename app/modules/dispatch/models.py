from sqlalchemy import (
    CheckConstraint, Computed, DateTime, ForeignKey, ForeignKeyConstraint, Index,
    Integer, String, UniqueConstraint, Uuid, text,
)
from sqlalchemy.orm import mapped_column

from app.core.db import Base
from app.core.model_fields import identifier, timestamp


class DispatchJob(Base):
    __tablename__ = "dispatch_jobs"
    id = identifier()
    order_id = mapped_column(ForeignKey("orders.id"), unique=True, nullable=False)
    state = mapped_column(String(24), nullable=False, server_default="QUEUED")
    available_at = timestamp()
    attempts = mapped_column(Integer, nullable=False, server_default="0")
    lease_until = mapped_column(DateTime(timezone=True))
    lease_token = mapped_column(Uuid)
    last_error = mapped_column(String(512))
    __table_args__ = (
        CheckConstraint("state IN ('QUEUED','CLAIMED','WAITING_OFFER','RETRY','COMPLETED','CANCELLED')"),
        CheckConstraint("attempts >= 0"),
        CheckConstraint("(lease_until IS NULL) = (lease_token IS NULL)"),
        CheckConstraint("(state = 'CLAIMED') = (lease_token IS NOT NULL)"),
        Index("ix_jobs_due", "state", "available_at"),
        Index("ix_jobs_lease", "lease_until", postgresql_where=text("state = 'CLAIMED'")),
    )


def occupancy_constraints(pointer):
    # NULL live_id exempts historical rows from the reciprocal pointer.
    return (
        ForeignKeyConstraint(["rider_id", "slot_number"],
                             ["rider_slots.rider_id", "rider_slots.slot_number"]),
        UniqueConstraint("rider_id", "slot_number", "live_id"),
        ForeignKeyConstraint(
            ["rider_id", "slot_number", "live_id"],
            ["rider_slots.rider_id", "rider_slots.slot_number", f"rider_slots.{pointer}"],
            deferrable=True, initially="DEFERRED",
        ),
    )


class Offer(Base):
    __tablename__ = "offers"
    id = identifier()
    order_id = mapped_column(ForeignKey("orders.id"), nullable=False)
    rider_id = mapped_column(Uuid, nullable=False)
    slot_number = mapped_column(Integer, nullable=False)
    status = mapped_column(String(16), nullable=False)
    offered_at = timestamp()
    expires_at = mapped_column(DateTime(timezone=True), nullable=False)
    live_id = mapped_column(Uuid, Computed("CASE WHEN status = 'PENDING' THEN id END"))
    __table_args__ = (
        *occupancy_constraints("reserved_offer_id"),
        UniqueConstraint("id", "order_id", "rider_id", "slot_number"),
        CheckConstraint("status IN ('PENDING','ACCEPTED','EXPIRED','CANCELLED')"),
        CheckConstraint("expires_at > offered_at"),
        Index("uq_pending_order", "order_id", unique=True, postgresql_where=text("status = 'PENDING'")),
        Index("uq_pending_slot", "rider_id", "slot_number", unique=True,
              postgresql_where=text("status = 'PENDING'")),
        Index("ix_offer_poll", "rider_id", "status", "expires_at"),
        Index("ix_offer_history", "order_id", "offered_at"),
    )


class Assignment(Base):
    __tablename__ = "assignments"
    id = identifier()
    order_id = mapped_column(ForeignKey("orders.id"), nullable=False)
    rider_id = mapped_column(Uuid, nullable=False)
    slot_number = mapped_column(Integer, nullable=False)
    offer_id = mapped_column(Uuid, nullable=False, unique=True)
    assigned_at = timestamp()
    released_at = mapped_column(DateTime(timezone=True))
    live_id = mapped_column(Uuid, Computed("CASE WHEN released_at IS NULL THEN id END"))
    __table_args__ = (
        *occupancy_constraints("assignment_id"),
        ForeignKeyConstraint(
            ["offer_id", "order_id", "rider_id", "slot_number"],
            ["offers.id", "offers.order_id", "offers.rider_id", "offers.slot_number"],
        ),
        CheckConstraint("released_at >= assigned_at"),
        Index("uq_active_order", "order_id", unique=True, postgresql_where=text("released_at IS NULL")),
        Index("uq_active_slot", "rider_id", "slot_number", unique=True,
              postgresql_where=text("released_at IS NULL")),
    )
