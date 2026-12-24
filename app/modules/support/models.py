from sqlalchemy import BigInteger, DateTime, Identity, func
from sqlalchemy.orm import mapped_column

from app.core.db import Base


class ProviderAttempt(Base):
    __tablename__ = "support_provider_attempts"
    id = mapped_column(BigInteger, Identity(), primary_key=True)
    attempted_at = mapped_column(DateTime(timezone=True), nullable=False,
                                 server_default=func.clock_timestamp(), index=True)
    cooldown_until = mapped_column(DateTime(timezone=True), nullable=True)
