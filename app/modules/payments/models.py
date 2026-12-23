from sqlalchemy import CheckConstraint, DateTime, ForeignKey, String
from sqlalchemy.orm import mapped_column

from app.core.db import Base
from app.core.model_fields import identifier, money, timestamp


class Payment(Base):
    __tablename__ = "payments"
    id = identifier()
    order_id = mapped_column(ForeignKey("orders.id"), nullable=False, unique=True)
    amount = money()
    status = mapped_column(String(24), nullable=False)
    paid_at = mapped_column(DateTime(timezone=True))
    __table_args__ = (
        CheckConstraint("amount > 0 AND amount <> 'NaN'"),
        CheckConstraint("status IN ('PENDING','SUCCEEDED','REFUND_PENDING','REFUNDED')"),
    )


class PaymentEvent(Base):
    __tablename__ = "payment_events"
    provider_event_id = mapped_column(String(255), primary_key=True)
    order_id = mapped_column(ForeignKey("orders.id"), nullable=False, index=True)
    payload_hash = mapped_column(String(64), nullable=False)
    outcome = mapped_column(String(24), nullable=False)
    received_at = timestamp()
    __table_args__ = (
        CheckConstraint("length(provider_event_id) > 0 AND length(payload_hash) = 64"),
        CheckConstraint("outcome IN ('APPLIED','REJECTED')"),
    )
