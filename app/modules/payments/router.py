import hashlib
import hmac
import json
import re
import time
from decimal import Decimal
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Request
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert

from app.core.config import Settings, get_settings
from app.core.contracts import Database, Money, unique_fields
from app.core.errors import APIError, error_response
from app.modules.orders.models import Order
from app.modules.payments.models import Payment, PaymentEvent

router = APIRouter()
WINDOW_SECONDS = 300


class PaymentData(BaseModel, extra="forbid"):
    order_id: UUID
    amount: Money


class Event(BaseModel, extra="forbid"):
    id: str = Field(pattern=r"^[!-~]{1,255}$")
    type: Literal["payment.succeeded"]
    data: PaymentData


async def signed_event(
    request: Request, settings: Annotated[Settings, Depends(get_settings)],
    signature: Annotated[str, Header(alias="X-Signature")],
) -> tuple[Event, str]:
    secret = settings.payment_webhook_secret
    if not secret:
        raise APIError(503, "WEBHOOK_UNAVAILABLE", "Webhook not configured.")
    denied = APIError(403, "INVALID_SIGNATURE", "Invalid or expired signature.")
    match = re.fullmatch(r"t=([0-9]{1,12}),v1=([a-fA-F0-9]{64})", signature)
    if not match or len(request.headers.getlist("x-signature")) != 1:
        raise denied
    timestamp, supplied = match.groups()
    raw = bytearray()
    async for chunk in request.stream():
        if len(raw) + len(chunk) > 16384:
            raise APIError(413, "EVENT_TOO_LARGE", "Webhook body too large.")
        raw.extend(chunk)
    expected = hmac.digest(secret.get_secret_value().encode(), timestamp.encode() + b"." + raw,
                           "sha256")
    if (not hmac.compare_digest(expected, bytes.fromhex(supplied))
            or abs(int(time.time()) - int(timestamp)) > WINDOW_SECONDS):
        raise denied
    try:
        data = json.loads(raw.decode("utf-8"), parse_float=Decimal, object_pairs_hook=unique_fields)
        event = Event.model_validate(data)
    except (ValueError, ArithmeticError, RecursionError):
        raise APIError(422, "INVALID_EVENT", "Invalid payment event.") from None
    return event, hashlib.sha256(raw).hexdigest()


def request_schema():
    # Document the stream without letting FastAPI parse JSON before verification.
    schema = Event.model_json_schema()
    schema["properties"]["data"] = schema.pop("$defs")["PaymentData"]
    return {"requestBody": {"required": True, "content": {"application/json": {"schema": schema}}}}


@router.post("/api/payments/webhook", openapi_extra=request_schema(), responses={
    403: error_response("Invalid signature or timestamp"),
    404: error_response("Unknown order"),
    409: error_response("Replay, event conflict or invalid payment"),
    413: error_response("Event too large"),
    422: error_response("Invalid payment request"),
    503: error_response("Webhook or database unavailable"),
})
def payment_webhook(
    verified: Annotated[tuple[Event, str], Depends(signed_event)], session: Database,
) -> dict[str, bool]:
    event, digest = verified
    with session.begin():
        order = session.get(Order, event.data.order_id, with_for_update=True)
        if not order:
            raise APIError(404, "NOT_FOUND", "Order unavailable.")
        claim = insert(PaymentEvent).values(
            provider_event_id=event.id, order_id=order.id, payload_hash=digest, outcome="REJECTED",
        ).on_conflict_do_nothing().returning(PaymentEvent)
        record = session.scalar(claim)
        if record is None:
            prior = session.get(PaymentEvent, event.id)
            if prior.payload_hash != digest:
                raise APIError(409, "EVENT_CONFLICT", "Event ID already used.")
            raise APIError(409, "EVENT_REPLAY", "Event already processed.")

        payment = session.scalar(select(Payment).where(Payment.order_id == order.id))
        if order.status == "PLACED" and order.total == event.data.amount and payment is None:
            session.add(Payment(order_id=order.id, amount=order.total,
                                status="SUCCEEDED", paid_at=func.clock_timestamp()))
            record.outcome = "APPLIED"
            return {"received": True}
    # Persist a rejected, authenticated event before returning its error.
    raise APIError(409, "PAYMENT_REJECTED", "Order state or amount does not permit payment.")
