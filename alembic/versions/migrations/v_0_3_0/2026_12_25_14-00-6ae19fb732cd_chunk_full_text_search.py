"""Index existing and future chunks for PostgreSQL full-text search."""

import sqlalchemy as sa
from alembic import op

revision = "6ae19fb732cd"
down_revision = "2e5abc8c7719"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_index(
        "ix_document_chunks_fts",
        "document_chunks",
        [sa.text("to_tsvector('russian'::regconfig, content)")],
        postgresql_using="gin",
    )


def downgrade() -> None:
    op.drop_index("ix_document_chunks_fts", table_name="document_chunks")
