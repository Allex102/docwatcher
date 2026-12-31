from datetime import datetime
from typing import Self, TypedDict
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StrictBool, model_validator

from docwatcher.documents.enums import VersionStatus


class Version(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    document_id: UUID
    version: int
    filename: str
    size_bytes: int
    content_hash: str
    status: VersionStatus
    chunk_count: int
    error_code: str | None
    created_at: datetime


class Summary(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    owner_id: UUID
    title: str
    created_at: datetime
    latest_version: Version | None
    favorite: bool
    organization_read: bool
    folder_id: UUID | None


class Details(Summary):
    versions: list[Version]


class ReindexResult(TypedDict):
    queued: int


class FolderName(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    name: str = Field(min_length=1, max_length=100, pattern=r"^[^\x00-\x1f]+$")


class Folder(FolderName):
    id: UUID


class PreferenceChange(BaseModel):
    model_config = ConfigDict(extra="forbid")
    favorite: StrictBool | None = None
    folder_id: UUID | None = None

    @model_validator(mode="after")
    def require_change(self) -> Self:
        if not self.model_fields_set or (
            "favorite" in self.model_fields_set and self.favorite is None
        ):
            raise ValueError("Specify a folder or favorite flag")
        return self


class TextPreview(BaseModel):
    text: str
    next_offset: int | None
