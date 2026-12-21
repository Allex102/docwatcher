import asyncio
import os
import sys
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import timedelta
from hashlib import sha256
from threading import Event
from typing import BinaryIO
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import delete, func, select, text, update

from docwatcher.config import Settings
from docwatcher.documents.recovery import recover_uploads
from docwatcher.documents.repository import DocumentRepository
from docwatcher.documents.service import DocumentService
from docwatcher.documents.storage import DocumentStorage
from docwatcher.exceptions import StorageUnavailable
from docwatcher.ingestion.pipeline import Message, process, publish_batch
from docwatcher.main import create_app
from docwatcher.models import (
    Document,
    DocumentChunk,
    DocumentVersion,
    IngestionEvent,
    Membership,
    Tenant,
    User,
)
from docwatcher.models.documents import PendingUpload

pytestmark = [
    pytest.mark.postgres,
    pytest.mark.skipif(os.getenv("RUN_STORAGE_TESTS") != "1", reason="Requires PostgreSQL and S3"),
]
path = "/api/v1/documents"
files = {"file": ("a.txt", b"hello")}


@dataclass
class Scenario:
    app: FastAPI
    client: AsyncClient
    storage: DocumentStorage
    object_keys: Callable[[], list[str]]
    other_headers: dict[str, str]
    peer_headers: dict[str, str]


def fail(*args: object) -> None:
    raise StorageUnavailable


@pytest.fixture
async def scenario() -> AsyncIterator[Scenario]:
    config = Settings()
    assert config.app_env == "testing" and config.s3
    bucket = f"test-{uuid4().hex}"
    app = create_app(
        config.model_copy(update={"s3": config.s3.model_copy(update={"bucket": bucket})})
    )
    tenant, other, user, peer = uuid4(), uuid4(), uuid4(), uuid4()
    headers = {"X-Tenant-ID": str(tenant), "X-User-ID": str(user)}
    async with app.router.lifespan_context(app):
        factory = app.state.session_factory
        storage = app.state.storage
        s3 = storage.client

        def object_keys() -> list[str]:
            return [obj["Key"] for obj in s3.list_objects_v2(Bucket=bucket).get("Contents", [])]

        async with factory.begin() as session:
            session.add_all([Tenant(id=t, name="test") for t in (tenant, other)])
            for uid in (user, peer):
                session.add(User(id=uid, email=f"{uid}@example.org", password_hash="!"))
            await session.flush()
            session.add(Membership(tenant_id=tenant, user_id=peer, role="owner"))
            session.add_all(
                [Membership(tenant_id=t, user_id=user, role="owner") for t in (tenant, other)]
            )

        try:
            async with AsyncClient(
                transport=ASGITransport(app=app), base_url="http://test", headers=headers
            ) as client:
                yield Scenario(
                    app,
                    client,
                    storage,
                    object_keys,
                    {"X-Tenant-ID": str(other)},
                    {"X-User-ID": str(peer)},
                )
        finally:
            async with factory.begin() as session:
                await session.execute(delete(PendingUpload).where(PendingUpload.bucket == bucket))
                for model in (DocumentVersion, Document, Membership):
                    await session.execute(delete(model).where(model.tenant_id.in_([tenant, other])))
                await session.execute(delete(User).where(User.id.in_([user, peer])))
                await session.execute(delete(Tenant).where(Tenant.id.in_([tenant, other])))
            try:
                for key in object_keys():
                    s3.delete_object(Bucket=bucket, Key=key)
                s3.delete_bucket(Bucket=bucket)
            except s3.exceptions.NoSuchBucket:
                pass


