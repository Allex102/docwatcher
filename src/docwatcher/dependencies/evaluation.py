from dataclasses import replace
from typing import Annotated

from fastapi import Depends

from docwatcher.evaluation.use_cases import EvaluationUseCases
from docwatcher.rag.use_cases import RAGUseCases

from .auth import Access
from .rag import get_rag_service


def evaluation(
    access: Access, rag: Annotated[RAGUseCases, Depends(get_rag_service)]
) -> EvaluationUseCases:
    # Each agent question has its own deadline, independent of previous questions.
    return EvaluationUseCases(access, replace(rag, request_started=None))


Evaluation = Annotated[EvaluationUseCases, Depends(evaluation)]
