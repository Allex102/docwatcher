"""Reciprocal Rank Fusion over independent, ordered lists of candidates."""

from uuid import UUID

from docwatcher.dto.search import Hit


def reciprocal_rank_fusion(*rankings: list[Hit]) -> list[Hit]:
    # Stale Qdrant entries must neither boost nor hide the current SQL hit.
    scores: dict[tuple[UUID, UUID, UUID, str], float] = {}
    hits: dict[tuple[UUID, UUID, UUID, str], Hit] = {}
    for ranking in rankings:
        seen = set()
        for hit in ranking:
            key = (hit.id, hit.payload.run_id, hit.payload.version_id, hit.payload.content_hash)
            if key in seen:
                continue
            seen.add(key)
            hits[key] = hit
            scores[key] = scores.get(key, 0.0) + 1 / (60 + len(seen))
    # Stable ties prefer the first ranking (semantic), then its original order.
    return [
        hit.model_copy(update={"score": scores[key], "score_type": "rrf"})
        for key, hit in sorted(hits.items(), key=lambda item: scores[item[0]], reverse=True)
    ]
