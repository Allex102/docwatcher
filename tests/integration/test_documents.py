import asyncio
import os
from hashlib import sha256
from uuid import uuid4

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import delete

from docwatcher.config import Settings
from docwatcher.documents.storage import StorageUnavailable
from docwatcher.main import create_app
from docwatcher.models import Document, DocumentVersion, Membership, Tenant, User


@pytest.mark.postgres
@pytest.mark.skipif(os.getenv("RUN_STORAGE_TESTS") != "1", reason="Requires PostgreSQL and S3")
async def test_documents(monkeypatch: pytest.MonkeyPatch) -> None:
    config = Settings()
    assert config.app_env == "testing" and config.s3
    bucket = f"test-{uuid4().hex}"
    app = create_app(
        config.model_copy(update={"s3": config.s3.model_copy(update={"bucket": bucket})})
    )
    tenant, other, user = uuid4(), uuid4(), uuid4()
    path = "/api/v1/documents"
    headers = {"X-Tenant-ID": str(tenant), "X-User-ID": str(user)}
    files = {"file": ("a.txt", b"hello")}
    async with app.router.lifespan_context(app):
        factory = app.state.session_factory
        storage = app.state.storage
        s3 = storage.client

        def object_keys() -> list[str]:
            return [obj["Key"] for obj in s3.list_objects_v2(Bucket=bucket).get("Contents", [])]

        async with factory.begin() as session:
            session.add_all([Tenant(id=t, name="test") for t in (tenant, other)])
            session.add(User(id=user, email=f"{user}@example.org", password_hash="!"))
            await session.flush()
            session.add_all(
                [Membership(tenant_id=t, user_id=user, role="owner") for t in (tenant, other)]
            )

        def fail(*args: object) -> None:
            raise StorageUnavailable

        try:
            async with AsyncClient(
                transport=ASGITransport(app=app), base_url="http://test", headers=headers
            ) as client:
                assert (
                    await client.get(path, headers={"X-User-ID": str(uuid4())})
                ).status_code == 403
                with monkeypatch.context() as patch:
                    patch.setattr(storage, "put", fail)
                    assert (await client.post(path, files=files)).status_code == 503
                assert (await client.get(path)).json() == []
                original_put = storage.put

                def lost_response(*args: object) -> None:
                    original_put(*args)
                    raise StorageUnavailable

                with monkeypatch.context() as patch:
                    patch.setattr(storage, "put", lost_response)
                    assert (await client.post(path, files=files)).status_code == 503
                assert not object_keys()
                response = await client.post(path, files=files)
                assert response.status_code == 201, response.text
                data = response.json()
                assert data["content_hash"] == sha256(b"hello").hexdigest()
                assert data["status"] == "uploaded" and "object_key" not in data
                url = path + "/" + data["document_id"]
                assert (await client.get(path)).json()[0]["id"] == data["document_id"]
                assert (
                    await client.get(url, headers={"X-Tenant-ID": str(other)})
                ).status_code == 404
                assert (
                    await client.delete(url, headers={"X-Tenant-ID": str(other)})
                ).status_code == 404
                results = await asyncio.gather(
                    *(client.post(url + "/versions", files=files) for _ in range(2))
                )
                assert sorted(r.json()["version"] for r in results) == [2, 3]
                assert [v["version"] for v in (await client.get(url)).json()["versions"]] == [
                    3,
                    2,
                    1,
                ]
                objects = object_keys()
                assert len(objects) == 3
                with s3.get_object(Bucket=bucket, Key=objects[0])["Body"] as obj:
                    assert obj.read() == b"hello"
                with monkeypatch.context() as patch:
                    patch.setattr(storage, "remove", fail)
                    assert (await client.delete(url)).status_code == 503
                assert (await client.get(url)).status_code == 404
                assert (await client.post(url + "/versions", files=files)).status_code == 404
                assert (await client.delete(url)).status_code == 204
                assert (await client.delete(url)).status_code == 404
                assert not object_keys()
        finally:
            async with factory.begin() as session:
                for model in (DocumentVersion, Document, Membership):
                    await session.execute(delete(model).where(model.tenant_id.in_([tenant, other])))
                await session.execute(delete(User).where(User.id == user))
                await session.execute(delete(Tenant).where(Tenant.id.in_([tenant, other])))
            try:
                for key in object_keys():
                    s3.delete_object(Bucket=bucket, Key=key)
                s3.delete_bucket(Bucket=bucket)
            except s3.exceptions.NoSuchBucket:
                pass
