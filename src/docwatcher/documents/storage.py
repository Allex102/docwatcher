from typing import BinaryIO

from minio import Minio
from minio.error import MinioException, S3Error
from urllib3 import PoolManager, Timeout
from urllib3.exceptions import HTTPError

from docwatcher.config import MinioSettings
from docwatcher.exceptions.base import AppError


class StorageUnavailable(AppError):
    status_code = 503
    code = "storage_unavailable"
    detail = "Document storage unavailable"


class DocumentStorage:
    def __init__(self, config: MinioSettings):
        self.bucket = config.bucket
        self.pool = PoolManager(timeout=Timeout(connect=3, read=30), retries=False)
        self.client = Minio(
            config.endpoint,
            access_key=config.access_key.get_secret_value(),
            secret_key=config.secret_key.get_secret_value(),
            secure=config.secure,
            http_client=self.pool,
        )

    def close(self) -> None:
        self.pool.clear()

    def put(self, key: str, stream: BinaryIO, size: int) -> None:
        try:
            if not self.client.bucket_exists(self.bucket):
                try:
                    self.client.make_bucket(self.bucket)
                except S3Error as exc:
                    if exc.code != "BucketAlreadyOwnedByYou":
                        raise
            self.client.put_object(self.bucket, key, stream, size, num_parallel_uploads=1)
        except (MinioException, HTTPError, OSError) as exc:
            raise StorageUnavailable from exc

    def remove(self, key: str) -> None:
        try:
            self.client.remove_object(self.bucket, key)
        except (MinioException, HTTPError, OSError) as exc:
            raise StorageUnavailable from exc
