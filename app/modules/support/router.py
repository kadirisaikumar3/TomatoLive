import asyncio
import json
from time import time
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Request, Response
from fastapi.security import HTTPAuthorizationCredentials
from pydantic import BaseModel, Field
from sqlalchemy import text as sql

from app.core.config import Settings, get_settings
from app.core.contracts import Database, ERRORS, unique_fields
from app.core.errors import APIError, error_response
from app.modules.auth.models import Role
from app.modules.auth.security import active_user, bearer, verified_claims
from app.modules.support.facts import Facts, Observations
from app.modules.support.gemini import Gemini
from app.modules.support.tools import interpret, render, safe_question
from app.modules.tracking.service import read_orders, run_db

router = APIRouter(responses=ERRORS)


class Question(BaseModel, extra="forbid", str_strip_whitespace=True):
    order_id: UUID
    question: str = Field(min_length=1, max_length=500)


class Answer(BaseModel):
    answer: str
    source: Literal["gemini_tools", "fallback"]
    fallback_reason: str | None
    facts: Facts


class Support:
    def __init__(self, quota=None):
        self.observations = Observations()
        self.provider = Gemini(quota)
        self.read_locks = [asyncio.Lock() for _ in range(16)]


async def read_question(request: Request):
    data = bytearray()
    async for chunk in request.stream():
        if len(data) + len(chunk) > 4096:
            raise APIError(413, "REQUEST_TOO_LARGE", "Question body too large.")
        data.extend(chunk)
    try:
        return Question.model_validate(json.loads(data.decode(), object_pairs_hook=unique_fields))
    except (ValueError, RecursionError):
        raise APIError(422, "VALIDATION_ERROR", "Invalid support question.") from None


def authorized_row(db, credentials, settings, order_id):
    try:
        uid, role, expiry = verified_claims(credentials, settings)
        db.execute(sql("SET LOCAL statement_timeout = '3s'"))
        user = active_user(db, uid, role)
        if user.role != Role.CUSTOMER:
            raise APIError(403, "FORBIDDEN", "Role not permitted.")
        row = read_orders(db, [order_id], user.id, support=True).get(order_id)
        if row is None:
            raise APIError(404, "NOT_FOUND", "Order unavailable.")
        return row, expiry
    finally:
        db.rollback()  # End the read transaction before any external wait.


@router.post("/api/support/ask", responses={413: error_response("Body exceeds 4096 bytes")},
             openapi_extra={"requestBody": {"required": True, "content": {
                 "application/json": {"schema": Question.model_json_schema()}}}})
async def ask(
    request: Request, response: Response, session: Database,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> Answer:
    """Ask about one owned order. The source distinguishes AI tool use from fallback."""
    body = await read_question(request)
    support = request.app.state.support
    response.headers["Cache-Control"] = "no-store"

    async def read():
        async with support.read_locks[body.order_id.int % len(support.read_locks)]:
            row, expiry = await run_db(authorized_row, session, credentials, settings, body.order_id)
            if time() >= expiry:
                raise APIError(401, "UNAUTHENTICATED", "Valid bearer token required.")
            facts = support.observations.read(row, getattr(request.app.state, "tracking", None), settings)
            return facts, row.customer_id

    facts, customer = await read()
    question = safe_question(body.question)
    focus = interpret(question)
    plan, reason = await support.provider.plan(settings, question, read, customer)
    # A second turn can be denied after the first network wait.
    if settings.support_provider == "gemini" and reason not in {"busy", "unsupported_question"}:
        # Authorization, stage and freshness may change during the provider round trip.
        facts, _ = await read()
    if plan and (not set(focus).issubset(plan) or len(plan) > max(2, len(focus))):
        plan, reason = None, "incomplete_answer"
    text = render(facts, plan or focus, question)
    return Answer(answer=text, source="gemini_tools" if plan else "fallback",
                  fallback_reason=reason, facts=facts)
