from sqlalchemy import (
    BigInteger, CheckConstraint, Computed, Float, ForeignKey, ForeignKeyConstraint,
    Index, Integer, String, UniqueConstraint, Uuid,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import mapped_column

from app.core.db import Base
from app.core.model_fields import coordinates, identifier, money, timestamp


class Order(Base):
    __tablename__ = "orders"
    id = identifier()
    customer_id = mapped_column(Uuid, nullable=False)
    customer_role = mapped_column(String(16), Computed("'customer'"), nullable=False)
    restaurant_id = mapped_column(ForeignKey("restaurants.id"), nullable=False)
    status = mapped_column(String(16), nullable=False, server_default="PLACED")
    total = money()
    delivery_lat = mapped_column(Float)
    delivery_lng = mapped_column(Float)
    version = mapped_column(Integer, nullable=False, server_default="1")
    created_at = timestamp()
    updated_at = timestamp()
    __table_args__ = (
        ForeignKeyConstraint(["customer_id", "customer_role"], ["users.id", "users.role"]),
        UniqueConstraint("customer_id", "id"),
        CheckConstraint("total > 0 AND total <> 'NaN'"),
        CheckConstraint("version > 0"),
        CheckConstraint("status IN ('PLACED','ACCEPTED','READY','PICKED_UP','DELIVERED','CANCELLED')"),
        CheckConstraint("(delivery_lat IS NULL) = (delivery_lng IS NULL)"),
        coordinates("delivery_lat", "delivery_lng"),
        Index("ix_orders_customer_created", "customer_id", "created_at"),
        Index("ix_orders_restaurant_status", "restaurant_id", "status"),
        Index("ix_orders_status_created", "status", "created_at"),
    )


class IdempotencyRecord(Base):
    __tablename__ = "idempotency_records"
    customer_id = mapped_column(ForeignKey("users.id"), primary_key=True)
    key = mapped_column(String(255), primary_key=True)
    request_hash = mapped_column(String(64), nullable=False)
    order_id = mapped_column(Uuid)
    response_status = mapped_column(Integer)
    response_body = mapped_column(JSONB)
    created_at = timestamp()
    __table_args__ = (
        ForeignKeyConstraint(["customer_id", "order_id"], ["orders.customer_id", "orders.id"]),
        CheckConstraint("length(key) > 0 AND length(request_hash) = 64"),
        CheckConstraint("response_status BETWEEN 100 AND 599"),
    )


class OrderEvent(Base):
    __tablename__ = "order_events"
    order_id = mapped_column(ForeignKey("orders.id"), primary_key=True)
    sequence = mapped_column(BigInteger, primary_key=True)
    type = mapped_column(String(64), nullable=False)
    payload = mapped_column(JSONB, nullable=False)
    created_at = timestamp()
    __table_args__ = (CheckConstraint("sequence > 0"),)
