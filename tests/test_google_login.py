from __future__ import annotations

import base64
import json
import time
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

from stockresearch.container import Container
from stockresearch.web import google_login
from stockresearch.web.app import create_app

EMAIL = "owner@example.com"


@pytest.fixture()
def web(container: Container) -> TestClient:
    cfg = container.settings
    cfg.google_client_id, cfg.google_client_secret = "client-1", SecretStr("shh")
    cfg.allowed_emails = f"{EMAIL.upper()}, b@example.com"
    return TestClient(create_app(container), base_url="http://testserver")


def token(claims: dict) -> str:
    return "h." + base64.urlsafe_b64encode(json.dumps(claims).encode()).rstrip(b"=").decode() + ".s"


def sign_in(web: TestClient, monkeypatch: pytest.MonkeyPatch, next_path: str = "/", **changes: object):
    r = web.get("/auth/google", params={"next": next_path}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].startswith("https://accounts.google.com/")
    assert "samesite=lax" in r.headers["set-cookie"].lower() and "httponly" in r.headers["set-cookie"].lower()
    asked = {k: v[0] for k, v in parse_qs(urlsplit(r.headers["location"]).query).items()}
    assert asked["redirect_uri"] == "http://testserver/auth/google/callback" and asked["scope"] == "openid email"
    claims = {"iss": "https://accounts.google.com", "aud": "client-1", "exp": time.time() + 600, "nonce": asked["nonce"],
              "email": EMAIL, "email_verified": True} | changes
    monkeypatch.setattr(google_login, "_exchange", lambda cfg, code, verifier: token(claims))
    return web.get("/auth/google/callback", params={"state": changes.get("state", asked["state"]), "code": "c"})


def test_an_invited_person_gets_in(web: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    r = sign_in(web, monkeypatch, "/how-it-works")
    assert r.status_code == 200 and 'url=/how-it-works"' in r.text
    assert web.get("/how-it-works", follow_redirects=False).status_code == 200


@pytest.mark.parametrize("change", [
    {"email": "stranger@example.com"}, {"email_verified": False}, {"aud": "other-app"}, {"nonce": "wrong"},
    {"iss": "https://evil.example"}, {"exp": 1.0}, {"state": "wrong"}])
def test_everyone_else_is_refused(web: TestClient, monkeypatch: pytest.MonkeyPatch, change: dict) -> None:
    assert sign_in(web, monkeypatch, **change).status_code == 403
    assert web.get("/", follow_redirects=False).headers["location"].startswith("/login")


def test_a_callback_without_our_cookie_is_refused(web: TestClient) -> None:
    assert web.get("/auth/google/callback", params={"state": "x", "code": "y"}).status_code == 403


def test_removing_the_invitation_ends_the_session(web: TestClient, container: Container, monkeypatch: pytest.MonkeyPatch) -> None:
    sign_in(web, monkeypatch)
    container.settings.allowed_emails = "b@example.com"
    assert web.get("/how-it-works", follow_redirects=False).status_code == 303
    assert "Continue with Google" in web.get("/login").text  # no redirect loop


def test_the_password_is_off(web: TestClient) -> None:
    r = web.post("/login", data={"username": "pavan", "password": "correct-horse-battery"}, follow_redirects=False)
    assert r.status_code == 200 and "Continue with Google" in r.text and 'name="password"' not in r.text


def test_a_half_finished_setup_is_closed(web: TestClient, container: Container) -> None:
    container.settings.google_client_secret = SecretStr("")
    assert web.get("/auth/google", follow_redirects=False).status_code == 404
    r = web.post("/login", data={"username": "pavan", "password": "correct-horse-battery"}, follow_redirects=False)
    assert r.status_code == 200


def test_never_sends_people_to_another_site(web: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    for bad in ("//evil.example", "https://evil.example", "/\\evil.example"):
        assert 'url=/"' in sign_in(web, monkeypatch, bad).text
        web.post("/logout")
