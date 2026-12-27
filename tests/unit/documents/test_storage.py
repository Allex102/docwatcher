from collections.abc import Iterator
from contextlib import closing
from io import BytesIO

import pytest
from botocore.stub import Stubber

from docwatcher.config import Settings
from docwatcher.documents.storage import DocumentStorage
from docwatcher.exceptions import BucketNotFound, StorageUnavailable


@pytest.fixture
def storage(monkeypatch: pytest.MonkeyPatch) -> Iterator[DocumentStorage]:
    monkeypatch.setenv("AWS_PROFILE", "nonexistent-host-profile")
    config = Settings(_env_file="env.example")
    assert config.s3
    with closing(DocumentStorage(config.s3)) as store:
        yield store


def test_concurrent_bucket_creation(storage: DocumentStorage) -> None:
    with Stubber(storage.client) as s3:
        s3.add_client_error("head_bucket", "404", http_status_code=404)
        s3.add_client_error("create_bucket", "BucketAlreadyOwnedByYou", http_status_code=409)
        s3.add_response("put_object", {})
        storage.put("doc/key", BytesIO(b"abc"), 3)
        s3.assert_no_pending_responses()


def test_denied_bucket_does_not_trigger_creation(storage: DocumentStorage) -> None:
    with Stubber(storage.client) as s3:
        s3.add_client_error("head_bucket", "AccessDenied", http_status_code=403)
        with pytest.raises(StorageUnavailable) as error:
            storage.put("doc/key", BytesIO(b"abc"), 3)
        assert error.value.__cause__ is not None
        assert "AccessDenied" in str(error.value.__cause__)


def test_failed_delete(storage: DocumentStorage) -> None:
    with Stubber(storage.client) as s3:
        s3.add_client_error("delete_object", "InternalError", http_status_code=500)
        with pytest.raises(StorageUnavailable):
            storage.remove("doc/key")
        s3.assert_no_pending_responses()


def test_remove_missing_key_is_idempotent(storage: DocumentStorage) -> None:
    with Stubber(storage.client) as s3:
        s3.add_client_error("delete_object", "NoSuchKey", http_status_code=404)
        storage.remove("doc/key")
        s3.assert_no_pending_responses()


def test_remove_missing_bucket_fails(storage: DocumentStorage) -> None:
    with Stubber(storage.client) as s3:
        s3.add_client_error("delete_object", "NoSuchBucket", http_status_code=404)
        with pytest.raises(BucketNotFound):
            storage.remove("doc/key")
        s3.assert_no_pending_responses()


def test_s3_client_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("S3_CONNECT_TIMEOUT", "5")
    monkeypatch.setenv("S3_READ_TIMEOUT", "45")
    monkeypatch.setenv("S3_MAX_POOL_CONNECTIONS", "12")
    settings = Settings(_env_file="env.example")
    assert settings.s3
    with closing(DocumentStorage(settings.s3)) as storage:
        expected = {"connect_timeout": 5, "read_timeout": 45, "max_pool_connections": 12}
        for option, value in expected.items():
            assert getattr(storage.client.meta.config, option) == value
