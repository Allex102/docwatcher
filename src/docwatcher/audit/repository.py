from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from sqlalchemy import select

from docwatcher.infrastructure.repository import Repository
from docwatcher.models import AuditEvent, Membership


@dataclass(frozen=True, slots=True)
class Event:
    id: UUID
    created_at: datetime
    actor_id: UUID | None
    target_id: UUID | None
    resource_id: UUID | None
    action: str


class AuditRepository(Repository):
    def record(
        self,
        tenant: UUID,
        actor: UUID | None,
        action: str,
        target: UUID | None = None,
        *,
        resource: UUID | None = None,
    ) -> None:
        self.db.add(
            AuditEvent(
                tenant_id=tenant,
                actor_id=actor,
                action=action,
                target_id=target,
                resource_id=resource,
            )
        )

    def by(
        self,
        member: Membership,
        action: str,
        target: UUID | None = None,
        *,
        resource: UUID | None = None,
    ) -> None:
        self.record(member.tenant_id, member.user_id, action, target, resource=resource)

    async def events(self, tenant: UUID, limit: int, offset: int) -> list[Event]:
        rows = await self.db.scalars(
            select(AuditEvent)
            .where(AuditEvent.tenant_id == tenant)
            .order_by(AuditEvent.created_at.desc(), AuditEvent.id)
            .limit(limit)
            .offset(offset)
        )
        return [
            Event(e.id, e.created_at, e.actor_id, e.target_id, e.resource_id, e.action)
            for e in rows
        ]
