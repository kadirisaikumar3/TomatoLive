from datetime import datetime, timezone
from typing import Annotated
from uuid import UUID, uuid4

import jwt
from fastapi import Depends, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.core.db import get_session
from app.core.errors import APIError
from app.modules.auth.models import Role, User

bearer = HTTPBearer(auto_error=False)
ALGORITHM = "HS256"


def signing_key(settings: Settings) -> str:
    if not settings.jwt_secret_key:
        raise APIError(503, "AUTH_UNAVAILABLE", "Authentication is unavailable.")
    return settings.jwt_secret_key.get_secret_value()


def issue_token(user_id: UUID, role: Role, settings: Settings) -> str:
    now = int(datetime.now(timezone.utc).timestamp())
    return jwt.encode(
        {"sub": str(user_id), "role": role.value, "iat": now,
         "exp": now + settings.jwt_access_ttl_seconds, "iss": settings.jwt_issuer,
         "aud": settings.jwt_audience, "jti": str(uuid4())},
        signing_key(settings), algorithm=ALGORITHM,
    )


def current_user(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
    session: Annotated[Session, Depends(get_session)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> User:
    user_id, role, _ = verified_claims(credentials, settings)
    return active_user(session, user_id, role)


def verified_claims(
    credentials: HTTPAuthorizationCredentials | None, settings: Settings,
) -> tuple[UUID, Role, int]:
    """Return the verified expiry too, so long-lived responses can enforce it."""
    denied = APIError(401, "UNAUTHENTICATED", "Valid bearer token required.")
    if not credentials:
        raise denied
    try:
        claims = jwt.decode(
            credentials.credentials, signing_key(settings), algorithms=[ALGORITHM],
            audience=settings.jwt_audience, issuer=settings.jwt_issuer,
            options={"require": ["sub", "role", "iat", "exp", "iss", "aud", "jti"],
                     "strict_aud": True},
        )
        user_id = UUID(claims["sub"])
        role = Role(claims["role"])
        expiry = int(claims["exp"])
    except (jwt.InvalidTokenError, ValueError, TypeError, OverflowError, AttributeError):
        raise denied from None
    return user_id, role, expiry


def active_user(session: Session, user_id: UUID, role: Role) -> User:
    user = session.get(User, user_id)
    if not user or not user.is_active or user.role != role:
        raise APIError(401, "UNAUTHENTICATED", "Valid bearer token required.")
    return user


def require_roles(*roles: Role):
    def authorize(user: Annotated[User, Depends(current_user)]) -> User:
        if user.role not in roles:
            raise APIError(403, "FORBIDDEN", "Role not permitted.")
        return user
    return authorize


def require_owner(owner_id: UUID, user: User) -> None:
    if owner_id != user.id:
        raise APIError(404, "NOT_FOUND", "Resource not found.")


def require_self(role: Role, parameter: str = "id"):
    """Use for actor paths. Other resources need their stored owner ID."""
    def authorize(request: Request, user: Annotated[User, Depends(require_roles(role))]):
        try:
            actor_id = UUID(str(request.path_params[parameter]))
        except (KeyError, ValueError):
            raise APIError(404, "NOT_FOUND", "Resource not found.") from None
        require_owner(actor_id, user)
        return user
    return authorize
