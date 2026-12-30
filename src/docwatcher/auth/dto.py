from dataclasses import dataclass
from datetime import datetime
from uuid import UUID


@dataclass(frozen=True, slots=True, repr=False)
class Credentials:
    user_id: UUID
    password_hash: str


@dataclass(frozen=True, slots=True, repr=False)
class PendingInvite:
    id: UUID
    tenant_id: UUID
    issuer_id: UUID
    email: str
    role: str
    expires_at: datetime


@dataclass(frozen=True, slots=True, repr=False)
class TokenPair:
    access_token: str
    refresh_token: str
    expires_in: int
    tenant_id: UUID
    user_id: UUID


@dataclass(frozen=True, slots=True)
class Profile:
    user_id: UUID
    email: str
    role: str
    blocked: bool
    session_id: UUID
    tenant_id: UUID
    is_superadmin: bool


@dataclass(frozen=True, slots=True)
class SessionInfo:
    id: UUID
    created_at: datetime
    expires_at: datetime
