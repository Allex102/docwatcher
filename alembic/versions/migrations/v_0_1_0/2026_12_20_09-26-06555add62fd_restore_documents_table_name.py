"""restore documents table name

Revision ID: 06555add62fd
Revises: 0be2a28cd740
Create Date: 2026-12-20 09:26:01.666529+00:00

"""

from collections.abc import Sequence

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "06555add62fd"
down_revision: str | Sequence[str] | None = "0be2a28cd740"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Repair databases created with the short-lived variant of 0be2a28cd740."""
    # Only rename the table referenced by document_versions. PostgreSQL keeps
    # foreign keys intact but does not rename the generated constraint names.
    op.execute("""
        DO $$
        BEGIN
            IF EXISTS (
                SELECT 1 FROM pg_constraint
                WHERE contype = 'f'
                  AND conrelid = 'document_versions'::regclass
                  AND confrelid = to_regclass('models')
            ) THEN
                ALTER TABLE models RENAME TO documents;
                ALTER TABLE documents RENAME CONSTRAINT models_pkey TO documents_pkey;
                ALTER TABLE documents RENAME CONSTRAINT models_tenant_id_id_key
                    TO documents_tenant_id_id_key;
                ALTER TABLE documents RENAME CONSTRAINT models_tenant_id_owner_id_fkey
                    TO documents_tenant_id_owner_id_fkey;
            ELSIF to_regclass('documents') IS NULL THEN
                RAISE EXCEPTION 'Missing documents table and no legacy document_versions foreign key';
            END IF;
        END $$;
        """)


def downgrade() -> None:
    """The original 0be2a28cd740 already uses documents in both directions."""
