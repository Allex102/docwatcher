from typing import BinaryIO

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError
from botocore.session import get_session

from docwatcher.config import S3Settings
from docwatcher.exceptions.base import AppError


class StorageUnavailable(AppError):
    status_code = 503
    code = "storage_unavailable"
    detail = "Document storage unavailable"


class DocumentStorage:
    def __init__(self, config: S3Settings):
        self.bucket = config.bucket
        # SeaweedFS uses explicit credentials, independent of the host AWS profile.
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
                connect_timeout=3,
                read_timeout=30,
                retries={"total_max_attempts": 1},
            ),
        )

    def close(self) -> None:
        self.client.close()

    def _ensure_bucket(self) -> None:
        try:
            self.client.head_bucket(Bucket=self.bucket)
        except ClientError as exc:
            if exc.response["ResponseMetadata"]["HTTPStatusCode"] != 404:
                raise
            try:
                self.client.create_bucket(Bucket=self.bucket)
            except self.client.exceptions.BucketAlreadyOwnedByYou:
                pass  # Another upload created the bucket first.

    def put(self, key: str, stream: BinaryIO, size: int) -> None:
        try:
            self._ensure_bucket()
            self.client.put_object(Bucket=self.bucket, Key=key, Body=stream, ContentLength=size)
        except (BotoCoreError, ClientError, OSError) as exc:
            raise StorageUnavailable from exc

    def remove(self, key: str) -> None:
        try:
            self.client.delete_object(Bucket=self.bucket, Key=key)
        except (BotoCoreError, ClientError, OSError) as exc:
            raise StorageUnavailable from exc
