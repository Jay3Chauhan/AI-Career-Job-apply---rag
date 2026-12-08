from __future__ import annotations

from dataclasses import dataclass

from sqlmodel import select

from jobpilot.db.models import AnswerBankEntry, DocumentChunk, utcnow
from jobpilot.db.session import get_session
from jobpilot.rag.embeddings import cosine_similarity, embed_text


@dataclass
class ChunkHit:
    chunk: DocumentChunk
    score: float


@dataclass
class AnswerHit:
    entry: AnswerBankEntry
    score: float


def search_chunks(query: str, k: int = 5) -> list[ChunkHit]:
    q_emb = embed_text(query)
    with get_session() as session:
        chunks = session.exec(select(DocumentChunk)).all()
    scored: list[ChunkHit] = []
    for chunk in chunks:
        if not chunk.embedding:
            continue
        score = cosine_similarity(q_emb, chunk.embedding)
        scored.append(ChunkHit(chunk=chunk, score=score))
    scored.sort(key=lambda h: h.score, reverse=True)
    return scored[:k]


def search_answers(question: str, k: int = 5) -> list[AnswerHit]:
    q_emb = embed_text(question)
    with get_session() as session:
        entries = session.exec(select(AnswerBankEntry)).all()
    scored: list[AnswerHit] = []
    for entry in entries:
        if not entry.embedding:
            continue
        score = cosine_similarity(q_emb, entry.embedding)
        scored.append(AnswerHit(entry=entry, score=score))
    scored.sort(key=lambda h: h.score, reverse=True)
    return scored[:k]


class AnswerBank:
    """Semantic lookup and learning for application question answers."""

    def find_best(self, question: str, threshold: float = 0.72) -> AnswerHit | None:
        hits = search_answers(question, k=1)
        if not hits or hits[0].score < threshold:
            return None
        hit = hits[0]
        with get_session() as session:
            entry = session.get(AnswerBankEntry, hit.entry.id)
            if entry is None:
                return None
            entry.use_count += 1
            entry.updated_at = utcnow()
            session.add(entry)
            session.commit()
            session.refresh(entry)
            hit.entry = entry
        return hit

    def learn(
        self,
        question: str,
        answer: str,
        tags: list[str] | None = None,
        source: str = "learned",
    ) -> AnswerBankEntry:
        tag_list = tags or []
        embedding = embed_text(question)
        normalized_q = question.strip()
        with get_session() as session:
            existing = session.exec(
                select(AnswerBankEntry).where(AnswerBankEntry.question == normalized_q)
            ).first()
            now = utcnow()
            if existing:
                existing.answer = answer
                existing.tags = tag_list
                existing.embedding = embedding
                existing.source = source
                existing.updated_at = now
                session.add(existing)
                session.commit()
                session.refresh(existing)
                return existing
            entry = AnswerBankEntry(
                question=normalized_q,
                answer=answer,
                tags=tag_list,
                source=source,
                embedding=embedding,
                created_at=now,
                updated_at=now,
            )
            session.add(entry)
            session.commit()
            session.refresh(entry)
            return entry