from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, StringConstraints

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