async def test_documents(scenario: Scenario, monkeypatch: pytest.MonkeyPatch) -> None:
    client, storage, object_keys = scenario.client, scenario.storage, scenario.object_keys
    s3, bucket = storage.client, storage.bucket
    assert (await client.get(path, headers={"X-User-ID": str(uuid4())})).status_code == 403
    with monkeypatch.context() as patch:
        patch.setattr(storage, "put", fail)
        assert (await client.post(path, files=files)).status_code == 503
    assert (await client.get(path)).json() == []
    original_put = storage.put

    def lost_response(key: str, stream: BinaryIO, size: int) -> None:
        original_put(key, stream, size)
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
    assert (await client.get(url, headers=scenario.other_headers)).status_code == 404
    assert (await client.delete(url, headers=scenario.other_headers)).status_code == 404
    results = await asyncio.gather(
        *(client.post(url + "/versions", files=files) for _ in range(10))
    )
    assert all(r.status_code == 201 for r in results)
    assert sorted(r.json()["version"] for r in results) == list(range(2, 12))
    assert [v["version"] for v in (await client.get(url)).json()["versions"]] == list(
        range(11, 0, -1)
    )
    objects = object_keys()
    assert len(objects) == 11
    with s3.get_object(Bucket=bucket, Key=objects[0])["Body"] as obj:
        assert obj.read() == b"hello"
    original_remove = storage.remove

    def partial_delete(key: str) -> None:
        assert scenario.app.state.engine.pool.checkedout() == 0
        if len(object_keys()) == 10:
            raise StorageUnavailable
        original_remove(key)

    with monkeypatch.context() as patch:
        patch.setattr(storage, "remove", partial_delete)
        assert (await client.delete(url)).status_code == 503
    assert len(object_keys()) == 10
    assert (await client.get(url)).status_code == 404
    assert (await client.post(url + "/versions", files=files)).status_code == 404
    assert (await client.delete(url)).status_code == 204
    assert (await client.delete(url)).status_code == 404
    assert not object_keys()


async def test_download_version(scenario: Scenario) -> None:
    client = scenario.client
    first = await client.post(path, files={"file": ("тест 1.txt", b"hello")})
    url = f"{path}/{first.json()['document_id']}/versions"
    assert (await client.post(url, files={"file": ("b.txt", b"world")})).status_code == 201
    original = await client.get(url + "/1/download")
    assert original.content == b"hello"
    assert original.headers["content-disposition"].endswith("%D1%82%D0%B5%D1%81%D1%82%201.txt")
    assert (await client.get(url + "/2/download")).content == b"world"
    assert (await client.get(url + "/3/download")).status_code == 404
    assert (
        await client.get(url + "/1/download", headers=scenario.other_headers)
    ).status_code == 404
    for key in scenario.object_keys():
        scenario.storage.client.put_object(Bucket=scenario.storage.bucket, Key=key, Body=b"wrong")
    assert (await client.get(url + "/1/download")).status_code == 503


async def test_delete_while_uploading(scenario: Scenario, monkeypatch: pytest.MonkeyPatch) -> None:
    client, storage = scenario.client, scenario.storage
    doc = await client.post(path, files=files)
    url = f"{path}/{doc.json()['document_id']}"
    started, resume = Event(), Event()
    put = storage.put

    def slow_put(key: str, stream: BinaryIO, size: int) -> None:
        started.set()
        assert resume.wait(10)
        put(key, stream, size)

    monkeypatch.setattr(storage, "put", slow_put)
    task = asyncio.create_task(client.post(url + "/versions", files=files))
    try:
        assert await asyncio.to_thread(started.wait, 5)
        assert scenario.app.state.engine.pool.checkedout() == 0
        async with asyncio.timeout(5):
            assert (await client.delete(url)).status_code == 204
    finally:
        resume.set()
        result = await task
    assert result.status_code == 404
    assert not scenario.object_keys()


