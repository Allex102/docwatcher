from docwatcher.llm.provider import LanguageModel
from docwatcher.schemas import Passage

from .prompts import messages


def uncovered(passage: Passage, selected: list[Passage]) -> Passage | None:
    """Remove overlaps only within a page of the same version, regardless of score order."""
    start, end = passage.start_offset, passage.end_offset
    for other in selected:
        if (other.document_id, other.version, other.page_number) != (
            passage.document_id,
            passage.version,
            passage.page_number,
        ):
            continue
        if other.start_offset <= start < other.end_offset:
            start = other.end_offset
        if other.start_offset < end <= other.end_offset:
            end = other.start_offset
        if start >= end:
            return None
    content = passage.content[start - passage.start_offset : end - passage.start_offset]
    if not content.strip():
        return None
    return passage.model_copy(update={"content": content, "start_offset": start, "end_offset": end})


async def fit_context(
    model: LanguageModel, question: str, passages: list[Passage], budget: int
) -> list[Passage]:
    context: list[Passage] = []
    for passage in passages:
        candidate = uncovered(passage, context)
        if candidate is None:
            continue
        while await model.count_tokens(messages(question, [*context, candidate])) > budget:
            if context or len(candidate.content) <= 64:
                break
            # Keep a prefix of an oversized first hit. Later hits can still fit.
            size = len(candidate.content) // 2
            candidate = candidate.model_copy(
                update={
                    "content": candidate.content[:size],
                    "end_offset": candidate.start_offset + size,
                }
            )
        else:
            if candidate.content.strip():
                context.append(candidate)
    return context
