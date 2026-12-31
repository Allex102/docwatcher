import asyncio
import os
import sys
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import timedelta
from hashlib import sha256
from threading import Event
from typing import Any, BinaryIO
from unittest.mock import Mock
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import delete, func, select, text, update
from sqlalchemy.ext.asyncio import AsyncConnection

from docwatcher.config import Settings
from docwatcher.documents.cleanup import DocumentCleanup
from docwatcher.documents.enums import VersionStatus
from docwatcher.documents.repository import DocumentRepository
from docwatcher.documents.service import DocumentAccess, DocumentSession, ProcessingService
from docwatcher.documents.validation import inspect_file
from docwatcher.dto import FileInfo
from docwatcher.exceptions import StorageUnavailable
from docwatcher.indexing import worker
from docwatcher.indexing.embeddings import Embeddings
from docwatcher.indexing.reconcile import reconcile
from docwatcher.infrastructure.qdrant import Qdrant, match
from docwatcher.infrastructure.s3 import S3Storage
from docwatcher.infrastructure.tei import TEI
from docwatcher.infrastructure.unit_of_work import UnitOfWork
from docwatcher.ingestion.message import Message
from docwatcher.ingestion.outbox import publish_batch, recover
from docwatcher.ingestion.pipeline import process
from docwatcher.main import create_app
from docwatcher.models import (
    Document,
    DocumentChunk,
    DocumentGrant,
    DocumentVersion,
    IngestionEvent,
    Membership,
    Tenant,
    User,
    VectorCollection,
    VectorJob,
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
    storage: S3Storage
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
                await session.execute(delete(VectorJob).where(VectorJob.bucket == bucket))
                await session.execute(
                    delete(VectorCollection).where(
                        VectorCollection.collection.in_([bucket, bucket + "-new"])
                    )
                )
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
    (listed,) = (await client.get(path)).json()
    assert listed["id"] == data["document_id"]
    assert listed["latest_version"] == data
    assert (await client.get(url, headers=scenario.other_headers)).status_code == 404
    assert (await client.delete(url, headers=scenario.other_headers)).status_code == 404
    results = await asyncio.gather(
        *(client.post(url + "/versions", files=files) for _ in range(10))
    )
    assert all(r.status_code == 201 for r in results)
    (listed,) = (await client.get(path)).json()
    assert listed["latest_version"]["version"] == 11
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


async def test_revoke_access_during_download(
    scenario: Scenario, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, peer = scenario.client, scenario.peer_headers
    factory = scenario.app.state.session_factory
    created = await client.post(path, files=files)
    doc_id = UUID(created.raise_for_status().json()["document_id"])
    grant = DocumentGrant(
        id=uuid4(),
        tenant_id=UUID(client.headers["X-Tenant-ID"]),
        document_id=doc_id,
        user_id=UUID(peer["X-User-ID"]),
    )
    async with factory.begin() as session:
        session.add(grant)
    url = f"{path}/{doc_id}/versions/1/download"
    assert (await client.get(url, headers=peer)).content == b"hello"

    # Revoke while the storage call is in flight, after the first permission check.
    fetched, resume = Event(), Event()
    read = scenario.storage.read

    def slow_read(key: str, size: int, digest: str) -> bytes:
        data = read(key, size, digest)
        fetched.set()
        assert resume.wait(10)
        return data

    with monkeypatch.context() as patch:
        patch.setattr(scenario.storage, "read", slow_read)
        task = asyncio.create_task(client.get(url, headers=peer))
        try:
            assert await asyncio.to_thread(fetched.wait, 5)
            assert scenario.app.state.engine.pool.checkedout() == 0
            async with factory.begin() as session:
                await session.delete(grant)
        finally:
            resume.set()
            result = await task
    assert result.status_code == 404
    assert b"hello" not in result.content
    assert (await client.get(url)).content == b"hello"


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


async def test_upload_rechecks_access_after_file_inspection(
    scenario: Scenario, monkeypatch: pytest.MonkeyPatch
) -> None:
    state = scenario.app.state
    started, resume = Event(), Event()

    def inspect(name: str, stream: BinaryIO) -> FileInfo:
        started.set()
        assert resume.wait(10)
        return inspect_file(name, stream)

    monkeypatch.setattr("docwatcher.documents.use_cases.inspect_file", inspect)
    put = Mock(wraps=scenario.storage.put)
    monkeypatch.setattr(scenario.storage, "put", put)
    request = asyncio.create_task(scenario.client.post(path, files=files))
    try:
        assert await asyncio.to_thread(started.wait, 10)
        assert state.engine.pool.checkedout() == 0
        async with state.session_factory.begin() as db:
            await db.execute(
                update(Membership)
                .where(
                    Membership.tenant_id == UUID(scenario.client.headers["X-Tenant-ID"]),
                    Membership.user_id == UUID(scenario.client.headers["X-User-ID"]),
                )
                .values(blocked=True)
            )
    finally:
        resume.set()
        response = await request
    assert response.status_code == 403
    put.assert_not_called()
    async with state.session_factory() as db:
        assert not await db.scalar(
            select(PendingUpload).where(PendingUpload.bucket == scenario.storage.bucket)
        )


@pytest.mark.parametrize("stage", ["before_commit", "after_commit"])
async def test_failed_or_unconfirmed_commit(
    scenario: Scenario, stage: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    transaction = DocumentAccess.transaction
    put = Mock(wraps=scenario.storage.put)
    monkeypatch.setattr(scenario.storage, "put", put)

    @asynccontextmanager
    async def interrupt_finalization(
        service: DocumentAccess, *, write: bool = False
    ) -> AsyncIterator[DocumentSession]:
        async with transaction(service, write=write) as repo:
            yield repo
            if put.called and stage == "before_commit":
                # Fail only at PostgreSQL COMMIT, after a successful PUT and flush.
                await repo.documents.session.execute(
                    text(
                        "CREATE TEMP TABLE bad_commit (n int UNIQUE DEFERRABLE INITIALLY DEFERRED) ON COMMIT DROP"
                    )
                )
                await repo.documents.session.execute(text("INSERT INTO bad_commit VALUES (1), (1)"))
        if put.called and stage == "after_commit":
            raise ConnectionError("simulated lost response")

    with monkeypatch.context() as patch:
        patch.setattr(DocumentAccess, "transaction", interrupt_finalization)
        response = await scenario.client.post(path, files=files)
    put.assert_called_once()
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
    cleanup = DocumentCleanup(UnitOfWork(factory))
    put = storage.put

    def interrupted(key: str, stream: BinaryIO, size: int) -> None:
        put(key, stream, size)
        raise StorageUnavailable

    with monkeypatch.context() as patch:
        patch.setattr(storage, "put", interrupted)
        patch.setattr(storage, "remove", fail)
        assert (await scenario.client.post(path, files=files)).status_code == 503

    assert len(scenario.object_keys()) == 1
    assert await cleanup.recover_uploads(storage, apply=True) == 0
    async with factory.begin() as session:
        await session.execute(
            update(PendingUpload)
            .where(PendingUpload.bucket == storage.bucket)
            .values(created_at=func.now() - timedelta(hours=2))
        )
    assert await cleanup.recover_uploads(storage, apply=False) == 1
    assert len(scenario.object_keys()) == 1
    assert await cleanup.recover_uploads(storage, apply=True) == 1
    assert not scenario.object_keys()
    assert await cleanup.recover_uploads(storage, apply=True) == 0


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
    cleanup = DocumentCleanup(UnitOfWork(factory))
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
    assert await cleanup.recover_uploads(storage, apply=True) == 1
    assert await cleanup.recover_uploads(storage, apply=False) == 0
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


async def test_publisher_leases_and_recovery(scenario: Scenario) -> None:
    factory = scenario.app.state.session_factory
    bucket = scenario.storage.bucket
    assert (await scenario.client.post(path, files=files)).status_code == 201
    sent: list[Message] = []

    async def send(message: Message) -> None:
        sent.append(message)

    async def slow_send(message: Message) -> None:
        assert await publish_batch(factory, bucket, send) == 0
        # Simulate the death of the publisher, leaving an unacknowledged lease.
        raise asyncio.CancelledError

    with pytest.raises(asyncio.CancelledError):
        await publish_batch(factory, bucket, slow_send)
    assert await publish_batch(factory, bucket, send) == 0
    async with factory.begin() as session:
        await session.execute(
            update(IngestionEvent)
            .where(IngestionEvent.bucket == bucket)
            .values(lease_until=func.now() - timedelta(seconds=1))
        )
    assert await publish_batch(factory, bucket, send) == 1
    assert await recover(factory, bucket) == 0
    async with factory.begin() as session:
        await session.execute(
            update(IngestionEvent)
            .where(IngestionEvent.bucket == bucket)
            .values(published_at=func.now() - timedelta(days=14))
        )
    assert await recover(factory, "other-bucket") == 0
    assert await recover(factory, bucket) == 1
    assert await publish_batch(factory, bucket, send) == 0
    assert await recover(factory, bucket, apply=True) == 1
    assert await recover(factory, bucket, apply=True) == 0
    assert await publish_batch(factory, bucket, send) == 1
    assert sent[0] == sent[1]


async def test_worker_lease_fences_abandoned_result(
    scenario: Scenario, monkeypatch: pytest.MonkeyPatch
) -> None:
    factory = scenario.app.state.session_factory
    storage = scenario.storage
    settings = scenario.app.state.settings
    created = await scenario.client.post(path, files=files)
    url = f"{path}/{created.json()['document_id']}"
    sent: list[Message] = []

    async def send(message: Message) -> None:
        sent.append(message)

    assert await publish_batch(factory, storage.bucket, send) == 1
    started, resume = Event(), Event()
    read = storage.read

    def slow(*args) -> bytes:
        started.set()
        assert resume.wait(20)
        return read(*args)

    monkeypatch.setattr(storage, "read", slow)
    task = asyncio.create_task(process(factory, storage, settings, sent[0]))
    try:
        assert await asyncio.to_thread(started.wait, 5)
        await process(factory, storage, settings, sent[0])
        assert await recover(factory, storage.bucket, apply=True) == 0
        async with factory.begin() as session:
            await session.execute(
                update(IngestionEvent)
                .where(IngestionEvent.bucket == storage.bucket)
                .values(lease_until=func.now() - timedelta(seconds=1))
            )
        assert await recover(factory, storage.bucket, apply=True) == 1
    finally:
        resume.set()
        await task
    assert (await scenario.client.get(url)).json()["versions"][0]["status"] == "pending"
    assert await publish_batch(factory, storage.bucket, send) == 1
    await process(factory, storage, settings, sent[-1])
    assert (await scenario.client.get(url)).json()["versions"][0]["status"] == "chunked"


async def test_changed_bucket_preserves_document_and_jobs(
    scenario: Scenario, monkeypatch: pytest.MonkeyPatch
) -> None:
    state, storage, client = scenario.app.state, scenario.storage, scenario.client
    created = (await client.post(path, files=files)).raise_for_status().json()
    doc_id = UUID(created["document_id"])
    url = f"{path}/{doc_id}"

    async def consume(message: Message) -> None:
        await process(state.session_factory, storage, state.settings, message)

    assert await publish_batch(state.session_factory, storage.bucket, consume) == 1
    async with state.session_factory() as db:
        job = (await db.scalars(select(VectorJob).where(VectorJob.document_id == doc_id))).one()
        version_id = job.version_id
        before = (job.run_id, job.bucket, job.available_at)
        assert before[2] is not None
        assert await db.get(IngestionEvent, version_id) is None

    with monkeypatch.context() as patch:
        patch.setattr(storage, "bucket", f"other-{uuid4().hex}")
        read, put = Mock(), Mock()
        patch.setattr(storage, "read", read)
        patch.setattr(storage, "put", put)
        for response in (
            await client.get(url + "/versions/1/download"),
            await client.post(url + "/versions", files=files),
            await client.post(url + "/versions/1/reprocess"),
            await client.post(url + "/reindex"),
        ):
            assert response.status_code == 503
            assert response.json()["code"] == "storage_unavailable"
        read.assert_not_called()
        put.assert_not_called()

    async with state.session_factory() as db:
        job = (await db.scalars(select(VectorJob).where(VectorJob.document_id == doc_id))).one()
        assert (job.run_id, job.bucket, job.available_at) == before
        assert await db.get(IngestionEvent, version_id) is None
    (version,) = (await client.get(url)).json()["versions"]
    assert version["status"] == "chunked"
    assert (await client.get(url + "/versions/1/download")).content == b"hello"


async def test_reprocess_version(scenario: Scenario, monkeypatch: pytest.MonkeyPatch) -> None:
    factory = scenario.app.state.session_factory
    client, storage = scenario.client, scenario.storage
    settings = scenario.app.state.settings
    created = await client.post(path, files=files)
    url = f"{path}/{created.json()['document_id']}"
    route = url + "/versions/1/reprocess"
    sent: list[Message] = []

    async def send(message: Message) -> None:
        sent.append(message)

    assert (await client.post(route, headers=scenario.peer_headers)).status_code == 404
    assert (await client.post(route, headers=scenario.other_headers)).status_code == 404
    assert (await client.post(route)).status_code == 409
    assert await publish_batch(factory, storage.bucket, send) == 1
    await process(factory, storage, settings, sent[0])
    responses = await asyncio.gather(client.post(route), client.post(route))
    assert sorted(r.status_code for r in responses) == [202, 409]
    await process(factory, storage, settings, sent[0])
    assert await publish_batch(factory, storage.bucket, send) == 1
    assert sent[-1].run_id is not None

    async def timeout(*args: object) -> None:
        raise TimeoutError

    with monkeypatch.context() as patch:
        patch.setattr("docwatcher.ingestion.pipeline.parse", timeout)
        await process(factory, storage, settings, sent[-1])
    version = (await client.get(url)).json()["versions"][0]
    assert version["error_code"] == "ingestion_timeout" and version["chunk_count"] == 1
    assert (await client.post(route)).status_code == 409
    assert await publish_batch(factory, storage.bucket, send) == 1
    assert sent[-1].error_code == "ingestion_timeout"
    assert (await client.post(route)).status_code == 202
    assert await publish_batch(factory, storage.bucket, send) == 1
    assert sent[-1].run_id != sent[1].run_id
    await process(
        factory,
        storage,
        settings.model_copy(update={"chunk_size": 3, "chunk_overlap": 0}),
        sent[-1],
    )
    versions = (await client.get(url)).json()["versions"]
    assert len(versions) == 1 and versions[0]["chunk_count"] == 2
    async with factory() as session:
        chunks = await session.scalars(
            select(DocumentChunk.content)
            .where(DocumentChunk.document_id == UUID(versions[0]["document_id"]))
            .order_by(DocumentChunk.chunk_index)
        )
        assert list(chunks) == ["hel", "lo"]
    assert len(scenario.object_keys()) == 1


async def test_reprocess_phase_two_version(scenario: Scenario) -> None:
    created = await scenario.client.post(path, files=files)
    url = f"{path}/{created.json()['document_id']}"
    factory = scenario.app.state.session_factory
    async with factory.begin() as session:
        # Legacy versions have status uploaded and no outbox entry.
        await session.execute(
            delete(IngestionEvent).where(IngestionEvent.bucket == scenario.storage.bucket)
        )
    assert (await scenario.client.post(url + "/versions/2/reprocess")).status_code == 404
    response = await scenario.client.post(url + "/versions/1/reprocess")
    assert response.status_code == 202
    assert response.json()["version"] == 1
    assert response.json()["status"] == "pending"
    async with factory() as session:
        event = await session.scalar(
            select(IngestionEvent).where(IngestionEvent.bucket == scenario.storage.bucket)
        )
        assert event.run_id is not None and not event.dead


async def indexed_job(scenario: Scenario, collection: str) -> tuple[tuple[UUID, str], UUID]:
    """Record a completed generation for reconciliation without running TEI."""
    state, storage = scenario.app.state, scenario.storage
    factory = state.session_factory
    settings = state.settings.model_copy(update={"qdrant_collection": collection})
    (await scenario.client.post(path, files=files)).raise_for_status()

    async def consume(message: Message) -> None:
        await process(factory, storage, settings, message)

    assert await publish_batch(factory, storage.bucket, consume) == 1
    async with factory.begin() as db:
        job = (await db.scalars(select(VectorJob).where(VectorJob.bucket == storage.bucket))).one()
        key, original = (job.version_id, job.collection), job.run_id
        job.available_at = None
        version = await db.get(DocumentVersion, job.version_id)
        assert version and version.chunk_count > 0
        version.status = VersionStatus.INDEXED
    assert key[1] == collection
    return key, original


async def test_reconcile_requires_confirmed_collection_loss(scenario: Scenario) -> None:
    import httpx

    state, storage = scenario.app.state, scenario.storage
    factory = state.session_factory
    key, original = await indexed_job(scenario, state.settings.qdrant_collection)
    exists = True

    def respond(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/points/scroll"):
            return httpx.Response(200, json={"result": {"points": []}})
        if request.url.path.endswith("/exists"):
            return httpx.Response(200, json={"result": {"exists": exists}})
        assert request.url.path.endswith("/points/count")
        return httpx.Response(404)

    async with httpx.AsyncClient(
        base_url="http://test", transport=httpx.MockTransport(respond)
    ) as http:
        store = Qdrant(http, key[1])
        with pytest.raises(httpx.HTTPStatusError):
            await reconcile(state.engine, storage.bucket, store)
        async with factory() as db:
            version = await db.get(DocumentVersion, key[0])
            job = await db.get(VectorJob, key)
            assert version and version.status == VersionStatus.INDEXED
            assert job and job.run_id == original and job.available_at is None

        exists = False
        assert await reconcile(state.engine, storage.bucket, store) == (0, 1)
        async with factory() as db:
            version = await db.get(DocumentVersion, key[0])
            job = await db.get(VectorJob, key)
            assert version and version.status == VersionStatus.CHUNKED
            assert job and job.run_id != original and job.available_at is not None


@pytest.mark.parametrize("replaced", [False, True], ids=["missing-points", "newer-run"])
async def test_retired_collection_outage_does_not_block_repair(
    scenario: Scenario, replaced: bool
) -> None:
    import httpx
    from prometheus_client import REGISTRY

    state, storage = scenario.app.state, scenario.storage
    old, active = storage.bucket, storage.bucket + "-new"
    key, original = await indexed_job(scenario, active)
    replacement = uuid4()
    async with state.session_factory.begin() as db:
        db.add_all(
            [
                VectorCollection(collection=c, model=state.settings.model_version)
                for c in (old, active)
            ]
        )

    def errors() -> float:
        return (
            REGISTRY.get_sample_value(
                "docwatcher_vector_reconcile_errors_total", {"stage": "sweep", "target": "retired"}
            )
            or 0
        )

    paths = []

    async def respond(request: httpx.Request) -> httpx.Response:
        route = request.url.path
        paths.append(route)
        if route == f"/collections/{old}/points/scroll":
            return httpx.Response(503)
        if route.endswith("/points/scroll"):
            return httpx.Response(200, json={"result": {"points": []}})
        assert route == f"/collections/{active}/points/count"
        if replaced:
            # A different worker completed while the count request was in flight.
            async with state.session_factory.begin() as db:
                current = await db.get(VectorJob, key)
                assert current
                current.run_id = replacement
        return httpx.Response(200, json={"result": {"count": 0}})

    before = errors()
    async with httpx.AsyncClient(
        base_url="http://test", transport=httpx.MockTransport(respond)
    ) as http:
        assert await reconcile(state.engine, storage.bucket, Qdrant(http, active)) == (
            0,
            0 if replaced else 1,
        )
    assert errors() == before + 1
    assert f"/collections/{active}/points/scroll" in paths
    async with state.session_factory() as db:
        job = await db.get(VectorJob, key)
        version = await db.get(DocumentVersion, key[0])
        assert job and version
        if replaced:
            assert version.status == VersionStatus.INDEXED
            assert job.run_id == replacement and job.available_at is None
        else:
            assert version.status == VersionStatus.CHUNKED
            assert job.run_id != original and job.available_at is not None


async def test_vector_job_recovery_and_concurrent_delete(scenario: Scenario) -> None:
    import httpx

    from docwatcher.indexing.worker import run_once

    state = scenario.app.state
    factory, storage = state.session_factory, scenario.storage
    state.settings = state.settings.model_copy(update={"qdrant_collection": storage.bucket})
    response = await scenario.client.post(path, files=files)
    url = f"{path}/{response.json()['document_id']}"
    assert (await scenario.client.post(url + "/reindex")).status_code == 409

    async def consume(message: Message) -> None:
        await process(factory, storage, state.settings, message)

    await publish_batch(factory, storage.bucket, consume)
    assert (
        await scenario.client.post(url + "/reindex", headers=scenario.other_headers)
    ).status_code == 404
    assert (
        await scenario.client.post(url + "/reindex", headers=scenario.peer_headers)
    ).status_code == 404
    assert (await scenario.client.post(url + "/reindex")).status_code == 202

    class Model:
        version = state.settings.model_version

        async def encode(self, texts: list[str]) -> list[list[float]]:
            return [[1.0] * 384 for _ in texts]

    started, resume = asyncio.Event(), asyncio.Event()
    calls = []
    deny_cleanup = False

    async def respond(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        if deny_cleanup:
            assert request.url.path.endswith("/points/delete")
            return httpx.Response(403)
        if len(calls) == 1:
            return httpx.Response(503)
        if request.method == "GET":
            return httpx.Response(
                200,
                json={
                    "result": {
                        "config": {"params": {"vectors": {"size": 384, "distance": "Cosine"}}}
                    }
                },
            )
        if request.method == "PUT" and request.url.path.endswith("/points"):
            started.set()
            await resume.wait()
        return httpx.Response(200, json={"result": {"status": "completed"}})

    async with httpx.AsyncClient(
        base_url="http://test", transport=httpx.MockTransport(respond)
    ) as client:
        args = (
            state.engine,
            storage.bucket,
            Embeddings(Model(), 8),
            Qdrant(client, state.settings.qdrant_collection),
        )
        assert await run_once(*args)
        version = (await scenario.client.get(url)).json()["versions"][0]
        assert version["status"] == "chunked" and version["error_code"] == "indexing_unavailable"
        async with factory.begin() as session:
            await session.execute(
                update(VectorJob)
                .where(VectorJob.bucket == storage.bucket)
                .values(available_at=func.now())
            )
        task = asyncio.create_task(run_once(*args))
        try:
            await asyncio.wait_for(started.wait(), 5)
            assert not await run_once(*args)
            assert (await scenario.client.post(url + "/reindex")).status_code == 409
            assert (await scenario.client.delete(url)).status_code == 204
        finally:
            resume.set()
            await task
        deny_cleanup = True
        assert await run_once(*args)
        async with factory.begin() as session:
            job = await session.scalar(select(VectorJob).where(VectorJob.bucket == storage.bucket))
            assert job and job.cleanup and job.attempt == 1 and job.available_at is not None
            await session.execute(
                update(VectorJob)
                .where(VectorJob.bucket == storage.bucket)
                .values(available_at=func.now())
            )
        deny_cleanup = False
        assert await run_once(*args)
        assert calls[-1].endswith("/points/delete")
        assert not await run_once(*args)


@pytest.fixture
async def vector_document(scenario: Scenario) -> AsyncIterator[tuple[str, Embeddings, Qdrant]]:
    state = scenario.app.state
    config: Settings = state.settings
    bucket = scenario.storage.bucket
    state.settings = config.model_copy(update={"qdrant_collection": bucket})
    response = await scenario.client.post(path, files=files)
    url = f"{path}/{response.json()['document_id']}"

    async def consume(message: Message) -> None:
        await process(state.session_factory, scenario.storage, state.settings, message)

    await publish_batch(state.session_factory, bucket, consume)
    async with (
        AsyncClient(
            base_url=str(config.embedding_url), trust_env=False, timeout=config.embedding_timeout
        ) as tei,
        AsyncClient(
            base_url=str(config.qdrant_url), trust_env=False, timeout=config.qdrant_timeout
        ) as db,
    ):
        embed = Embeddings(TEI(tei, config.embedding_model, config.embedding_revision), 8)
        try:
            yield url, embed, Qdrant(db, bucket)
        finally:
            targets = (bucket, bucket + "-new")
            for target in targets:
                response = await db.delete(f"/collections/{target}")
                assert response.status_code in {200, 404}


@pytest.mark.skipif(os.getenv("RUN_VECTOR_TESTS") != "1", reason="Requires vectors profile")
@pytest.mark.parametrize("during_write", [False, True])
async def test_vector_lost_connection_during_delete(
    scenario: Scenario,
    vector_document: tuple[str, Embeddings, Qdrant],
    monkeypatch: pytest.MonkeyPatch,
    during_write: bool,
) -> None:
    url, embed, store = vector_document
    engine = scenario.app.state.engine
    bucket = scenario.storage.bucket
    start = worker._start
    connections: list[AsyncConnection] = []

    async def capture(
        conn: AsyncConnection, version_id: UUID, collection: str, bucket: str
    ) -> VectorJob | None:
        connections.append(conn)
        return await start(conn, version_id, collection, bucket)

    async def lose_lock() -> None:
        await connections[0].invalidate()
        assert (await scenario.client.delete(url)).status_code == 204
        # A second worker has already cleaned the original destination.
        assert await worker.run_once(engine, bucket, embed, store.target(bucket + "-new"))

    encode, upsert = embed.encode, store.upsert
    written = []

    async def slow_encode(texts: list[str]) -> list[list[float]]:
        if not during_write:
            await lose_lock()
        return await encode(texts)

    async def slow_write(
        job: VectorJob, chunks: list[DocumentChunk], vectors: list[list[float]], model: str
    ) -> None:
        written.append(job.run_id)
        if during_write:
            await lose_lock()
        await upsert(job, chunks, vectors, model)

    monkeypatch.setattr(worker, "_start", capture)
    monkeypatch.setattr(embed, "encode", slow_encode)
    monkeypatch.setattr(store, "upsert", slow_write)
    assert await worker.run_once(engine, bucket, embed, store)
    assert bool(written) == during_write
    assert not [point async for page in store.pages(bucket) for point in page]
    assert not await worker.run_once(engine, bucket, embed, store)


@pytest.mark.skipif(os.getenv("RUN_VECTOR_TESTS") != "1", reason="Requires vectors profile")
async def test_vector_repair_and_collection_switch(
    scenario: Scenario,
    vector_document: tuple[str, Embeddings, Qdrant],
) -> None:
    url, embed, store = vector_document
    state = scenario.app.state
    bucket = scenario.storage.bucket

    async def points(target: Qdrant) -> list[dict[str, Any]]:
        return [point async for page in target.pages(bucket) for point in page]

    assert await worker.run_once(state.engine, bucket, embed, store)
    (first,) = await points(store)
    assert await reconcile(state.engine, bucket, store) == (0, 0)
    await store.delete({"must": [match("bucket", bucket)]})
    assert await reconcile(state.engine, bucket, store) == (0, 1)
    assert await worker.run_once(state.engine, bucket, embed, store)
    (repaired,) = await points(store)
    assert first["id"] == repaired["id"]
    assert first["payload"]["run_id"] != repaired["payload"]["run_id"]

    # Simulate the old worker exiting after marking this version EMBEDDING.
    assert (await scenario.client.post(url + "/reindex")).status_code == 202
    async with state.engine.connect() as conn:
        assert await worker._start(
            conn, UUID(first["payload"]["version_id"]), store.collection, bucket
        )
    new = store.target(bucket + "-new")
    state.settings = state.settings.model_copy(update={"qdrant_collection": new.collection})
    assert (await scenario.client.post(url + "/reindex")).status_code == 202
    assert await worker.run_once(state.engine, bucket, embed, new)
    assert len(await points(new)) == len(await points(store)) == 1
    assert await worker.run_once(state.engine, bucket, embed, new)
    assert not await points(store)
    assert len(await points(new)) == 1

    # A delayed write to the retired collection must be swept even after a crash.
    response = await store.client.put(
        f"{store.path}/points?wait=true",
        json={
            "points": [
                {**first, "vector": [1.0] * 384, "payload": {**first["payload"], "bucket": bucket}}
            ]
        },
    )
    response.raise_for_status()
    assert await reconcile(state.engine, bucket, new) == (1, 0)
    assert not await points(store)
    assert len(await points(new)) == 1


@pytest.mark.skipif(os.getenv("RUN_VECTOR_TESTS") != "1", reason="Requires vectors profile")
async def test_vector_rag_permissions_and_deletion(
    scenario: Scenario,
    vector_document: tuple[str, Embeddings, Qdrant],
) -> None:
    import json

    import httpx

    from docwatcher.infrastructure.llama_cpp import LlamaCpp
    from docwatcher.rag.generation import Generator

    url, embed, store = vector_document
    state = scenario.app.state
    state.retriever.store = store
    client = scenario.client
    bucket = scenario.storage.bucket
    assert await worker.run_once(state.engine, bucket, embed, store)
    search = "/api/v1/search"
    chat = "/api/v1/chat/completions"
    history = "/api/v1/chat/history"
    query = {"query": "hello", "min_score": -1, "format": "txt"}
    question = {"question": "hello", "min_score": -1}
    delete_during_generation = False
    calls = []

    async def llama(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/apply-template":
            return httpx.Response(404)
        if request.url.path == "/tokenize":
            return httpx.Response(200, json={"tokens": [1, 2, 3]})
        calls.append(request)
        assert request.url.path == "/v1/chat/completions"
        assert "hello" in json.loads(request.content)["messages"][1]["content"]
        if delete_during_generation:
            assert (await client.delete(url)).status_code == 204
        content = json.dumps(
            {"has_conflict": False, "claims": [{"text": "Greeting", "source": 1, "quote": "hello"}]}
        )
        return httpx.Response(
            200, json={"choices": [{"finish_reason": "stop", "message": {"content": content}}]}
        )

    async with AsyncClient(base_url="http://llama", transport=httpx.MockTransport(llama)) as llm:
        state.generator = Generator(LlamaCpp(llm, state.settings), state.settings)
        response = await client.post(search, json=query)
        assert response.status_code == 200, response.text
        (passage,) = response.json()
        assert passage["content"] == "hello"
        assert (await client.get(passage["download_url"])).content == b"hello"
        assert (await client.post(search, json={**query, "format": "pdf"})).json() == []
        assert (await client.post(search, json={**query, "document_id": str(uuid4())})).json() == []
        assert (
            await client.post(search, json=query, headers={"X-User-ID": str(uuid4())})
        ).status_code == 403
        response = await client.post(chat, json=question)
        assert response.status_code == 200, response.text
        answer = response.json()
        assert answer["answer"] == "Greeting [1]"
        assert answer["sources"][0]["quote"] == "hello"
        assert answer["sources"][0]["chunk_id"] == passage["chunk_id"]
        assert (await client.get(history)).json()[0]["response"] == answer
        for headers in [scenario.peer_headers, scenario.other_headers]:
            assert (await client.get(history, headers=headers)).json() == []
            assert (await client.post(search, json=query, headers=headers)).json() == []
            no_data = await client.post(chat, json=question, headers=headers)
            assert no_data.json()["insufficient_context"] and no_data.json()["sources"] == []
        assert len(calls) == 1
        assert (await client.post(url + "/reindex")).status_code == 202
        assert (await client.post(search, json=query)).json() == []
        assert await worker.run_once(state.engine, bucket, embed, store)
        delete_during_generation = True
        response = await client.post(chat, json=question)
        assert response.status_code == 409, response.text
        assert (await client.get(history)).json() == []
        assert (await client.post(search, json=query)).json() == []


@pytest.mark.parametrize("route,field", [("search", "query"), ("chat/completions", "question")])
async def test_rag_nul_rejected(scenario: Scenario, route: str, field: str) -> None:
    response = await scenario.client.post("/api/v1/" + route, json={field: "abc\0def"})
    assert response.status_code == 422
    assert (await scenario.client.get("/api/v1/chat/history")).json() == []


@pytest.mark.skipif(os.getenv("RUN_VECTOR_TESTS") != "1", reason="Requires vectors profile")
@pytest.mark.parametrize("change", ["version", "reindex"])
async def test_vector_chat_waits_for_document_writer(
    scenario: Scenario,
    vector_document: tuple[str, Embeddings, Qdrant],
    change: str,
) -> None:
    from docwatcher.dto.rag import GeneratedAnswer, Neighbors
    from docwatcher.dto.search import Passage
    from docwatcher.rag.citations import validate_answer

    url, embed, store = vector_document
    state = scenario.app.state
    state.retriever.store = store
    client = scenario.client
    bucket = scenario.storage.bucket
    assert await worker.run_once(state.engine, bucket, embed, store)
    started, resume = asyncio.Event(), asyncio.Event()

    class SlowModel:
        async def generate(
            self,
            question: str,
            passages: list[Passage],
            *,
            prepared: list[Passage] | None = None,
            summarize: bool = False,
            extractive: bool = False,
            adjacent: Neighbors | None = None,
            timings: dict[str, float] | None = None,
        ) -> GeneratedAnswer:
            started.set()
            await resume.wait()
            raw = '{"has_conflict":false,"claims":[{"text":"Greeting","source":1,"quote":"hello"}]}'
            return GeneratedAnswer(validate_answer(raw, passages), passages)

    state.generator = SlowModel()
    task = asyncio.create_task(
        client.post("/api/v1/chat/completions", json={"question": "hello", "min_score": -1})
    )
    try:
        await asyncio.wait_for(started.wait(), 30)
        async with state.session_factory.begin() as session:
            repo = DocumentRepository(
                session, UUID(client.headers["X-Tenant-ID"]), UUID(client.headers["X-User-ID"])
            )
            doc = await repo.get(UUID(url.rsplit("/", 1)[1]), lock=True)
            if change == "version":
                await repo.save(
                    DocumentVersion(
                        tenant_id=repo.tenant,
                        document_id=doc.id,
                        version=2,
                        filename="new.txt",
                        object_key=str(uuid4()),
                        size_bytes=3,
                        content_hash="new",
                    )
                )
            else:
                await ProcessingService(repo, bucket, state.settings).reindex(doc.id)
            await session.flush()
            resume.set()
            # pg_stat_activity can cache the backend list before chat connects.
            # Poll live lock requests from the writer itself, without a third connection.
            async with asyncio.timeout(10):
                while not await session.scalar(
                    text(
                        "SELECT EXISTS (SELECT 1 FROM pg_locks WHERE NOT granted "
                        "AND pg_backend_pid() = ANY(pg_blocking_pids(pid)))"
                    )
                ):
                    if task.done():
                        pytest.fail(
                            f"Chat finished before writer commit: {task.result().status_code}"
                        )
                    await asyncio.sleep(0.02)
        response = await asyncio.wait_for(task, 10)
        assert response.status_code == 409 and response.json()["code"] == "context_changed"
        assert (await client.get("/api/v1/chat/history")).json() == []
    finally:
        resume.set()
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def test_background_deletion_retry(
    scenario: Scenario, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, storage = scenario.client, scenario.storage
    factory = scenario.app.state.session_factory
    cleanup = DocumentCleanup(UnitOfWork(factory))
    created = await client.post(path, files=files)
    doc_id = UUID(created.raise_for_status().json()["document_id"])

    async def due() -> None:
        async with factory.begin() as session:
            await session.execute(
                update(Document)
                .where(Document.id == doc_id)
                .values(delete_retry_at=func.now() - timedelta(seconds=1))
            )

    with monkeypatch.context() as patch:
        patch.setattr(storage, "remove", fail)
        assert (await client.delete(f"{path}/{doc_id}")).status_code == 503
        await due()
        assert await cleanup.recover_deletions(storage) == 0
    assert await cleanup.recover_deletions(storage) == 0
    assert len(scenario.object_keys()) == 1
    await due()
    with monkeypatch.context() as patch:
        patch.setattr(storage, "bucket", f"other-{uuid4().hex}")
        assert await cleanup.recover_deletions(storage) == 0
    attempts = await asyncio.gather(
        cleanup.recover_deletions(storage), cleanup.recover_deletions(storage)
    )
    assert sum(attempts) == 1
    assert not scenario.object_keys()
    async with factory() as db:
        assert await db.get(Document, doc_id) is None


async def test_docx_preview_offsets_and_access(scenario: Scenario) -> None:
    from io import BytesIO
    from zipfile import ZipFile

    state, storage, client = scenario.app.state, scenario.storage, scenario.client
    data = BytesIO()
    text = "Срок ежегодного отпуска. " * 1350 + "Конец."
    with ZipFile(data, "w") as archive:
        archive.writestr("[Content_Types].xml", "<Types/>")
        archive.writestr(
            "word/document.xml",
            '<w:document xmlns:w="urn:word"><w:body>'
            f"<w:p><w:r><w:t>{text}</w:t></w:r></w:p></w:body></w:document>",
        )
    upload = await client.post(path, files={"file": ("sample.docx", data.getvalue())})
    doc_id = upload.raise_for_status().json()["document_id"]
    preview = f"{path}/{doc_id}/versions/1/preview"
    assert (await client.get(preview)).status_code == 409

    async def consume(message: Message) -> None:
        await process(state.session_factory, storage, state.settings, message)

    assert await publish_batch(state.session_factory, storage.bucket, consume) == 1
    for headers in (scenario.other_headers, scenario.peer_headers):
        assert (await client.get(preview, headers=headers)).status_code == 404
    first = (await client.get(preview)).raise_for_status().json()
    assert first["next_offset"] == 32000
    second = (
        (await client.get(preview, params={"offset": first["next_offset"]}))
        .raise_for_status()
        .json()
    )
    assert second["next_offset"] is None
    assert (first["text"] + second["text"]).rstrip() == text


async def test_organization_upload(scenario: Scenario) -> None:
    client = scenario.client
    files = {"file": ("team.txt", b"team")}
    response = await client.post(path, files=files, data={"organization_read": "true"})
    doc = f"{path}/{response.raise_for_status().json()['document_id']}"
    assert (await client.get(doc, headers=scenario.peer_headers)).json()["organization_read"]
    assert (await client.get(doc, headers=scenario.other_headers)).status_code == 404
    (await client.post(doc + "/versions", files=files)).raise_for_status()
    assert (
        await client.get(doc + "/versions/2/download", headers=scenario.peer_headers)
    ).content == b"team"
    assert (await client.delete(doc, headers=scenario.peer_headers)).status_code == 404
