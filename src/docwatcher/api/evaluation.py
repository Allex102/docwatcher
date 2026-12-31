from fastapi import APIRouter

from docwatcher.dependencies.evaluation import Evaluation
from docwatcher.schemas import DatasetName, EvaluationBatch, EvaluationResult

from .pagination import Limit, Offset

router = APIRouter(prefix="/api/v1/evaluation", tags=["evaluation"], max_body_size=131072)


@router.post("/run", status_code=201, summary="Оценить до восьми вопросов по документам")
async def run(request: EvaluationBatch, service: Evaluation) -> EvaluationResult:
    return await service.run(request)


@router.get("/results", summary="Список своих отчётов об оценке RAG")
async def results(
    service: Evaluation, limit: Limit = 20, offset: Offset = 0, dataset: DatasetName | None = None
) -> list[EvaluationResult]:
    return await service.results(limit, offset, dataset)
