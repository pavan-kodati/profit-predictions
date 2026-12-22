"""People who may sign in, and the invitation links that let them join.

An admin invites an email address and gets a link to pass on. The link works once, for a week, and only for that address: the
person opens it and chooses a password. Only a fingerprint of each link and password is stored. A new link for someone who already
has an account lets them choose a new password.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import re
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import delete, func, select, update
from sqlalchemy.orm import Session

from stockresearch.db import models as m
from stockresearch.services import repo

INVITE_LASTS = timedelta(days=7)
MIN_PASSWORD, MAX_PASSWORD = 12, 200
EMAIL_RE = re.compile(r"^[^@\s<>\"']{1,64}@[A-Za-z0-9.-]+\.[A-Za-z]{2,}$")


class AccountError(ValueError):
    """The message is safe to show."""


@dataclass(frozen=True)
class Person:
    name: str  # email address, or the username from .env before the first admin account exists
    is_admin: bool


def clean_email(text: str) -> str:
    email = text.strip().lower()
    if len(email) > 254 or not EMAIL_RE.match(email):
        raise AccountError("That does not look like an email address.")
    return email


# ---------------------------------------------------------------- passwords

def _scrypt(password: str, salt: bytes) -> bytes:
    return hashlib.scrypt(password.encode(), salt=salt, n=2**14, r=8, p=5, maxmem=64 * 1024 * 1024)


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    return base64.b64encode(salt).decode() + "$" + base64.b64encode(_scrypt(password, salt)).decode()


def _matches(password: str, stored: str) -> bool:
    salt, digest = (base64.b64decode(x) for x in stored.split("$"))
    return hmac.compare_digest(_scrypt(password, salt), digest)


_NOBODY = base64.b64encode(b"0" * 16).decode() + "$" + base64.b64encode(b"0" * 64).decode()


def sign_in(s: Session, email: str, password: str) -> m.Account | None:
    """The account if the password is right. An unknown address takes as long as a wrong password, so neither is given away."""
    found = s.scalar(select(m.Account).where(m.Account.email == email.strip().lower(), m.Account.active.is_(True)))
    ok = _matches(password[:MAX_PASSWORD + 1], found.password_hash if found else _NOBODY)
    return found if found and ok else None


def stamp(account: m.Account) -> str:
    """Kept in the session. It changes with the password, which signs out every other device."""
    return hashlib.sha256(account.password_hash.encode()).hexdigest()[:16]


def from_session(s: Session, email: str, mark: str) -> Person | None:
    a = s.scalar(select(m.Account).where(m.Account.email == email, m.Account.active.is_(True)))
    return Person(a.email, a.is_admin) if a and hmac.compare_digest(stamp(a), mark) else None


def has_admin(s: Session) -> bool:
    """Once there is an admin account, the username and password from .env stop working."""
    admins = select(func.count()).select_from(m.Account).where(m.Account.is_admin.is_(True), m.Account.active.is_(True))
    return bool(s.scalar(admins))


# ---------------------------------------------------------------- invitations

def _fingerprint(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def invite(s: Session, email: str, admin: bool = False) -> str:
    """Returns the secret part of the link. It is shown once; an older link for the same person stops working."""
    email = clean_email(email)
    there = s.scalar(select(m.Account).where(m.Account.email == email, m.Account.active.is_(True)))
    s.execute(delete(m.Invite).where(m.Invite.email == email, m.Invite.used_at.is_(None)))
    token, now = secrets.token_urlsafe(32), repo.now_ist()
    s.add(m.Invite(token_hash=_fingerprint(token), email=email, is_admin=admin or bool(there and there.is_admin),
                   created_at=now, expires_at=now + INVITE_LASTS))
    return token


def open_invite(s: Session, token: str) -> m.Invite | None:
    return s.scalar(select(m.Invite).where(m.Invite.token_hash == _fingerprint(token), m.Invite.used_at.is_(None),
                                           m.Invite.expires_at > repo.now_ist()))


def join(s: Session, token: str, password: str, again: str) -> m.Account:
    found = open_invite(s, token)
    if found is None:
        raise AccountError("This link has expired or was already used. Ask for a new one.")
    if password != again:
        raise AccountError("The two passwords are not the same.")
    if not MIN_PASSWORD <= len(password) <= MAX_PASSWORD:
        raise AccountError(f"Use at least {MIN_PASSWORD} characters. A short sentence works well.")
    now = repo.now_ist()
    used = s.execute(update(m.Invite).where(m.Invite.id == found.id, m.Invite.used_at.is_(None)).values(used_at=now))
    if used.rowcount != 1:  # type: ignore[attr-defined]  # someone else used it at the same moment
        raise AccountError("This link was already used. Ask for a new one.")
    account = s.scalar(select(m.Account).where(m.Account.email == found.email))
    if account is None:
        account = m.Account(email=found.email, created_at=now)
        s.add(account)
    account.password_hash, account.is_admin, account.active = hash_password(password), found.is_admin, True
    s.flush()
    return account


def remove(s: Session, account_id: int, by: str) -> str:
    a = s.get(m.Account, account_id)
    if a is None or not a.active:
        raise AccountError("That person was not found.")
    if a.email == by:
        raise AccountError("You cannot remove yourself.")  # so there is always an admin left
    a.active = False
    s.execute(delete(m.Invite).where(m.Invite.email == a.email, m.Invite.used_at.is_(None)))
    return a.email


def cancel_invite(s: Session, invite_id: int) -> None:
    s.execute(delete(m.Invite).where(m.Invite.id == invite_id, m.Invite.used_at.is_(None)))


def people(s: Session) -> tuple[list[m.Account], list[m.Invite]]:
    now: datetime = repo.now_ist()
    return (list(s.scalars(select(m.Account).where(m.Account.active.is_(True)).order_by(m.Account.created_at))),
            list(s.scalars(select(m.Invite).where(m.Invite.used_at.is_(None), m.Invite.expires_at > now)
                           .order_by(m.Invite.created_at.desc()))))
