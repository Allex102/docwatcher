"""Opt-in organization read access for all versions of a document."""

import sqlalchemy as sa
from alembic import op

revision = "6ab1e4d35c87"
down_revision = "f91e58c0dd37"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "documents",
        sa.Column("organization_read", sa.Boolean(), nullable=False, server_default=sa.false()),
    )


def downgrade() -> None:
    op.drop_column("documents", "organization_read")
