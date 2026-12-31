from dataclasses import dataclass
from datetime import datetime
from typing import Literal
from uuid import UUID

Recipient = Literal["user", "group"]


@dataclass(frozen=True, slots=True)
class GroupInfo:
    id: UUID
    name: str
    created_at: datetime


@dataclass(frozen=True, slots=True)
class GrantInfo:
    kind: Recipient
    recipient_id: UUID
    created_at: datetime
    label: str


@dataclass(frozen=True, slots=True)
class RecipientOption:
    id: UUID
    label: str
