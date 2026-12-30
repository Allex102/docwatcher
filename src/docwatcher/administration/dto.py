from dataclasses import dataclass, field
from datetime import datetime
from uuid import UUID


@dataclass(frozen=True, slots=True)
class Member:
    user_id: UUID
    role: str
    blocked: bool
    email: str


@dataclass(frozen=True, slots=True)
class InvitationInfo:
    id: UUID
    email: str
    role: str
    issuer_id: UUID
    expires_at: datetime


@dataclass(frozen=True, slots=True)
class InvitationToken:
    id: UUID
    token: str = field(repr=False)
    expires_at: datetime


@dataclass(frozen=True, slots=True)
class DocumentInfo:
    id: UUID
    owner_id: UUID
    title: str
    created_at: datetime


@dataclass(frozen=True, slots=True)
class TenantInfo:
    id: UUID
    name: str
    suspended: bool
    created_at: datetime
