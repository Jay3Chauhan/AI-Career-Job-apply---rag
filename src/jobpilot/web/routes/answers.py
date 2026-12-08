from __future__ import annotations

from fastapi import APIRouter, Depends, Form, Request
from sqlmodel import select
from sqlmodel import Session

from jobpilot.db.models import AnswerBankEntry, utcnow
from jobpilot.rag.embeddings import embed_text
from jobpilot.web.deps import get_db, template_context, templates

router = APIRouter(tags=["answers"])


@router.get("/answers")
def answers_list(request: Request, session: Session = Depends(get_db)) -> object:
    entries = list(
        session.exec(select(AnswerBankEntry).order_by(AnswerBankEntry.updated_at.desc())).all()
    )
    return templates.TemplateResponse(
        request,
        "answers.html",
        template_context(request, entries=entries, edit_id=None),
    )


@router.get("/answers/{entry_id}/edit")
def answers_edit_form(
    request: Request,
    entry_id: int,
    session: Session = Depends(get_db),
) -> object:
    entries = list(
        session.exec(select(AnswerBankEntry).order_by(AnswerBankEntry.updated_at.desc())).all()
    )
    return templates.TemplateResponse(
        request,
        "answers.html",
        template_context(request, entries=entries, edit_id=entry_id),
    )


@router.post("/answers")
def answers_create(
    request: Request,
    session: Session = Depends(get_db),
    question: str = Form(...),
    answer: str = Form(...),
    tags: str = Form(""),
) -> object:
    q = question.strip()
    if not q:
        from fastapi.responses import RedirectResponse

        return RedirectResponse(url="/answers", status_code=303)
    tag_list = [t.strip() for t in tags.split(",") if t.strip()]
    now = utcnow()
    entry = AnswerBankEntry(
        question=q,
        answer=answer.strip(),
        tags=tag_list,
        source="manual",
        embedding=_safe_embed(q),
        created_at=now,
        updated_at=now,
    )
    session.add(entry)
    session.commit()
    from fastapi.responses import RedirectResponse

    return RedirectResponse(url="/answers", status_code=303)


@router.post("/answers/{entry_id}")
def answers_update(
    request: Request,
    entry_id: int,
    session: Session = Depends(get_db),
    question: str = Form(...),
    answer: str = Form(...),
    tags: str = Form(""),
) -> object:
    entry = session.get(AnswerBankEntry, entry_id)
    if entry is None:
        from fastapi.responses import RedirectResponse

        return RedirectResponse(url="/answers", status_code=303)
    q = question.strip()
    entry.question = q
    entry.answer = answer.strip()
    entry.tags = [t.strip() for t in tags.split(",") if t.strip()]
    entry.embedding = _safe_embed(q)
    entry.updated_at = utcnow()
    session.add(entry)
    session.commit()
    from fastapi.responses import RedirectResponse

    return RedirectResponse(url="/answers", status_code=303)


def _safe_embed(text: str) -> list[float]:
    try:
        return embed_text(text)
    except Exception:
        return []