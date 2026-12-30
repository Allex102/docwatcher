from uuid import uuid4

import pytest
from sqlalchemy import create_engine, event
from sqlalchemy.exc import IntegrityError

from docwatcher.models import Base
from docwatcher.models.documents import Document, DocumentVersion
from docwatcher.models.users import Membership, Tenant, User


def test_document_table_name_and_version_reference():
    assert Document.__tablename__ == "documents"
    assert {fk.target_fullname for fk in DocumentVersion.__table__.foreign_keys} == {
        "documents.id",
        "documents.tenant_id",
    }


@pytest.mark.parametrize("invalid", ["owner", "tenant", "duplicate", "zero", "status"])
def test_document_constraints(invalid):
    engine = create_engine("sqlite://")
    event.listen(engine, "connect", lambda db, _: db.execute("PRAGMA foreign_keys=ON"))
    Base.metadata.create_all(engine)
    tenant, other, user, doc = (uuid4() for _ in range(4))
    with engine.begin() as conn:
        conn.execute(
            Tenant.__table__.insert(),
            [{"id": t, "name": str(t)} for t in (tenant, other)],
        )
        conn.execute(
            User.__table__.insert(),
            {"id": user, "email": "a@example.org", "password_hash": "test"},
        )
        conn.execute(
            Membership.__table__.insert(),
            {"tenant_id": tenant, "user_id": user, "role": "owner"},
        )
        documents = Document.__table__.insert().values(owner_id=user, title="Example")
        conn.execute(documents.values(id=doc, tenant_id=tenant))
        versions = DocumentVersion.__table__.insert().values(
            document_id=doc,
            tenant_id=tenant,
            filename="a.txt",
            size_bytes=1,
            content_hash="abc",
        )
        conn.execute(versions.values(version=1, object_key="first"))
        attempts = {
            "owner": documents.values(tenant_id=other),
            "tenant": versions.values(tenant_id=other, version=2, object_key="second"),
            "duplicate": versions.values(version=1, object_key="second"),
            "status": versions.values(version=2, object_key="second", status="unknown"),
            "zero": versions.values(version=0, object_key="second"),
        }
        with pytest.raises(IntegrityError):
            conn.execute(attempts[invalid])
