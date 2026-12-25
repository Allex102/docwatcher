from dataclasses import dataclass

from docwatcher.schemas.rag import Hit, Passage


@dataclass
class Result:
    hit: Hit
    passage: Passage
