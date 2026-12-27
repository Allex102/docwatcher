from typing import Annotated
from urllib.parse import quote
from uuid import UUID

from fastapi import APIRouter, Depends, Path, Query, Response, UploadFile

from docwatcher.dependencies import get_document_service
from docwatcher.documents.enums import ValidationSize
from docwatcher.documents.service import DocumentService
from docwatcher.models import Document, DocumentVersion
from docwatcher.schemas import Details, Summary, Version

router = APIRouter(
    prefix="/api/v1/documents", tags=["documents"], max_body_size=ValidationSize.MAX_BODY_SIZE
)

Service = Annotated[DocumentService, Depends(get_document_service)]


@router.post(
    "",
    status_code=201,
    response_model=Version,
    description="Создаёт документ и его первую версию из PDF, DOCX или TXT размером до 20 МиБ.",
    summary="Загрузить документ",
)
async def upload(file: UploadFile, service: Service) -> DocumentVersion:
    return await service.upload(file.filename or "", file.file)


@router.post(
    "/{document_id}/versions",
    status_code=201,
    response_model=Version,
    description="Сохраняет новый оригинал и присваивает ему следующий номер версии.",
    summary="Загрузить новую версию",
)
async def add_version(document_id: UUID, file: UploadFile, service: Service) -> DocumentVersion:
    return await service.upload(file.filename or "", file.file, document_id)


@router.get(
    "",
    response_model=list[Summary],
    summary="Получить список документов",
    description="Возвращает свои и доступные для чтения документы от новых к старым.",
)
async def documents(
    service: Service,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> list[Document]:
    return await service.list_documents(limit, offset)


@router.get(
    "/{document_id}",
    summary="Получить информацию о документе",
    description="Возвращает документ и его версии, начиная с последней.",
)
async def details(document_id: UUID, service: Service) -> Details:
    doc, versions = await service.details(document_id)
    return Details(
        id=doc.id,
        owner_id=doc.owner_id,
        title=doc.title,
        created_at=doc.created_at,
        versions=[Version.model_validate(v) for v in versions],
    )


@router.get(
    "/{document_id}/versions/{version}/download",
    response_class=Response,
    responses={200: {"content": {"application/octet-stream": {}}}},
    description="Проверяет размер и SHA-256 файла перед выдачей.",
    summary="Скачать оригинал версии",
)
async def download(
    document_id: UUID, version: Annotated[int, Path(ge=1, le=2147483647)], service: Service
) -> Response:
    name, data = await service.download(document_id, version)
    return Response(
        data,
        media_type="application/octet-stream",
        headers={
            "Content-Disposition": f"attachment; filename*=UTF-8''{quote(name, safe='')}",
            "Cache-Control": "private, no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.delete(
    "/{document_id}",
    status_code=204,
    description="Скрывает документ и удаляет оригиналы всех версий. После ошибки 503 повторите запрос.",
    summary="Удалить документ",
)
async def delete_document(document_id: UUID, service: Service) -> None:
    await service.delete(document_id)


@router.post(
    "/{document_id}/versions/{version}/reprocess",
    status_code=202,
    response_model=Version,
    responses={409: {"description": "Версия уже обрабатывается или ожидает отправки в DLQ"}},
    summary="Повторно обработать сохранённую версию",
)
async def reprocess(
    document_id: UUID, version: Annotated[int, Path(ge=1, le=2147483647)], service: Service
) -> DocumentVersion:
    return await service.reprocess(document_id, version)


@router.post(
    "/{document_id}/reindex",
    status_code=202,
    summary="Поставить в очередь индексацию сохранённых фрагментов документа",
    responses={409: {"description": "Нет готовых фрагментов или обработка ещё не завершена"}},
)
async def reindex(document_id: UUID, service: Service) -> dict[str, int]:
    return {"queued": await service.reindex(document_id)}
