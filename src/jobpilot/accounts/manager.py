from __future__ import annotations

from typing import Literal

from sqlmodel import Session, select

from jobpilot.db.models import Account, utcnow
from jobpilot.db.session import get_session
from jobpilot.settings import get_settings

PasswordVariant = Literal["base", "plus_bang", "plus_hash"]

_VARIANT_ORDER: tuple[PasswordVariant, ...] = ("base", "plus_bang", "plus_hash")


class AccountManager:
    """Track per-site credentials; derive passwords from COMMON_PASSWORD with fallbacks."""

    def __init__(self, session: Session | None = None) -> None:
        self._session = session

    def password_for(self, site: str, email: str, variant: PasswordVariant = "base") -> str:
        """Return the password string for a site/email and variant suffix rule."""
        del site, email  # reserved for future per-site rules
        base = get_settings().common_password
        if variant == "plus_bang":
            return f"{base}!"
        if variant == "plus_hash":
            return f"{base}#"
        return base

    def get_or_create(self, site: str, email: str) -> Account:
        site_key = site.strip().lower()
        email_key = email.strip().lower()
        if self._session is not None:
            return self._get_or_create_in_session(self._session, site_key, email_key)
        with get_session() as session:
            account = self._get_or_create_in_session(session, site_key, email_key)
            session.commit()
            session.refresh(account)
            return account

    def _get_or_create_in_session(
        self, session: Session, site: str, email: str
    ) -> Account:
        existing = session.exec(
            select(Account).where(Account.site == site, Account.email == email)
        ).first()
        if existing is not None:
            return existing
        account = Account(site=site, email=email, password_variant="base", status="active")
        session.add(account)
        session.flush()
        session.refresh(account)
        return account

    def mark_status(
        self,
        site: str,
        email: str,
        status: str,
        *,
        notes: str | None = None,
    ) -> Account | None:
        site_key = site.strip().lower()
        email_key = email.strip().lower()

        def _update(session: Session) -> Account | None:
            account = session.exec(
                select(Account).where(Account.site == site_key, Account.email == email_key)
            ).first()
            if account is None:
                return None
            account.status = status
            if notes is not None:
                account.notes = notes
            session.add(account)
            return account

        if self._session is not None:
            updated = _update(self._session)
            self._session.flush()
            return updated
        with get_session() as session:
            updated = _update(session)
            session.commit()
            return updated

    def record_usage(self, site: str, email: str) -> None:
        site_key = site.strip().lower()
        email_key = email.strip().lower()
        now = utcnow()

        def _touch(session: Session) -> None:
            account = session.exec(
                select(Account).where(Account.site == site_key, Account.email == email_key)
            ).first()
            if account is None:
                return
            account.last_used_at = now
            session.add(account)

        if self._session is not None:
            _touch(self._session)
            self._session.flush()
            return
        with get_session() as session:
            _touch(session)
            session.commit()

    def try_next_variant(self, site: str, email: str) -> str | None:
        """
        Advance to the next password variant when the current one was rejected.
        Returns the new password or None if all variants are exhausted.
        """
        site_key = site.strip().lower()
        email_key = email.strip().lower()

        def _advance(session: Session) -> str | None:
            account = session.exec(
                select(Account).where(Account.site == site_key, Account.email == email_key)
            ).first()
            if account is None:
                account = Account(site=site_key, email=email_key, password_variant="base")
                session.add(account)
                session.flush()

            try:
                idx = _VARIANT_ORDER.index(account.password_variant)  # type: ignore[arg-type]
            except ValueError:
                idx = 0

            if idx + 1 >= len(_VARIANT_ORDER):
                account.status = "failed"
                account.notes = (account.notes or "") + " password variants exhausted;"
                session.add(account)
                return None

            next_variant = _VARIANT_ORDER[idx + 1]
            account.password_variant = next_variant
            account.status = "active"
            session.add(account)
            return self.password_for(site_key, email_key, next_variant)

        if self._session is not None:
            result = _advance(self._session)
            self._session.flush()
            return result
        with get_session() as session:
            result = _advance(session)
            session.commit()
            return result

    def password_for_account(self, account: Account) -> str:
        variant = account.password_variant or "base"
        if variant not in _VARIANT_ORDER:
            variant = "base"
        return self.password_for(account.site, account.email, variant)  # type: ignore[arg-type]