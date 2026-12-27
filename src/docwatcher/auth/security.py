from datetime import UTC, datetime, timedelta
from hashlib import sha256
from typing import Literal
from uuid import UUID, uuid4

from anyio import CapacityLimiter, to_thread
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError
from fastapi import HTTPException
from jose import JWTError, jwt  # type: ignore[import-untyped]
from pydantic import BaseModel, SecretStr

from docwatcher.config import Settings
from docwatcher.models import AuthSession
from docwatcher.schemas.auth import TokenPair

_hasher = PasswordHasher()
_password_slots = CapacityLimiter(2)
_issuer = "docwatcher"
_audience = "docwatcher-api"


async def hash_password(password: SecretStr) -> str:
    return await to_thread.run_sync(
        _hasher.hash, password.get_secret_value(), limiter=_password_slots
    )


async def verify_password(password: SecretStr, stored: str | None) -> bool:
    if not stored or stored == "!":
        # Unknown accounts still incur the same Argon2 work.
        await hash_password(password)
        return False
    try:
        return await to_thread.run_sync(
            _hasher.verify, stored, password.get_secret_value(), limiter=_password_slots
        )
    except (InvalidHashError, VerificationError):
        return False


def digest(value: str) -> str:
    return sha256(value.encode()).hexdigest()


def unauthorized() -> HTTPException:
    return HTTPException(401, headers={"WWW-Authenticate": "Bearer"})


def signing_key(settings: Settings) -> str:
    if settings.jwt_secret_key is None:
        raise HTTPException(503)
    return settings.jwt_secret_key.get_secret_value()


class Claims(BaseModel):
    sub: UUID
    tid: UUID
    sid: UUID
    jti: UUID
    kind: Literal["access", "refresh"]
    iat: int
    exp: int


def decode(token: str, kind: Literal["access", "refresh"], settings: Settings) -> Claims:
    if len(token) > 2048:
        raise unauthorized()
    try:
        payload = jwt.decode(
            token,
            signing_key(settings),
            algorithms=[settings.jwt_algorithm],
            issuer=_issuer,
            audience=_audience,
            options={"require_aud": True},
        )
        claims = Claims.model_validate(payload)
    except (JWTError, ValueError, TypeError, OverflowError) as exc:
        raise unauthorized() from exc
    if claims.kind != kind or not claims.iat <= datetime.now(UTC).timestamp() < claims.exp:
        raise unauthorized()
    return claims


def issue_tokens(session: AuthSession, settings: Settings) -> TokenPair:
    now = datetime.now(UTC)
    access_end = min(
        now + timedelta(minutes=settings.jwt_access_token_expire_minutes), session.expires_at
    )

    def encode(kind: str, end: datetime) -> str:
        return jwt.encode(
            {
                "iss": _issuer,
                "aud": _audience,
                "sub": str(session.user_id),
                "tid": str(session.tenant_id),
                "sid": str(session.id),
                "jti": str(uuid4()),
                "kind": kind,
                "iat": int(now.timestamp()),
                "exp": int(end.timestamp()),
            },
            signing_key(settings),
            algorithm=settings.jwt_algorithm,
        )

    refresh = encode("refresh", session.expires_at)
    session.refresh_digest = digest(refresh)
    return TokenPair(
        access_token=encode("access", access_end),
        refresh_token=refresh,
        expires_in=int(access_end.timestamp()) - int(now.timestamp()),
        tenant_id=session.tenant_id,
        user_id=session.user_id,
    )
