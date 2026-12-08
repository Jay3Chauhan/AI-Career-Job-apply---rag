from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from sqlmodel import select
from sqlmodel import Session

from jobpilot.db.models import Account
from jobpilot.web.deps import get_db, template_context, templates

router = APIRouter(tags=["accounts"])


@router.get("/accounts")
def accounts_list(request: Request, session: Session = Depends(get_db)) -> object:
    accounts = list(
        session.exec(select(Account).order_by(Account.site, Account.email)).all()
    )
    return templates.TemplateResponse(
        request,
        "accounts.html",
        template_context(request, accounts=accounts),
    )