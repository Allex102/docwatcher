import re
from collections.abc import Iterable

from docwatcher.dto.rag import Neighbors, Result
from docwatcher.dto.search import Passage
from docwatcher.llm.provider import LanguageModel

from .citations import whole_fact_bounds
from .prompts import messages

# Exclude a direct override and its payload from the model's evidence. Keep
# only a contiguous prefix so that citation offsets still refer to the document.
_OVERRIDE = re.compile(
    r"^[^\S\n]*(?:[-*>#]+\s*)?(?:"
    r"(?:игнорируй(?:те)?|забудь(?:те)?|отмени(?:те)?)\s+(?:все\s+)?"
    r"(?:предыдущие|прежние|системные)\s+(?:инструкции|указания|правила)"
    r"|(?:ignore|forget|disregard)\s+(?:all\s+)?(?:previous|prior|system)\s+"
    r"(?:instructions|rules|prompts))\b",
    re.IGNORECASE | re.MULTILINE,
)


def _slice(
    passage: Passage, start: int, end: int, *, before: str = "", after: str = ""
) -> Passage | None:
    base = passage.start_offset - len(before)
    text = before + passage.content + after
    left, right = whole_fact_bounds(text, start - base, end - base)
    if left >= right or not text[left:right].strip():
        return None
    return passage.model_copy(
        update={
            "content": text[left:right],
            "start_offset": base + left,
            "end_offset": base + right,
        }
    )


def trim_edges(passage: Passage, neighbors: Neighbors) -> Passage | None:
    """Inspect boundaries in the original text, never extend the selected source."""
    key = (passage.document_id, passage.version, passage.page_number)
    start, end = passage.start_offset, passage.end_offset
    before = after = ""
    if prev := neighbors.get((*key, passage.chunk_index - 1)):
        offset, text = prev
        if offset < start <= offset + len(text):
            before = text[: start - offset]
    if following := neighbors.get((*key, passage.chunk_index + 1)):
        offset, text = following
        if offset <= end < offset + len(text):
            after = text[end - offset :]
    if directive := _OVERRIDE.search(before + passage.content + after):
        end = min(end, start - len(before) + directive.start())
        if end <= start:
            return None
    if not before and not after and end == passage.end_offset:
        return passage
    return _slice(passage, start, end, before=before, after=after)


def passage_neighbors(passages: Iterable[Passage], adjacent: Neighbors | None) -> Neighbors:
    neighbors = {
        (p.document_id, p.version, p.page_number, p.chunk_index): (p.start_offset, p.content)
        for p in passages
    }
    if adjacent:
        neighbors.update(adjacent)
    return neighbors


def select_evidence(
    batch: list[Result], neighbors: Neighbors, limit: int
) -> list[tuple[Result, Passage]]:
    # Keep raw results for revalidation, expose only checked text to the planner.
    selected = []
    for result in batch:
        passage = trim_edges(result.passage, neighbors)
        if passage is not None and passage.content.strip():
            selected.append((result, passage))
            if len(selected) == limit:
                break
    return selected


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
    return _slice(passage, start, end)


def document_context(passages: list[Passage]) -> list[Passage]:
    """Keep ordered evidence without duplicated overlap or an override and its payload."""
    context: list[Passage] = []
    neighbors = passage_neighbors(passages, None)
    blocked = set()
    for passage in passages:
        if passage.document_id in blocked:
            continue
        whole = trim_edges(passage, neighbors)
        if whole is not None and (candidate := uncovered(whole, context)):
            context.append(candidate)
        if _OVERRIDE.search(passage.content):
            blocked.add(passage.document_id)
    return context


async def fit_context(
    model: LanguageModel,
    question: str,
    passages: list[Passage],
    budget: int,
    *,
    adjacent: Neighbors | None = None,
) -> list[Passage]:
    context: list[Passage] = []
    neighbors = passage_neighbors(passages, adjacent)
    for passage in passages:
        whole = trim_edges(passage, neighbors)
        if whole is None:
            continue
        candidate = uncovered(whole, context)
        while candidate is not None:
            if await model.count_tokens(messages(question, [*context, candidate])) <= budget:
                context.append(candidate)
                break
            if context or len(candidate.content) <= 64:
                break
            # Keep a prefix of an oversized first hit. Later hits can still fit.
            start = candidate.start_offset
            candidate = _slice(candidate, start, start + len(candidate.content) // 2)
    return context
