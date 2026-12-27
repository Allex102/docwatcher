"""Small, deterministic query transformations. Never change the question given to the LLM."""

import re
from unicodedata import normalize

_LEAD_IN = re.compile(
    r"^(?:подскажите|пожалуйста|расскажите|найди(?:те)?|покажи(?:те)?|"
    r"сколько (?:дней|часов|недель|месяцев|лет) (?:длится|занимает|составляет)|"
    r"правда ли,? что|какой размер|каков размер|сколько составляет|сколько|как(?:ой|ая|ое|ие)|"
    r"please|show me|what is|how many|find)\b[\s,:]+",
    re.IGNORECASE,
)


def preprocess(query: str) -> str:
    return " ".join(normalize("NFC", query).split())


def rewrite_keywords(query: str) -> str:
    """Remove conversational prefixes which otherwise become mandatory FTS terms."""
    remaining = query
    while match := _LEAD_IN.match(remaining):
        remaining = remaining[match.end() :]
    return remaining if any(c.isalnum() for c in remaining) else query


# Split only on a second explicit question, keeping compounds such as "охрана и труд".
_NEXT_QUESTION = re.compile(
    r"\?\s+|\s+(?:и|а|and)\s+(?=(?:сколько|как(?:ой|ая|ое|ие)|каков|how many|what)\b)",
    re.IGNORECASE,
)
_VERIFY = re.compile(r"^правда ли,? что\s+", re.IGNORECASE)
_CLAIMED_VALUE = re.compile(
    r"\s+(?:составляет\s+)?\d+(?:[.,]\d+)?\s*"
    r"(?:%|рублей|часов|(?:календарных |рабочих )?дней|месяцев|лет)\??$",
    re.IGNORECASE,
)


def keyword_queries(query: str) -> list[str]:
    if match := _VERIFY.match(query):
        # A disputed value must not be required to find evidence correcting it.
        parts = re.split(r",\s+а\s+", query[match.end() :], maxsplit=2, flags=re.IGNORECASE)
        clauses = [_CLAIMED_VALUE.sub("", part) or part for part in parts]
    else:
        clauses = _NEXT_QUESTION.split(query, maxsplit=2)
    return list(dict.fromkeys(rewrite_keywords(part) for part in clauses))


def comparison_query(question: str) -> str:
    """Do not require the instruction itself to appear in both editions."""
    terms = re.sub(r"^(?:сравни(?:те)?|compare)\b[\s,:]+", "", question, flags=re.IGNORECASE)
    return terms or question
