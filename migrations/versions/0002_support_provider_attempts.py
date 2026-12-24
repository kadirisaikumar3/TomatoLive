"""Persist individual provider charges independently of business records."""
from alembic import op
import sqlalchemy as sa

revision = "0002_support_provider_attempts"
down_revision = "0001_identity_core"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "support_provider_attempts",
        sa.Column("id", sa.BigInteger(), sa.Identity(), primary_key=True),
        sa.Column("attempted_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.func.clock_timestamp()),
        sa.Column("cooldown_until", sa.DateTime(timezone=True)),
    )
    op.create_index("ix_support_provider_attempts_attempted_at",
                    "support_provider_attempts", ["attempted_at"])


def downgrade():
    op.drop_table("support_provider_attempts")
