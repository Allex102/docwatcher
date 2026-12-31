from datetime import datetime
from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import BaseModel, Field, StrictBool, StringConstraints, model_validator

from docwatcher.access.dto import Recipient

from .auth import Input


class GroupName(Input):
    name: Annotated[
        str,
        StringConstraints(
            strip_whitespace=True, min_length=1, max_length=100, pattern=r"^[^\x00-\x1f]+$"
        ),
    ]


class GroupInfo(BaseModel):
    id: UUID
    name: str
    created_at: datetime


class GrantInfo(BaseModel):
    kind: Recipient
    recipient_id: UUID
    permission: Literal["read"] = "read"
    created_at: datetime
    label: str


class RecipientOption(BaseModel):
    id: UUID
    label: str


class RecipientSearch(Input):
    kind: Recipient
    query: str = Field(default="", max_length=254, pattern=r"^[^\x00]*$")
    for_group: StrictBool = False


class AccessChange(Input):
    document_ids: list[UUID] = Field(min_length=1, max_length=500)
    kind: Literal["organization", "user", "group"]
    recipient_id: UUID | None = None
    enabled: StrictBool

    @model_validator(mode="after")
    def check_target(self) -> Self:
        if len(set(self.document_ids)) != len(self.document_ids):
            raise ValueError("Duplicate document")
        if (self.kind == "organization") != (self.recipient_id is None):
            raise ValueError("Specify a recipient only for a user or group")
        return self
