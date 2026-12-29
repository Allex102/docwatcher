from docwatcher.dto.documents import DocumentDetails, DocumentSummary, VersionData
from docwatcher.models import Document, DocumentVersion


def version_data(version: DocumentVersion) -> VersionData:
    return VersionData(
        document_id=version.document_id,
        version=version.version,
        filename=version.filename,
        size_bytes=version.size_bytes,
        content_hash=version.content_hash,
        status=version.status,
        chunk_count=version.chunk_count,
        error_code=version.error_code,
        created_at=version.created_at,
    )


def summary(doc: Document) -> DocumentSummary:
    return DocumentSummary(doc.id, doc.owner_id, doc.title, doc.created_at)


def details(doc: Document, versions: list[DocumentVersion]) -> DocumentDetails:
    return DocumentDetails(
        doc.id, doc.owner_id, doc.title, doc.created_at, [version_data(v) for v in versions]
    )
