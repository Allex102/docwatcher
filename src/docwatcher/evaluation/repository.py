from uuid import UUID

from sqlalchemy import select

from docwatcher.access.predicates import visible_context
from docwatcher.infrastructure.repository import Repository
from docwatcher.models import EvaluationRun, Membership

from .dto import EvaluationResult, Report


def _result(row: EvaluationRun) -> EvaluationResult:
    return EvaluationResult(id=row.id, created_at=row.created_at, **row.report)


class EvaluationRepository(Repository):
    async def save(
        self, actor: Membership, documents: set[UUID], report: Report
    ) -> EvaluationResult:
        row = EvaluationRun(
            tenant_id=actor.tenant_id,
            owner_id=actor.user_id,
            documents=sorted(map(str, documents)),
            report=report.model_dump(mode="json"),
        )
        self.db.add(row)
        await self.db.flush()
        return _result(row)

    async def history(
        self, actor: Membership, limit: int, offset: int, dataset: str | None
    ) -> list[EvaluationResult]:
        statement = select(EvaluationRun).where(
            EvaluationRun.tenant_id == actor.tenant_id,
            EvaluationRun.owner_id == actor.user_id,
            visible_context(actor.tenant_id, actor.user_id, EvaluationRun.documents),
        )
        if dataset is not None:
            statement = statement.where(EvaluationRun.report["dataset"].as_string() == dataset)
        rows = await self.db.scalars(
            statement.order_by(EvaluationRun.created_at.desc(), EvaluationRun.id.desc())
            .limit(limit)
            .offset(offset)
        )
        return [_result(row) for row in rows]
