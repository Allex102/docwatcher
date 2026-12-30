"""Persist S3 deletion retries and index expired credentials."""

import sqlalchemy as sa
from alembic import op

revision = "98a81b01fc73"
down_revision = "1bda2b940e44"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("documents", sa.Column("delete_bucket", sa.String(), nullable=True))
    op.add_column(
        "documents", sa.Column("delete_retry_at", sa.DateTime(timezone=True), nullable=True)
    )
    op.create_index(
        "ix_documents_delete_due",
        "documents",
        ["delete_bucket", "delete_retry_at"],
        postgresql_where=sa.text("deleting IS TRUE"),
    )
    for table in ("auth_sessions", "invitations"):
        op.create_index(f"ix_{table}_expires_at", table, ["expires_at"])
    op.alter_column("audit_events", "actor_id", nullable=True)


def downgrade() -> None:
    # Old schemas require the attempted account as the subject of login failures.
    op.execute(
        "UPDATE audit_events SET actor_id = target_id WHERE actor_id IS NULL AND action = 'login.failed'"
    )
    op.alter_column("audit_events", "actor_id", nullable=False)
    for table in ("auth_sessions", "invitations"):
        op.drop_index(f"ix_{table}_expires_at", table_name=table)
    op.drop_index("ix_documents_delete_due", table_name="documents")
    op.drop_column("documents", "delete_retry_at")
    op.drop_column("documents", "delete_bucket")
