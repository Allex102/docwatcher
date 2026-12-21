"""ingestion outbox and chunks

Revision ID: 94406e0046d9
Revises: 14eac80f0321
Create Date: 2026-12-21 12:55:02.839018+00:00

"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

# revision identifiers, used by Alembic.
revision: str = "94406e0046d9"
down_revision: Union[str, Sequence[str], None] = "14eac80f0321"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.drop_constraint("version_status", "document_versions", type_="check")
    op.create_check_constraint(
        "version_status",
        "document_versions",
        "status IN ('uploaded','pending','processing','chunking','chunked','embedding','indexed','failed')",
    )
    op.create_table(
        "document_chunks",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("document_id", sa.Uuid(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("chunk_index", sa.Integer(), nullable=False),
        sa.Column("page_number", sa.Integer(), nullable=True),
        sa.Column("start_offset", sa.Integer(), nullable=False),
        sa.Column("end_offset", sa.Integer(), nullable=False),
        sa.Column("content", sa.String(), nullable=False),
        sa.Column("content_hash", sa.String(), nullable=False),
        sa.Column("metadata", sa.JSON(), nullable=False),
        sa.CheckConstraint("start_offset >= 0 AND end_offset > start_offset", name="chunk_offsets"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "document_id", "version"],
            [
                "document_versions.tenant_id",
                "document_versions.document_id",
                "document_versions.version",
            ],
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tenant_id", "document_id", "version", "chunk_index"),
    )
    op.create_table(
        "ingestion_outbox",
        sa.Column("version_id", sa.Uuid(), nullable=False),
        sa.Column("bucket", sa.String(), nullable=False),
        sa.Column("attempt", sa.Integer(), server_default="1", nullable=False),
        sa.Column(
            "available_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("dead", sa.Boolean(), server_default="false", nullable=False),
        sa.ForeignKeyConstraint(["version_id"], ["document_versions.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("version_id"),
    )
    op.create_index(
        "ix_ingestion_due",
        "ingestion_outbox",
        ["bucket", "available_at"],
        unique=False,
        postgresql_where=sa.text("published_at IS NULL"),
    )
    op.add_column(
        "document_versions",
        sa.Column("chunk_count", sa.Integer(), server_default="0", nullable=False),
    )
    op.add_column("document_versions", sa.Column("error_code", sa.String(), nullable=True))


def downgrade() -> None:
    op.execute("UPDATE document_versions SET status='uploaded' WHERE status='chunked'")
    op.drop_constraint("version_status", "document_versions", type_="check")
    op.create_check_constraint(
        "version_status",
        "document_versions",
        "status IN ('uploaded','pending','processing','chunking','embedding','indexed','failed')",
    )
    op.drop_column("document_versions", "error_code")
    op.drop_column("document_versions", "chunk_count")
    op.drop_index(
        "ix_ingestion_due",
        table_name="ingestion_outbox",
        postgresql_where=sa.text("published_at IS NULL"),
    )
    op.drop_table("ingestion_outbox")
    op.drop_table("document_chunks")
