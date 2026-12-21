"""Preserve original destinations across model and collection changes."""

import sqlalchemy as sa
from alembic import op

from docwatcher.config import Settings

revision = "b9483c51a7f2"
down_revision = "becf401fd7a1"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Legacy jobs have no destination. Run this migration with the OLD configuration.
    settings = Settings()
    collection = settings.qdrant_collection
    model = settings.model_version
    op.create_table(
        "vector_collections",
        sa.Column("collection", sa.String(), primary_key=True),
        sa.Column("model", sa.String(), nullable=False),
    )
    op.add_column(
        "vector_jobs",
        sa.Column("collection", sa.String(), nullable=False, server_default=collection),
    )
    op.add_column(
        "vector_jobs", sa.Column("model", sa.String(), nullable=False, server_default=model)
    )
    op.alter_column("vector_jobs", "available_at", nullable=True)
    op.drop_constraint("vector_jobs_pkey", "vector_jobs", type_="primary")
    op.create_primary_key("vector_jobs_pkey", "vector_jobs", ["version_id", "collection"])
    op.execute(sa.text("""
        INSERT INTO vector_jobs(version_id,tenant_id,document_id,bucket,run_id,cleanup,attempt)
        SELECT v.id,v.tenant_id,v.document_id,:bucket,gen_random_uuid(),d.deleting,0
        FROM document_versions v JOIN documents d ON d.id=v.document_id
        WHERE v.chunk_count>0 ON CONFLICT DO NOTHING
    """).bindparams(bucket=settings.s3.bucket if settings.s3 else "documents"))
    op.execute("UPDATE vector_jobs SET available_at=now() WHERE cleanup AND available_at IS NULL")
    op.execute("INSERT INTO vector_collections SELECT DISTINCT collection,model FROM vector_jobs")
    for col in ["collection", "model"]:
        op.alter_column("vector_jobs", col, server_default=None)


def downgrade() -> None:
    op.execute("DELETE FROM vector_jobs WHERE available_at IS NULL")
    op.drop_constraint("vector_jobs_pkey", "vector_jobs", type_="primary")
    # PostgreSQL rolls back the migration if multiple pending targets need cleanup.
    op.create_primary_key("vector_jobs_pkey", "vector_jobs", ["version_id"])
    op.alter_column("vector_jobs", "available_at", nullable=False)
    op.drop_column("vector_jobs", "model")
    op.drop_column("vector_jobs", "collection")
    op.drop_table("vector_collections")
