"""Operator-only provisioning. No public admin creation or credential output."""
from uuid import uuid4

from sqlalchemy.orm import Session

from app.core.db import SessionFactory
from app.modules.auth.models import Role, User


def provision_admin(session: Session) -> User:
    admin = User(id=uuid4(), role=Role.ADMIN)
    session.add(admin)
    session.flush()
    return admin


if __name__ == "__main__":
    with SessionFactory.begin() as session:
        admin_id = provision_admin(session).id
    print(f"Created admin identity {admin_id}")
