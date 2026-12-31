import asyncio
import json
import logging
from collections.abc import AsyncGenerator
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Request
from fastapi.responses import StreamingResponse

from docwatcher.dependencies import get_rag_service
from docwatcher.exceptions import AppError
from docwatcher.llm.progress import listener
from docwatcher.observability import metrics, tracing
from docwatcher.rag.use_cases import RAGUseCases
from docwatcher.schemas import Answer, HistoryItem, Passage, Question, Search, rag_mappers
from docwatcher.schemas.rag import ChatError, ChatProgress, ChatResult

from .pagination import Limit, Offset

router = APIRouter(prefix="/api/v1", tags=["rag"], max_body_size=32768)

Service = Annotated[RAGUseCases, Depends(get_rag_service)]


@router.post("/search", summary="Поиск по доступным документам")
async def search(request: Search, service: Service, http: Request) -> list[Passage]:
    with tracing.operation(http, "search", request.mode, request.rerank):
        return [rag_mappers.passage(item) for item in await service.search(request)]


async def _events(request: Question, service: Service, http: Request) -> AsyncGenerator[str]:
    queue: asyncio.Queue[ChatProgress | ChatResult | ChatError] = asyncio.Queue(maxsize=16)

    def progress(stage: str, count: int) -> None:
        if not queue.full():
            queue.put_nowait(ChatProgress(stage=stage, count=count))

    async def produce() -> None:
        token = listener.set(progress)
        try:
            with tracing.operation(http, "chat", request.mode, request.rerank, request.agentic):
                result = await service.run(request, save_history=True)
                metrics.observe_answer(request, result.answer)
                response = rag_mappers.answer(result.answer)
            if result.turn_id is None:
                raise RuntimeError("Missing chat turn")
            await queue.put(ChatResult(turn_id=result.turn_id, response=response))
        except Exception as exc:  # noqa: BLE001 - response headers have already been sent
            error = exc if isinstance(exc, AppError) else AppError()
            logging.getLogger("docwatcher.requests.rag").warning(
                json.dumps(
                    {
                        "event": "stream_failed",
                        "request_id": http.state.request_id,
                        "error_type": type(exc).__name__,
                        "status": error.status_code,
                    }
                )
            )
            await queue.put(
                ChatError(
                    status=error.status_code,
                    code=error.code,
                    request_id=http.state.request_id,
                )
            )
        finally:
            listener.reset(token)

    task = asyncio.create_task(produce())
    try:
        while True:
            event = await queue.get()
            yield event.model_dump_json() + "\n"
            if event.type != "progress":
                break
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


@router.post(
    "/chat/completions",
    summary="Получить ответ с цитатами",
    response_model=Answer,
    responses={200: {"content": {"application/x-ndjson": {}}}},
)
async def complete(
    request: Question, service: Service, http: Request
) -> Answer | StreamingResponse:
    """Accept: application/x-ndjson — этапы progress и финальное событие answer или error."""
    if http.headers.get("accept") == "application/x-ndjson":
        return StreamingResponse(
            _events(request, service, http),
            media_type="application/x-ndjson",
            headers={"X-Accel-Buffering": "no"},
        )
    with tracing.operation(http, "chat", request.mode, request.rerank, request.agentic):
        answer = await service.answer(request)
        metrics.observe_answer(request, answer)
        return rag_mappers.answer(answer)


@router.get("/chat/history", summary="Посмотреть свои вопросы и ответы")
async def history(service: Service, limit: Limit = 20, offset: Offset = 0) -> list[HistoryItem]:
    return [rag_mappers.history(item) for item in await service.history(limit, offset)]


@router.get("/chat/history/{turn_id}", summary="Восстановить последние 20 сообщений диалога")
async def conversation(turn_id: UUID, service: Service) -> list[HistoryItem]:
    return [rag_mappers.history(item) for item in await service.conversation(turn_id)]
