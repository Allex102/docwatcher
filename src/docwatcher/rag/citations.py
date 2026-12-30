"""Validate the entire response against the exact text sent to the model."""

import re
from unicodedata import normalize

from docwatcher.dto.search import Answer, Citation, Passage, RefusalReason
from docwatcher.llm.contracts import Completion

# Prefer dates to decimal numbers. Keep the unit attached to its value so
# exchanging two amounts or percentages doesn't validate just the digits.
_NUMBER = r"[+−-]?\d+(?:[ \u00a0\u202f]\d{3}\b)*(?:[.,]\d+)?"
_SCALE = r"(?:тыс(?:яч(?:а|и|у)?)?|млн|млрд|трлн|(?:миллион|миллиард|триллион)(?:а|ов)?)\b"
_CURRENCY = r"(?:₽|€|\$|руб(?:ль|ля|лей)?\b|доллар(?:а|ов)?\b|евро\b|usd\b|eur\b|rub\b)"
_FACT = re.compile(
    r"(?:\d{1,4}[-./]\d{1,2}[-./]\d{1,4}"
    r"|\d{1,2}\s+(?:января|февраля|марта|апреля|мая|июня|июля|августа|сентября|октября|ноября|декабря)(?:\s+\d{4})?"
    rf"|(?:[$€₽]\s*)?{_NUMBER}"
    rf"(?:\s*(?:{_SCALE}(?:\.?\s*{_CURRENCY})?|{_CURRENCY}|%|процент(?:а|ов)?\b))?)",
    re.IGNORECASE,
)


def _normalized(text: str) -> str:
    return normalize("NFKC", text).casefold().replace("−", "-")


def _number_key(value: str) -> str:
    return "".join(value.split()).replace(",", ".").replace("−", "-")


def facts(text: str) -> set[str]:
    return {_number_key(m) for m in _FACT.findall(_normalized(text))}


def whole_fact_bounds(text: str, start: int, end: int) -> tuple[int, int]:
    """Shrink a slice to exclude partial facts. Offsets refer to unnormalized text."""
    for match in _FACT.finditer(text):
        if match.start() >= end:
            break
        if match.start() < start < match.end():
            start = match.end()
        if match.start() < end < match.end():
            end = match.start()
    return start, end


def _whole_numbers(quote: str, content: str) -> bool:
    """The quote must occur without cutting through a number, date or amount."""
    if not any(c.isdecimal() for c in quote):
        return True
    content, quote = _normalized(content), _normalized(quote)
    inside = {i for match in _FACT.finditer(content) for i in range(match.start() + 1, match.end())}
    start = content.find(quote)
    while start >= 0:
        if start not in inside and start + len(quote) not in inside:
            return True
        start = content.find(quote, start + 1)
    return False


def abstain(reason: RefusalReason) -> Answer:
    return Answer(
        answer="В документах недостаточно информации для ответа.",
        sources=[],
        insufficient_context=True,
        reason=reason,
    )


_DURATION = re.compile(
    rf"(?<![\d.,])({_NUMBER})\s*(?:(рабоч\w*|календарн\w*)\s+)?"
    r"(секунд(?:а|ы|у)?|сек|минут(?:а|ы|у)?|мин|час(?:а|ов)?|ч|сутки|суток|"
    r"день|дня|дней|недел(?:я|и|ь|ю)|месяц(?:а|ев)?|год|года|лет)\b",
    re.IGNORECASE,
)


def durations(text: str) -> set[tuple[str, str, str]]:
    result = set()
    for number, qualifier, unit in _DURATION.findall(text.casefold()):
        # A generic duration need not repeat the qualifier. Adding one requires evidence.
        value = _number_key(number)
        result.add((value, "", unit))
        result.add((value, qualifier, unit))
    return result


def _restore_duration_units(text: str, quote: str) -> str:
    """Keep the original distinction between working and calendar days."""
    units: dict[tuple[str, str], set[str]] = {}
    for number, qualifier, unit in _DURATION.findall(quote):
        units.setdefault((_number_key(number), unit.casefold()), set()).add(qualifier.casefold())

    def restore(match: re.Match[str]) -> str:
        number, qualifier, unit = match.groups()
        options = units.get((_number_key(number), unit.casefold()), set())
        if not qualifier and len(options) == 1:
            adjective = next(iter(options))
            if re.fullmatch(
                r"рабоч(?:ий|их|его|ая|ей|ие)|календарн(?:ый|ых|ого|ая|ой|ые)", adjective
            ):
                return f"{number} {adjective} {unit}"
        return match.group()

    return _DURATION.sub(restore, text)


def validate_answer(raw: str, context: list[Passage], *, extractive: bool = False) -> Answer:
    try:
        completion = Completion.model_validate_json(raw)
    except ValueError:
        return abstain("invalid_response")
    if not completion.claims:
        return abstain("insufficient_evidence")
    sources = []
    lines = []
    comparison = (
        len({p.document_id for p in context}) == 1 and len({p.version for p in context}) > 1
    )
    for number, claim in enumerate(completion.claims, 1):
        if claim.source > len(context):
            return abstain("invalid_citation")
        source = context[claim.source - 1]
        if claim.quote not in source.content:
            return abstain("invalid_citation")
        if not _whole_numbers(claim.quote, source.content) or not facts(claim.text) <= facts(
            claim.quote
        ):
            return abstain("numeric_mismatch")
        if not durations(claim.text) <= durations(claim.quote) & durations(source.content):
            return abstain("numeric_mismatch")
        sources.append(Citation(**source.model_dump(exclude={"content"}), quote=claim.quote))
        if extractive and re.search(r"\[\d+\]", claim.quote):
            return abstain("invalid_citation")
        text = claim.quote if extractive else _restore_duration_units(claim.text, claim.quote)
        if comparison and not extractive:
            text = f"Версия {source.version} — {text}"
        lines.append(f"{text} [{number}]")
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
