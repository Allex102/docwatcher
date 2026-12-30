from typing import Annotated

from fastapi import Depends, Request

from docwatcher.health.repository import HealthRepository
from docwatcher.health.use_cases import CheckReadiness


def check_readiness(request: Request) -> CheckReadiness:
    state = request.app.state
    return CheckReadiness(HealthRepository(state.engine), getattr(state, "storage", None))


Readiness = Annotated[CheckReadiness, Depends(check_readiness)]
