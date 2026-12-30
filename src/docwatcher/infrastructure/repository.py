from dataclasses import dataclass

from sqlalchemy.ext.asyncio import AsyncSession


@dataclass
class Repository:
    db: AsyncSession
