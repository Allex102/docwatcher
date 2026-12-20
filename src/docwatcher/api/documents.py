from datetime import datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Query, Request, UploadFile
from pydantic import BaseModel, ConfigDict

from docwatcher.documents.repository import Forbidden
from docwatcher.documents.service import DocumentService
from docwatcher.models import Document, DocumentVersion

router = APIRouter(prefix="/api/v1/documents", tags=["documents"])


class Version(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    document_id: UUID
    version: int
    filename: str
    size_bytes: int
    content_hash: str
    status: str
    created_at: datetime


class Summary(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    title: str
    created_at: datetime


class Details(Summary):
    versions: list[Version]


async def local_service(
    request: Request, x_tenant_id: Annotated[UUID, Header()], x_user_id: Annotated[UUID, Header()]
) -> DocumentService:
    state = request.app.state
    if state.settings.app_env not in {"development", "testing"}:
        raise Forbidden
    return DocumentService(state.session_factory, state.storage, x_tenant_id, x_user_id)


Service = Annotated[DocumentService, Depends(local_service)]


@router.post("", status_code=201, response_model=Version)
async def upload(file: UploadFile, service: Service) -> DocumentVersion:
    return await service.upload(file.filename or "", file.file)


@router.post("/{document_id}/versions", status_code=201, response_model=Version)
async def add_version(document_id: UUID, file: UploadFile, service: Service) -> DocumentVersion:
    return await service.upload(file.filename or "", file.file, document_id)


@router.get("", response_model=list[Summary])
async def documents(
    service: Service,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> list[Document]:
    return await service.list_documents(limit, offset)


@router.get("/{document_id}")
async def details(document_id: UUID, service: Service) -> Details:
    doc, versions = await service.details(document_id)
    return Details(
        id=doc.id,
        title=doc.title,
        created_at=doc.created_at,
        versions=[Version.model_validate(v) for v in versions],
    )


@router.delete("/{document_id}", status_code=204)
async def delete_document(document_id: UUID, service: Service) -> None:
    await service.delete(document_id)
