from __future__ import annotations

from pathlib import Path

import pymupdf
from sqlalchemy import delete
from sqlmodel import select

from jobpilot.config_loader import load_answers, render_answer_template, load_profile
from jobpilot.db.models import AnswerBankEntry, DocumentChunk, utcnow
from jobpilot.db.session import get_session
from jobpilot.rag.embeddings import embed_texts


CHUNK_SIZE = 800
CHUNK_OVERLAP = 100


def extract_pdf_text(path: Path) -> str:
    if not path.exists():
        return ""
    doc = pymupdf.open(path)
    try:
        parts: list[str] = []
        for page in doc:
            parts.append(page.get_text("text"))
        return "\n".join(parts).strip()
    finally:
        doc.close()


def chunk_text(text: str, chunk_size: int = CHUNK_SIZE, overlap: int = CHUNK_OVERLAP) -> list[str]:
    text = text.strip()
    if not text:
        return []
    if len(text) <= chunk_size:
        return [text]
    chunks: list[str] = []
    start = 0
    step = max(1, chunk_size - overlap)
    while start < len(text):
        end = min(len(text), start + chunk_size)
        piece = text[start:end].strip()
        if piece:
            chunks.append(piece)
        if end >= len(text):
            break
        start += step
    return chunks


def _replace_chunks_for_source(source: str, texts: list[str]) -> int:
    embeddings = embed_texts(texts) if texts else []
    with get_session() as session:
        session.execute(delete(DocumentChunk).where(DocumentChunk.source == source))
        session.commit()
        for idx, (text, emb) in enumerate(zip(texts, embeddings, strict=True)):
            session.add(
                DocumentChunk(
                    source=source,
                    chunk_index=idx,
                    text=text,
                    embedding=emb,
                )
            )
        session.commit()
    return len(texts)


def ingest_pdf(source: str, path: Path) -> int:
    raw = extract_pdf_text(path)
    chunks = chunk_text(raw)
    return _replace_chunks_for_source(source, chunks)


def seed_answer_bank() -> int:
    """Load answers.yaml, embed questions, upsert AnswerBankEntry rows (source=config)."""
    settings_profile = load_profile()
    config = load_answers()
    if not config.answers:
        return 0

    questions: list[str] = []
    rendered_answers: list[str] = []
    tags_list: list[list[str]] = []
    for item in config.answers:
        questions.append(item.question.strip())
        rendered_answers.append(render_answer_template(item.answer, settings_profile))
        tags_list.append(list(item.tags))

    embeddings = embed_texts(questions)
    upserted = 0
    with get_session() as session:
        for question, answer, tags, embedding in zip(
            questions, rendered_answers, tags_list, embeddings, strict=True
        ):
            existing = session.exec(
                select(AnswerBankEntry).where(AnswerBankEntry.question == question)
            ).first()
            now = utcnow()
            if existing:
                existing.answer = answer
                existing.tags = tags
                existing.embedding = embedding
                existing.source = "config"
                existing.updated_at = now
                session.add(existing)
            else:
                session.add(
                    AnswerBankEntry(
                        question=question,
                        answer=answer,
                        tags=tags,
                        source="config",
                        embedding=embedding,
                        created_at=now,
                        updated_at=now,
                    )
                )
            upserted += 1
        session.commit()
    return upserted


def ingest_documents(resume_path: Path, portfolio_path: Path) -> dict[str, int]:
    """Ingest resume and portfolio PDFs; replace prior chunks per source."""
    resume_count = ingest_pdf("resume", resume_path)
    portfolio_count = ingest_pdf("portfolio", portfolio_path)
    return {
        "resume_chunks": resume_count,
        "portfolio_chunks": portfolio_count,
    }