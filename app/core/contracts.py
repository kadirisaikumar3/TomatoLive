from decimal import Decimal
from typing import Annotated

from fastapi import Depends
from pydantic import Field
from sqlalchemy.orm import Session

from app.core.db import get_session
from app.core.errors import error_response

Database = Annotated[Session, Depends(get_session)]
Money = Annotated[Decimal, Field(gt=0, max_digits=14, decimal_places=2)]


def unique_fields(pairs):
    """Reject ambiguous JSON objects before fingerprinting or payment processing."""
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError("Duplicate fields")
    return fields


ERRORS = {
    401: error_response("Bearer token required"),
    403: error_response("Role not permitted"),
    404: error_response("Resource unavailable"),
    422: error_response("Invalid request"),
    503: error_response("Service unavailable"),
}
