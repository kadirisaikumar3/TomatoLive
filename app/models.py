"""Collect all mapped tables for Alembic and database initialization."""
from app.modules.auth.models import User
from app.modules.dispatch.models import Assignment, DispatchJob, Offer
from app.modules.orders.models import IdempotencyRecord, Order, OrderEvent
from app.modules.payments.models import Payment, PaymentEvent
from app.modules.riders.models import Restaurant, Rider, RiderLocation, RiderSlot
from app.modules.support.models import ProviderAttempt

__all__ = [
    "User", "Restaurant", "Rider", "RiderLocation", "RiderSlot", "Order",
    "IdempotencyRecord", "Payment", "PaymentEvent", "DispatchJob", "Offer",
    "Assignment", "OrderEvent", "ProviderAttempt",
]
