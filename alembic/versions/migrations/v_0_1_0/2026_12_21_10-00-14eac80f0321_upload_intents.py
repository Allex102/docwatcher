"""Track incomplete S3 writes and constrain version status."""

import sqlalchemy as sa
from alembic import op

revision = "14eac80f0321"
down_revision = "1f295dc4f8d0"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "pending_uploads",
        sa.Column("bucket", sa.String(), primary_key=True),
        sa.Column("object_key", sa.String(), primary_key=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column("cleaning", sa.Boolean(), server_default="false", nullable=False),
    )
    op.create_check_constraint(
        "version_status",
        "document_versions",
        "status IN ('uploaded','pending','processing','chunking','embedding','indexed','failed')",
    )
    op.create_index(
        "ix_documents_visible_owner",
        "documents",
        ["tenant_id", "owner_id", sa.text("created_at DESC"), "id"],
        postgresql_where=sa.text("deleting IS FALSE"),
    )


def downgrade() -> None:
    op.drop_index("ix_documents_visible_owner", table_name="documents")
    op.drop_constraint("version_status", "document_versions", type_="check")
    op.drop_table("pending_uploads")
