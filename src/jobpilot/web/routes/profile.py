from __future__ import annotations

from typing import Any

import yaml
from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import RedirectResponse

from jobpilot.config_loader import load_profile
from jobpilot.settings import get_settings
from jobpilot.web.deps import template_context, templates

router = APIRouter(tags=["profile"])


def _profile_path():
    return get_settings().config_dir / "profile.yaml"


def _read_profile_raw() -> dict[str, Any]:
    path = _profile_path()
    if not path.exists():
        return {}
    with path.open(encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


@router.get("/profile")
def profile_view(request: Request) -> object:
    path = _profile_path()
    profile = load_profile()
    raw_yaml = path.read_text(encoding="utf-8") if path.exists() else "# profile.yaml not found\n"
    comp = profile.compensation
    return templates.TemplateResponse(
        request,
        "profile.html",
        template_context(
            request,
            profile_yaml=raw_yaml,
            compensation=comp,
            profile_path=str(path),
        ),
    )


@router.post("/profile/compensation")
def profile_save_compensation(
    request: Request,
    current_ctc_lpa: float = Form(0),
    expected_ctc_lpa: float = Form(0),
    notice_period_days: int = Form(30),
    currency: str = Form("INR"),
    negotiable: str = Form("on"),
) -> object:
    path = _profile_path()
    data = _read_profile_raw()
    comp = data.setdefault("compensation", {})
    comp["current_ctc_lpa"] = current_ctc_lpa
    comp["expected_ctc_lpa"] = expected_ctc_lpa
    comp["notice_period_days"] = notice_period_days
    comp["currency"] = currency.strip() or "INR"
    comp["negotiable"] = negotiable == "on"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as f:
        yaml.safe_dump(data, f, sort_keys=False, allow_unicode=True)
    return RedirectResponse(url="/profile?saved=1", status_code=303)