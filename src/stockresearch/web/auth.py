"""Who is signed in: a signed session cookie, checked against the database on every page."""

from __future__ import annotations

import hmac
import time
from collections import defaultdict, deque

from fastapi import Request

from stockresearch.config import Settings
from stockresearch.container import Container
from stockresearch.db.session import session_scope
from stockresearch.services import accounts
from stockresearch.services.accounts import Person

MAX_FAILURES = 5
WINDOW_SECONDS = 15 * 60


class NotAuthenticated(Exception):
    pass


class AdminsOnly(Exception):
    pass


class LoginLimiter:
    def __init__(self) -> None:
        self._failures: dict[str, deque[float]] = defaultdict(deque)

    def blocked(self, key: str) -> bool:
        q = self._failures[key]
        cutoff = time.monotonic() - WINDOW_SECONDS
        while q and q[0] < cutoff:
            q.popleft()
        return len(q) >= MAX_FAILURES

    def fail(self, key: str) -> None:
        self._failures[key].append(time.monotonic())

    def reset(self, key: str) -> None:
        self._failures.pop(key, None)


def _env_password_ok(cfg: Settings, user: str, password: str) -> bool:
    if not cfg.password_configured:
        return False
    ok_user = hmac.compare_digest(user.encode(), cfg.app_user.encode())
    ok_pass = hmac.compare_digest(password.encode(), cfg.app_password.get_secret_value().encode())
    return ok_user and ok_pass


def sign_in(request: Request, c: Container, user: str, password: str) -> bool:
    """Check the password and start a session. The .env login works only until the first admin account exists."""
    with session_scope(c.sessions) as s:
        found = accounts.sign_in(s, user, password)
        if found:
            start_session(request, found.email, accounts.stamp(found))
            return True
        if _env_password_ok(c.settings, user, password) and not accounts.has_admin(s):
            start_session(request, user, "")
            return True
    return False


def start_session(request: Request, name: str, stamp: str) -> None:
    request.session.clear()
    request.session.update(user=name, stamp=stamp)


def current(request: Request) -> Person | None:
    """Looked up on every page, so removing someone or changing a password works at once."""
    name, mark = request.session.get("user"), request.session.get("stamp", "")
    if not name:
        return None
    c: Container = request.app.state.container
    with session_scope(c.sessions) as s:
        if mark:
            return accounts.from_session(s, str(name), str(mark))
        if c.settings.password_configured and name == c.settings.app_user and not accounts.has_admin(s):
            return Person(str(name), True)
    return None


def require_viewer(request: Request) -> str:
    """Anyone who may sign in. For the Sensex pages only."""
    person = current(request)
    if person is None:
        raise NotAuthenticated()
    request.state.person = person
    return person.name


def require_user(request: Request) -> str:
    """The admin. This is the default for every page, so a new page is private until decided otherwise."""
    name = require_viewer(request)
    if not request.state.person.is_admin:
        raise AdminsOnly()
    return name


def same_origin(request: Request) -> bool:
    """CSRF defence for form posts, on top of the SameSite=strict cookie."""
    origin = request.headers.get("origin") or request.headers.get("referer")
    if not origin:
        return True  # same-site navigation from some browsers omits both; the strict cookie still protects us
    host = request.headers.get("host", "")
    return origin.split("://", 1)[-1].split("/", 1)[0] == host
