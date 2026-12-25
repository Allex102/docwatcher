from dataclasses import dataclass

from docwatcher.schemas.rag import Hit
from docwatcher.llm.provider import Generation
from docwatcher.schemas import Answer, Passage


@dataclass
class Result:
    hit: Hit
    passage: Passage


@dataclass
class GeneratedAnswer:
    answer: Answer
    context: list[Passage]
    generation: Generation | None = None
