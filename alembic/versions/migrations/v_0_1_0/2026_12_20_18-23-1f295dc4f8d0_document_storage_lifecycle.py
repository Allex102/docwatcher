"""document_storage_lifecycle

Revision ID: 1f295dc4f8d0
Revises: 06555add62fd
Create Date: 2026-12-20 18:23:28.794812+00:00

"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

# revision identifiers, used by Alembic.
revision: str = "1f295dc4f8d0"
down_revision: Union[str, Sequence[str], None] = "06555add62fd"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column(
        "document_versions",
        sa.Column("status", sa.String(), server_default="uploaded", nullable=False),
    )
    op.add_column(
        "documents", sa.Column("deleting", sa.Boolean(), server_default="false", nullable=False)
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_column("documents", "deleting")
    op.drop_column("document_versions", "status")
