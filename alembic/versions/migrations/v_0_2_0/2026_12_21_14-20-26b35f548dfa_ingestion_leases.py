"""Fence concurrent outbox deliveries and reprocessing runs."""

from alembic import op
import sqlalchemy as sa

revision = "26b35f548dfa"
down_revision = "94406e0046d9"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("ingestion_outbox", sa.Column("run_id", sa.Uuid()))
    op.add_column("ingestion_outbox", sa.Column("lease_id", sa.Uuid()))
    op.add_column("ingestion_outbox", sa.Column("lease_until", sa.DateTime(timezone=True)))
    op.create_index(
        "ix_ingestion_published",
        "ingestion_outbox",
        ["bucket", "published_at"],
        postgresql_where=sa.text("published_at IS NOT NULL AND dead IS FALSE"),
    )


def downgrade() -> None:
    op.drop_index("ix_ingestion_published", table_name="ingestion_outbox")
    for name in ("lease_until", "lease_id", "run_id"):
        op.drop_column("ingestion_outbox", name)
