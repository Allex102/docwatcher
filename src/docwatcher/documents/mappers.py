from docwatcher.dto.documents import DocumentDetails, DocumentSummary, VersionData
from docwatcher.models import Document, DocumentPreference, DocumentVersion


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


def summary(
    doc: Document, latest: DocumentVersion | None, pref: DocumentPreference | None
) -> DocumentSummary:
    return DocumentSummary(
        doc.id,
        doc.owner_id,
        doc.title,
        doc.created_at,
        version_data(latest) if latest else None,
        bool(pref and pref.favorite),
        doc.organization_read,
        pref.folder_id if pref else None,
    )


def details(
    doc: Document, versions: list[DocumentVersion], pref: DocumentPreference | None
) -> DocumentDetails:
    items = [version_data(v) for v in versions]
    return DocumentDetails(
        doc.id,
        doc.owner_id,
        doc.title,
        doc.created_at,
        items[0] if items else None,
        bool(pref and pref.favorite),
        doc.organization_read,
        pref.folder_id if pref else None,
        items,
    )
