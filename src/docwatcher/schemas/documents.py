from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from docwatcher.models.documents import VersionStatus


class Version(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    document_id: UUID
    version: int
    filename: str
    size_bytes: int
    content_hash: str
    status: VersionStatus
    created_at: datetime


class Summary(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    title: str
    created_at: datetime


class Details(Summary):
    versions: list[Version]
