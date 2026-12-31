"""Private folders, favorites and conversation branches."""

import sqlalchemy as sa
from alembic import op

revision = "f91e58c0dd37"
down_revision = "e38a4ae319d0"
branch_labels = None
depends_on = None


def membership() -> sa.ForeignKeyConstraint:
    return sa.ForeignKeyConstraint(
        ["tenant_id", "user_id"],
        ["memberships.tenant_id", "memberships.user_id"],
        ondelete="CASCADE",
    )


def upgrade() -> None:
    op.add_column("chat_turns", sa.Column("reply_to", sa.Uuid()))
    op.create_table(
        "document_folders",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.String(100), nullable=False),
        membership(),
        sa.UniqueConstraint("tenant_id", "user_id", "name"),
        sa.UniqueConstraint("tenant_id", "user_id", "id"),
    )
    op.create_table(
        "document_preferences",
        sa.Column("tenant_id", sa.Uuid(), primary_key=True),
        sa.Column("user_id", sa.Uuid(), primary_key=True),
        sa.Column("document_id", sa.Uuid(), primary_key=True),
        sa.Column("folder_id", sa.Uuid()),
        sa.Column("favorite", sa.Boolean(), nullable=False, server_default=sa.false()),
        membership(),
        sa.ForeignKeyConstraint(
            ["tenant_id", "document_id"],
            ["documents.tenant_id", "documents.id"],
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "user_id", "folder_id"],
            ["document_folders.tenant_id", "document_folders.user_id", "document_folders.id"],
        ),
    )


def downgrade() -> None:
    op.drop_table("document_preferences")
    op.drop_table("document_folders")
    op.drop_column("chat_turns", "reply_to")
