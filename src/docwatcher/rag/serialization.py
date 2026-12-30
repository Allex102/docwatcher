"""Stable source links for the response and persisted chat history."""

from typing import Any

from docwatcher.dto.search import Answer, Source


def download_url(source: Source) -> str:
    return f"/api/v1/documents/{source.document_id}/versions/{source.version}/download"


def serialize_answer(answer: Answer) -> dict[str, Any]:
    # Preserve the JSON shape expected by older readers during a rolling upgrade.
    payload = answer.model_dump(mode="json")
    for record, citation in zip(payload["sources"], answer.sources, strict=True):
        record["download_url"] = download_url(citation)
    return payload
