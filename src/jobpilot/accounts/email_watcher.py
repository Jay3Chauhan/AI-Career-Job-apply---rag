from __future__ import annotations

import logging
import re
import time
from datetime import datetime, timezone
from typing import Any

from imap_tools import AND, MailBox

from jobpilot.llm.router import LLMRouter, chat_json
from jobpilot.settings import get_settings

logger = logging.getLogger(__name__)

_OTP_CONTEXT_RE = re.compile(
    r"(?:verify|verification|code|otp|one[- ]time|confirm)[\s\S]{0,120}?\b(\d{4,8})\b",
    re.IGNORECASE,
)
_OTP_FALLBACK_RE = re.compile(r"\b(\d{4,8})\b")
_LINK_RE = re.compile(
    r"https://[^\s<>\"']+(?:verify|confirm|activation|validate|token)[^\s<>\"']*",
    re.IGNORECASE,
)
_LINK_LOOSE_RE = re.compile(r"https://[^\s<>\"']+", re.IGNORECASE)


class EmailWatcherError(RuntimeError):
    pass


def _ensure_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _message_datetime(msg_date: datetime | None) -> datetime | None:
    if msg_date is None:
        return None
    if msg_date.tzinfo is None:
        return msg_date.replace(tzinfo=timezone.utc)
    return msg_date.astimezone(timezone.utc)


class EmailWatcher:
    IMAP_HOST = "imap.gmail.com"

    def __init__(
        self,
        *,
        address: str | None = None,
        app_password: str | None = None,
    ) -> None:
        settings = get_settings()
        self.address = (address or settings.gmail_address or "").strip()
        self.app_password = (app_password or settings.gmail_app_password or "").strip()
        if not self.address or not self.app_password:
            raise EmailWatcherError(
                "Gmail IMAP is not configured. Set GMAIL_ADDRESS and GMAIL_APP_PASSWORD in .env "
                "(Google App Password with 2-Step Verification enabled)."
            )

    @staticmethod
    def extract_otp(
        text: str,
        *,
        llm: LLMRouter | None = None,
    ) -> str | None:
        body = text or ""
        match = _OTP_CONTEXT_RE.search(body)
        if match:
            return match.group(1)
        if llm is not None:
            try:
                parsed = chat_json(
                    [
                        {
                            "role": "system",
                            "content": (
                                "Extract a one-time verification code from email text. "
                                "Return JSON with key otp (string) or null if none."
                            ),
                        },
                        {"role": "user", "content": body[:6000]},
                    ],
                    schema_hint='{"otp": string|null}',
                    purpose="email_otp_extract",
                    router=llm,
                )
                raw = parsed.get("otp")
                if raw is not None and str(raw).strip():
                    digits = re.sub(r"\D", "", str(raw))
                    if 4 <= len(digits) <= 8:
                        return digits
            except Exception as exc:
                logger.debug("LLM OTP extract failed: %s", exc)
        for fallback in _OTP_FALLBACK_RE.finditer(body):
            code = fallback.group(1)
            if 4 <= len(code) <= 8:
                return code
        return None

    @staticmethod
    def extract_verification_link(text: str) -> str | None:
        body = text or ""
        strict = _LINK_RE.search(body)
        if strict:
            return strict.group(0).rstrip(").,;")
        for link in _LINK_LOOSE_RE.finditer(body):
            url = link.group(0).rstrip(").,;")
            lower = url.lower()
            if any(
                k in lower
                for k in ("verify", "confirm", "activate", "validation", "token", "magic")
            ):
                return url
        return None

    def _matches_hints(
        self,
        msg: Any,
        *,
        senders: list[str] | None,
        subject_hints: list[str] | None,
    ) -> bool:
        if senders:
            from_addr = (getattr(msg, "from_", None) or "").lower()
            if not any(s.lower() in from_addr for s in senders):
                return False
        if subject_hints:
            subj = (getattr(msg, "subject", None) or "").lower()
            if not any(h.lower() in subj for h in subject_hints):
                return False
        return True

    def wait_for_otp(
        self,
        after: datetime,
        *,
        timeout_seconds: int = 180,
        senders: list[str] | None = None,
        subject_hints: list[str] | None = None,
        poll_interval_seconds: float = 5.0,
        llm: LLMRouter | None = None,
    ) -> dict[str, Any]:
        """
        Poll Gmail until a verification email arrives after `after`.
        Returns {otp?, link?, subject, uid} (otp/link may be absent).
        """
        after_utc = _ensure_utc(after)
        deadline = time.monotonic() + max(1, timeout_seconds)
        seen_uids: set[str] = set()

        while time.monotonic() < deadline:
            try:
                with MailBox(self.IMAP_HOST).login(self.address, self.app_password) as mailbox:
                    criteria = AND(seen=False)
                    for msg in mailbox.fetch(criteria, reverse=True, limit=40):
                        uid = str(getattr(msg, "uid", "") or "")
                        msg_dt = _message_datetime(getattr(msg, "date", None))
                        if msg_dt is not None and msg_dt <= after_utc:
                            continue
                        if uid and uid in seen_uids:
                            continue
                        if not self._matches_hints(
                            msg, senders=senders, subject_hints=subject_hints
                        ):
                            continue

                        subject = getattr(msg, "subject", "") or ""
                        text = getattr(msg, "text", "") or ""
                        html = getattr(msg, "html", "") or ""
                        combined = f"{subject}\n{text}\n{html}"
                        otp = self.extract_otp(combined, llm=llm)
                        link = self.extract_verification_link(combined)
                        if otp or link:
                            return {
                                "otp": otp,
                                "link": link,
                                "subject": subject,
                                "uid": uid,
                            }
                        if uid:
                            seen_uids.add(uid)
            except EmailWatcherError:
                raise
            except Exception as exc:
                logger.warning("IMAP poll error: %s", exc)

            time.sleep(poll_interval_seconds)

        return {"otp": None, "link": None, "subject": "", "uid": ""}