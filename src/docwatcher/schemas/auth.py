from datetime import datetime
from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import (
    BaseModel,
    ConfigDict,
    EmailStr,
    Field,
    SecretStr,
    StringConstraints,
    model_validator,
)

AssignableRole = Literal["admin", "editor", "viewer"]
Password = Annotated[SecretStr, Field(min_length=12, max_length=128)]


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)


TenantName = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True, min_length=1, max_length=128, pattern=r"^[^\x00-\x1f]+$"
    ),
]


class Register(Input):
    tenant_name: TenantName
    email: EmailStr
    password: Password


class Login(Input):
    tenant_id: UUID
    email: EmailStr
    password: Password


class Refresh(Input):
    refresh_token: SecretStr = Field(min_length=1, max_length=2048)


class Invite(Input):
    email: EmailStr
    role: AssignableRole


class AcceptInvite(Input):
    token: SecretStr = Field(min_length=43, max_length=43)
    password: Password


class ChangeMember(Input):
    role: AssignableRole | None = None
    blocked: bool | None = None

    @model_validator(mode="after")
    def require_change(self) -> Self:
        if self.role is None and self.blocked is None:
            raise ValueError("No changes")
        return self


class TokenPair(BaseModel):
    token_type: Literal["bearer"] = "bearer"
    access_token: str
    refresh_token: str
    expires_in: int
    tenant_id: UUID
    user_id: UUID


class Member(BaseModel):
    user_id: UUID
    email: str
    role: str
    blocked: bool


class Profile(Member):
    session_id: UUID
    tenant_id: UUID
    is_superadmin: bool


class SessionInfo(BaseModel):
    id: UUID
    created_at: datetime
    expires_at: datetime


class InvitationInfo(BaseModel):
    id: UUID
    email: str
    role: AssignableRole
    issuer_id: UUID
    expires_at: datetime


class InvitationToken(BaseModel):
    id: UUID
    token: str
    expires_at: datetime


class Event(BaseModel):
    id: UUID
    created_at: datetime
    actor_id: UUID | None
    target_id: UUID | None
    resource_id: UUID | None
    action: str


class DocumentInfo(BaseModel):
    id: UUID
    owner_id: UUID
    title: str
    created_at: datetime


class ChangeTenant(Input):
    name: TenantName | None = None
    suspended: bool | None = Field(default=None, strict=True)

    @model_validator(mode="after")
    def require_change(self) -> Self:
        if self.name is None and self.suspended is None:
            raise ValueError("No changes")
        return self


class TenantInfo(BaseModel):
    suspended: bool
    id: UUID
    name: str
    created_at: datetime


class TransferDocument(Input):
    previous_owner_id: UUID
    owner_id: UUID