@pytest.mark.parametrize("stage", ["before_commit", "after_commit"])
async def test_failed_or_unconfirmed_commit(
    scenario: Scenario, stage: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    transaction = DocumentService.transaction
    commits = 0

    @asynccontextmanager
    async def interrupt_finalization(service: DocumentService) -> AsyncIterator[DocumentRepository]:
        nonlocal commits
        commits += 1
        async with transaction(service) as repo:
            yield repo
            if commits == 2 and stage == "before_commit":
                # Fail only at PostgreSQL COMMIT, after a successful PUT and flush.
                await repo.session.execute(
                    text(
                        "CREATE TEMP TABLE bad_commit (n int UNIQUE DEFERRABLE INITIALLY DEFERRED) ON COMMIT DROP"
                    )
                )
                await repo.session.execute(text("INSERT INTO bad_commit VALUES (1), (1)"))
        if commits == 2 and stage == "after_commit":
            raise ConnectionError("simulated lost response")

    with monkeypatch.context() as patch:
        patch.setattr(DocumentService, "transaction", interrupt_finalization)
        response = await scenario.client.post(path, files=files)
    assert response.status_code == 500
    assert scenario.app.state.engine.pool.checkedout() == 0
    expected = 1 if stage == "after_commit" else 0
    assert len((await scenario.client.get(path)).json()) == expected
    assert len(scenario.object_keys()) == expected


async def test_recover_after_failed_cleanup(
    scenario: Scenario, monkeypatch: pytest.MonkeyPatch
) -> None:
    storage = scenario.storage
    factory = scenario.app.state.session_factory
    put = storage.put

    def interrupted(key: str, stream: BinaryIO, size: int) -> None:
        put(key, stream, size)
        raise StorageUnavailable

    with monkeypatch.context() as patch:
        patch.setattr(storage, "put", interrupted)
        patch.setattr(storage, "remove", fail)
        assert (await scenario.client.post(path, files=files)).status_code == 503

    assert len(scenario.object_keys()) == 1
    assert await recover_uploads(factory, storage, apply=True) == 0
    async with factory.begin() as session:
        await session.execute(
            update(PendingUpload)
            .where(PendingUpload.bucket == storage.bucket)
            .values(created_at=func.now() - timedelta(hours=2))
        )
    assert await recover_uploads(factory, storage, apply=False) == 1
    assert len(scenario.object_keys()) == 1
    assert await recover_uploads(factory, storage, apply=True) == 1
    assert not scenario.object_keys()
    assert await recover_uploads(factory, storage, apply=True) == 0


async def test_parallel_tenant_uploads(scenario: Scenario) -> None:
    client = scenario.client
    first = await client.post(path, files=files)
    original_id = first.json()["document_id"]
    repeated, other = await asyncio.gather(
        client.post(path, files=files),
        client.post(path, files=files, headers=scenario.other_headers),
    )
    repeated_id, other_id = repeated.json()["document_id"], other.json()["document_id"]
    assert len({original_id, repeated_id, other_id}) == 3
    assert {doc["id"] for doc in (await client.get(path)).json()} == {original_id, repeated_id}
    other_docs = await client.get(path, headers=scenario.other_headers)
    assert [doc["id"] for doc in other_docs.json()] == [other_id]
    assert len(scenario.object_keys()) == 3


async def test_same_tenant_other_owner(scenario: Scenario) -> None:
    client, peer = scenario.client, scenario.peer_headers
    created = await client.post(path, files=files)
    url = f"{path}/{created.json()['document_id']}"
    assert (await client.get(path, headers=peer)).json() == []
    assert (await client.get(url, headers=peer)).status_code == 404
    assert (await client.get(url + "/versions/1/download", headers=peer)).status_code == 404
    assert (await client.post(url + "/versions", files=files, headers=peer)).status_code == 404
    assert (await client.delete(url, headers=peer)).status_code == 404
    assert (await client.get(url + "/versions/1/download")).content == b"hello"
    assert len(scenario.object_keys()) == 1


async def test_delete_missing_bucket_preserves_metadata(
    scenario: Scenario, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = scenario.client
    created = await client.post(path, files=files)
    doc_id = UUID(created.json()["document_id"])
    url = f"{path}/{doc_id}"
    with monkeypatch.context() as patch:
        patch.setattr(scenario.storage, "bucket", f"missing-{uuid4().hex}")
        response = await client.delete(url)
        assert response.status_code == 503
        assert response.json()["code"] == "storage_unavailable"

    async with scenario.app.state.session_factory() as session:
        doc = await session.get(Document, doc_id)
        assert doc and doc.deleting
        key = await session.scalar(
            select(DocumentVersion.object_key).where(DocumentVersion.document_id == doc_id)
        )
        assert key and scenario.object_keys() == [key]
    assert (await client.delete(url)).status_code == 204
    assert not scenario.object_keys()


async def test_recovery_before_bucket_creation(scenario: Scenario) -> None:
    storage = scenario.storage
    factory = scenario.app.state.session_factory
    assert not storage.bucket_exists()
    async with factory.begin() as session:
        session.add(
            PendingUpload(
                bucket=storage.bucket,
                object_key="never-uploaded",
                created_at=func.now() - timedelta(hours=2),
            )
        )

    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-m",
        "docwatcher.documents.recovery",
        env={**os.environ, "S3_BUCKET": storage.bucket},
        stdout=asyncio.subprocess.PIPE,
    )
    stdout, _ = await asyncio.wait_for(process.communicate(), timeout=30)
    assert process.returncode == 0
    assert b"Stale uploads: 1 (dry run)" in stdout
    assert await recover_uploads(factory, storage, apply=True) == 1
    assert await recover_uploads(factory, storage, apply=False) == 0
    assert not storage.bucket_exists()


async def test_ingestion_redelivery_and_delete(scenario: Scenario) -> None:
    client, storage = scenario.client, scenario.storage
    factory = scenario.app.state.session_factory
    settings = scenario.app.state.settings
    created = await client.post(path, files=files)
    url = f"{path}/{created.json()['document_id']}"
    sent: list[Message] = []

    async def send(message: Message) -> None:
        sent.append(message)
        if len(sent) == 1:
            raise ConnectionError("lost broker acknowledgement")

    with pytest.raises(ConnectionError):
        await publish_batch(factory, storage.bucket, send)
    assert await publish_batch(factory, storage.bucket, send) == 1
    assert sent[0] == sent[1]
    await asyncio.gather(*(process(factory, storage, settings, m) for m in sent))
    await process(factory, storage, settings, sent[0])
    version = (await client.get(url)).json()["versions"][0]
    assert version["status"] == "chunked" and version["chunk_count"] == 1
    query = select(DocumentChunk).where(DocumentChunk.document_id == UUID(version["document_id"]))
    async with factory() as session:
        chunk = (await session.scalars(query)).one()
        assert chunk.content == "hello" and chunk.attributes["format"] == "txt"
    assert (await client.delete(url)).status_code == 204
    await process(factory, storage, settings, sent[0])
    async with factory() as session:
        assert await session.scalar(query) is None


async def test_retry_backoff_and_dlq(scenario: Scenario, monkeypatch: pytest.MonkeyPatch) -> None:
    storage = scenario.storage
    factory = scenario.app.state.session_factory
    settings = scenario.app.state.settings
    created = await scenario.client.post(path, files=files)
    url = f"{path}/{created.json()['document_id']}"
    sent: list[Message] = []
    monkeypatch.setattr(storage, "read", fail)

    async def send(message: Message) -> None:
        sent.append(message)

    for attempt in range(1, 4):
        assert await publish_batch(factory, storage.bucket, send) == 1
        message = sent[-1]
        assert message.attempt == attempt and message.error_code is None
        await process(factory, storage, settings, message)
        await process(factory, storage, settings, message)
        if attempt < 3:
            assert await publish_batch(factory, storage.bucket, send) == 0
            async with factory.begin() as session:
                await session.execute(
                    update(IngestionEvent)
                    .where(IngestionEvent.version_id == message.version_id)
                    .values(available_at=func.now())
                )
    assert await publish_batch(factory, storage.bucket, send) == 1
    assert sent[-1].error_code == "storage_unavailable"
    assert await publish_batch(factory, storage.bucket, send) == 0
    version = (await scenario.client.get(url)).json()["versions"][0]
    assert version["status"] == "failed" and version["chunk_count"] == 0


async def test_delete_while_processing(scenario: Scenario, monkeypatch: pytest.MonkeyPatch) -> None:
    storage = scenario.storage
    factory = scenario.app.state.session_factory
    created = await scenario.client.post(path, files=files)
    url = f"{path}/{created.json()['document_id']}"
    started, resume = Event(), Event()
    read = storage.read

    def slow_read(key: str, size: int, digest: str) -> bytes:
        data = read(key, size, digest)
        started.set()
        assert resume.wait(10)
        return data

    monkeypatch.setattr(storage, "read", slow_read)
    async with factory() as session:
        version_id = await session.scalar(
            select(IngestionEvent.version_id).where(IngestionEvent.bucket == storage.bucket)
        )
    message = Message(version_id=version_id, attempt=1)
    task = asyncio.create_task(process(factory, storage, scenario.app.state.settings, message))
    try:
        assert await asyncio.to_thread(started.wait, 5)
        assert (await scenario.client.delete(url)).status_code == 204
    finally:
        resume.set()
        await task
    async with factory() as session:
        assert await session.get(IngestionEvent, version_id) is None
        assert await session.get(DocumentVersion, version_id) is None
