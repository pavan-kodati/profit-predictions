"""Sign in with Google, for invited people only.

The usual "authorization code" flow with a state, a nonce and PKCE. The code is exchanged directly with Google over https, so the
identity comes from Google itself, never from the browser. Only the name of the account (its email address) is asked for.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import time
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlencode

import requests
from itsdangerous import BadSignature, URLSafeTimedSerializer

from stockresearch.config import Settings

START_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"  # noqa: S105
ISSUERS = ("https://accounts.google.com", "accounts.google.com")
COOKIE = "sr_google"
COOKIE_AGE = 600


class LoginRefused(Exception):
    """The message is safe to show on the sign-in page."""


@dataclass(frozen=True)
class Start:
    url: str
    cookie: str


def _signer(cfg: Settings) -> URLSafeTimedSerializer:
    return URLSafeTimedSerializer(cfg.session_secret.get_secret_value(), salt="google-login")


def redirect_uri(cfg: Settings) -> str:
    return cfg.app_url.rstrip("/") + "/auth/google/callback"


def start(cfg: Settings, next_path: str) -> Start:
    state, nonce, verifier = (secrets.token_urlsafe(32) for _ in range(3))
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    url = START_URL + "?" + urlencode({
        "client_id": cfg.google_client_id, "redirect_uri": redirect_uri(cfg), "response_type": "code", "scope": "openid email",
        "state": state, "nonce": nonce, "code_challenge": challenge, "code_challenge_method": "S256", "prompt": "select_account"})
    return Start(url, _signer(cfg).dumps({"state": state, "nonce": nonce, "verifier": verifier, "next": next_path}))


def finish(cfg: Settings, cookie: str | None, state: str, code: str) -> tuple[str, str]:
    """The signed-in email and the page to open next."""
    try:
        saved = _signer(cfg).loads(cookie or "", max_age=COOKIE_AGE)
    except BadSignature:
        raise LoginRefused("That sign-in took too long or was started in another browser. Please try again.") from None
    if not code or not hmac.compare_digest(str(saved["state"]).encode(), state.encode()):
        raise LoginRefused("Google sign-in was not completed. Please try again.")
    claims = _claims(_exchange(cfg, code, saved["verifier"]))
    email = str(claims.get("email", "")).lower()
    good = (claims.get("iss") in ISSUERS and claims.get("aud") == cfg.google_client_id
            and float(claims.get("exp", 0)) > time.time()
            and hmac.compare_digest(str(claims.get("nonce", "")).encode(), str(saved["nonce"]).encode())
            and claims.get("email_verified") is True)
    if not good:
        raise LoginRefused("Google's reply could not be trusted. Please try again.")
    if email not in cfg.invited:
        raise LoginRefused("This Google account has not been invited.")
    return email, str(saved["next"])


def _exchange(cfg: Settings, code: str, verifier: str) -> str:
    try:
        r = requests.post(TOKEN_URL, timeout=15, allow_redirects=False, data={
            "client_id": cfg.google_client_id, "client_secret": cfg.google_client_secret.get_secret_value(), "code": code,
            "code_verifier": verifier, "grant_type": "authorization_code", "redirect_uri": redirect_uri(cfg)})
        token = r.json().get("id_token") if r.status_code == 200 else None
    except (requests.RequestException, ValueError):
        raise LoginRefused("Google could not be reached. Please try again.") from None
    if not token:
        raise LoginRefused("Google did not accept the sign-in. Please try again.")
    return str(token)


def _claims(token: str) -> dict[str, Any]:
    """Read the identity. Its signature is not needed: it came straight from Google over https (OpenID Connect 3.1.3.7)."""
    try:
        part = token.split(".")[1]
        found = json.loads(base64.urlsafe_b64decode(part + "=" * (-len(part) % 4)))
        return found if isinstance(found, dict) else {}
    except (IndexError, ValueError):
        raise LoginRefused("Google's reply could not be read. Please try again.") from None
