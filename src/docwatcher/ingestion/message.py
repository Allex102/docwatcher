from uuid import UUID

from pydantic import BaseModel, PositiveInt


class Message(BaseModel):
    version_id: UUID
    attempt: PositiveInt
    run_id: UUID | None = None
    error_code: str | None = None
