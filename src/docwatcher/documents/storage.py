from hashlib import sha256
from typing import BinaryIO

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError
from botocore.session import get_session

from docwatcher.config import S3Settings
from docwatcher.documents.enums import ValidationSize
from docwatcher.exceptions.base import StorageUnavailable


class DocumentStorage:
    def __init__(self, config: S3Settings):
        self.bucket = config.bucket

        session = get_session({"profile": (None, None, None, None)})
        self.client = boto3.Session(botocore_session=session).client(
            "s3",
            endpoint_url=str(config.endpoint_url),
            region_name="us-east-1",
            aws_access_key_id=config.access_key.get_secret_value(),
            aws_secret_access_key=config.secret_key.get_secret_value(),
            config=Config(
                signature_version="s3v4",
                s3={"addressing_style": "path"},
                connect_timeout=config.connect_timeout,
                read_timeout=config.read_timeout,
                max_pool_connections=config.max_pool_connections,
                retries={"total_max_attempts": 1},
            ),
        )

    def close(self) -> None:
        self.client.close()

    def bucket_exists(self) -> bool:
        try:
            self.client.head_bucket(Bucket=self.bucket)
        except ClientError as exc:
            if exc.response["ResponseMetadata"]["HTTPStatusCode"] == 404:
                return False
            raise StorageUnavailable from exc
        except (BotoCoreError, OSError) as exc:
            raise StorageUnavailable from exc
        return True

    def _ensure_bucket(self) -> None:
        if not self.bucket_exists():
            try:
                self.client.create_bucket(Bucket=self.bucket)
            except self.client.exceptions.BucketAlreadyOwnedByYou:
                pass

    def put(self, key: str, stream: BinaryIO, size: int) -> None:
        try:
            self._ensure_bucket()
            self.client.put_object(Bucket=self.bucket, Key=key, Body=stream, ContentLength=size)
        except (BotoCoreError, ClientError, OSError) as exc:
            raise StorageUnavailable from exc

    def read(self, key: str, size: int, digest: str) -> bytes:
        if not 0 < size <= ValidationSize.MAX_BYTES:
            raise StorageUnavailable
        try:
            response = self.client.get_object(Bucket=self.bucket, Key=key)
            with response["Body"] as body:
                if response["ContentLength"] != size:
                    raise StorageUnavailable
                data: bytes = body.read(size + 1)
        except (BotoCoreError, ClientError, OSError) as exc:
            raise StorageUnavailable from exc
        if len(data) != size or sha256(data).hexdigest() != digest:
            raise StorageUnavailable
        return data

    def remove(self, key: str) -> None:
        try:
            self.client.delete_object(
                Bucket=self.bucket,
                Key=key,
            )
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") in {
                "NoSuchBucket",
                "NoSuchKey",
            }:
                return

            raise StorageUnavailable from exc

        except (BotoCoreError, OSError) as exc:
            raise StorageUnavailable from exc
