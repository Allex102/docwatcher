"""Queue vector indexing and cleanup independently of Kafka offsets."""

from alembic import op
import sqlalchemy as sa

revision = "becf401fd7a1"
down_revision = "26b35f548dfa"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "vector_jobs",
        sa.Column("version_id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("document_id", sa.Uuid(), nullable=False),
        sa.Column("bucket", sa.String(), nullable=False),
        sa.Column("run_id", sa.Uuid(), nullable=False),
        sa.Column("cleanup", sa.Boolean(), nullable=False),
        sa.Column("attempt", sa.Integer(), nullable=False),
        sa.Column("available_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_vector_due", "vector_jobs", ["bucket", "available_at"])


def downgrade() -> None:
    op.execute(
        "UPDATE document_versions SET status='chunked', error_code=NULL WHERE status IN ('embedding','indexed')"
    )
    op.drop_table("vector_jobs")
