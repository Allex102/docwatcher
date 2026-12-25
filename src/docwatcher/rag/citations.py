"""Validate the entire response against the exact text sent to the model."""

import re
from unicodedata import normalize

from docwatcher.schemas import Answer, Citation, Completion, Passage, RefusalReason

# Prefer dates to decimal numbers. Keep the unit attached to its value so
# exchanging two amounts or percentages doesn't validate just the digits.
_FACT = re.compile(
    r"(?:\d{1,4}[-./]\d{1,2}[-./]\d{1,4}"
    r"|\d{1,2}\s+(?:января|февраля|марта|апреля|мая|июня|июля|августа|сентября|октября|ноября|декабря)(?:\s+\d{4})?"
    r"|(?:[$€₽]\s*)?[+-]?\d+(?:[ \u00a0\u202f]\d{3}\b)*(?:[.,]\d+)?"
    r"(?:\s*(?:%|₽|€|\$|руб(?:ль|ля|лей)?\b|доллар(?:а|ов)?\b|евро\b|usd\b|eur\b|rub\b|процент(?:а|ов)?\b))?)"
)


def facts(text: str) -> set[str]:
    value = normalize("NFKC", text).casefold().replace("−", "-")
    return {"".join(match.split()).replace(",", ".") for match in _FACT.findall(value)}


def abstain(reason: RefusalReason) -> Answer:
    return Answer(
        answer="В документах недостаточно информации для ответа.",
        sources=[],
        insufficient_context=True,
        reason=reason,
    )


def validate_answer(raw: str, context: list[Passage]) -> Answer:
    try:
        completion = Completion.model_validate_json(raw)
    except ValueError:
        return abstain("invalid_response")
    if not completion.claims:
        return abstain("insufficient_evidence")
    sources = []
    lines = []
    for number, claim in enumerate(completion.claims, 1):
        if claim.source > len(context):
            return abstain("invalid_citation")
        source = context[claim.source - 1]
        if claim.quote not in source.content:
            return abstain("invalid_citation")
        # Also compare against the passage to catch quotes cut through a number.
        if not facts(claim.text) <= facts(claim.quote) & facts(source.content):
            return abstain("numeric_mismatch")
        sources.append(Citation(**source.model_dump(exclude={"content"}), quote=claim.quote))
        lines.append(f"{claim.text} [{number}]")
    if completion.has_conflict:
        documents = {source.document_id for source in sources}
        quotes = {" ".join(source.quote.casefold().split()).rstrip(".") for source in sources}
        if len(documents) < 2 or len(quotes) < 2:
            return abstain("invalid_citation")
        lines.insert(0, "В документах обнаружено противоречие.")
        lines.append("По этим фрагментам нельзя определить, какая версия верна.")
    return Answer(
        answer="\n".join(lines),
        sources=sources,
        insufficient_context=False,
        has_conflict=completion.has_conflict,
    )
