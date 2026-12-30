from typing import Annotated

from fastapi import Depends

from docwatcher.access.use_cases import GrantUseCases, GroupUseCases
from docwatcher.administration.use_cases import AdminUseCases, PlatformUseCases

from .auth import Access


def admin(access: Access) -> AdminUseCases:
    return AdminUseCases(access)


def platform(access: Access) -> PlatformUseCases:
    return PlatformUseCases(access)


def groups(access: Access) -> GroupUseCases:
    return GroupUseCases(access)


def grants(access: Access) -> GrantUseCases:
    return GrantUseCases(access)


Admin = Annotated[AdminUseCases, Depends(admin)]
Platform = Annotated[PlatformUseCases, Depends(platform)]
Groups = Annotated[GroupUseCases, Depends(groups)]
Grants = Annotated[GrantUseCases, Depends(grants)]
