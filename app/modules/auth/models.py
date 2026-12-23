from enum import StrEnum

from sqlalchemy import Boolean, CheckConstraint, String, UniqueConstraint, true
from sqlalchemy.orm import mapped_column

from app.core.db import Base
from app.core.model_fields import identifier, timestamp


class Role(StrEnum):
    CUSTOMER = "customer"
    RESTAURANT = "restaurant"
    RIDER = "rider"
    ADMIN = "admin"


class User(Base):
    __tablename__ = "users"
    id = identifier()
    role = mapped_column(String(16), nullable=False)
    is_active = mapped_column(Boolean, nullable=False, server_default=true())
    created_at = timestamp()
    __table_args__ = (
        CheckConstraint("role IN ('customer','restaurant','rider','admin')"),
        UniqueConstraint("id", "role"),
    )
