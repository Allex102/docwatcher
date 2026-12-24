from sqlalchemy import select

from docwatcher.documents.service import DocumentService
from docwatcher.exceptions import AppError
from docwatcher.models import ChatTurn

from .llm import Generator, abstain
from .retrieval import Retriever, hydrate
from .schemas import Answer, HistoryItem, Passage, Question, Search


class ContextChanged(AppError):
    status_code = 409
    code = "context_changed"
    detail = "Document context changed, retry the question"


class RAGService:
    def __init__(self, docs: DocumentService, retriever: Retriever, generator: Generator):
        self.docs = docs
        self.retriever = retriever
        self.generator = generator

    async def search(self, request: Search) -> list[Passage]:
        results = await self.retriever.search(self.docs, request.query, request)
        return [r.passage for r in results]

    async def answer(self, request: Question) -> Answer:
        docs = self.docs
        results = await self.retriever.search(docs, request.question, request)
        passages = [r.passage for r in results]
        answer = (
            await self.generator.generate(request.question, passages) if passages else abstain()
        )
        async with docs.transaction() as repo:
            current = await hydrate(repo, docs, request, [r.hit for r in results], lock=True)
            if results != current:
                raise ContextChanged
            repo.session.add(
                ChatTurn(
                    tenant_id=docs.tenant,
                    owner_id=docs.owner,
                    question=request.question,
                    documents=sorted({str(p.document_id) for p in passages}),
                    response=answer.model_dump(mode="json"),
                )
            )
        return answer

    async def history(self, limit: int, offset: int) -> list[HistoryItem]:
        async with self.docs.transaction() as repo:
            turns = await repo.session.scalars(
                select(ChatTurn)
                .where(ChatTurn.tenant_id == self.docs.tenant, ChatTurn.owner_id == self.docs.owner)
                .order_by(ChatTurn.created_at.desc(), ChatTurn.id.desc())
                .limit(limit)
                .offset(offset)
            )
            return [HistoryItem.model_validate(turn, from_attributes=True) for turn in turns]
