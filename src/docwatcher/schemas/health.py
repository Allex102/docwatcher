from typing import Literal, TypedDict


class HealthStatus(TypedDict):
    status: Literal["ok", "ready"]
