"""Invitation links, accounts, and what an invited person may see."""

from __future__ import annotations

import re
from datetime import timedelta

import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from sqlalchemy import select

from stockresearch.container import Container
from stockresearch.db import models as m
from stockresearch.db.session import session_scope
from stockresearch.services import accounts, repo
from stockresearch.web import views
from stockresearch.web.app import create_app

PASSWORD = "a long enough phrase"
OPEN = {"/health", "/login", "/logout", "/join/{token}"}
SENSEX = {"/", "/options", "/options/progress"}


@pytest.fixture()
def app(container: Container):
    return create_app(container)


def browser(app) -> TestClient:
    return TestClient(app, follow_redirects=False)


def first_login(app) -> TestClient:
    b = browser(app)
    assert login(b, "pavan", "correct-horse-battery") == 303
    return b


def login(b: TestClient, name: str, password: str) -> int:
    return b.post("/login", data={"username": name, "password": password}).status_code


def link(by: TestClient, email: str, **extra: str) -> str:
    page = by.post("/people/invite", data={"email": email, **extra})
    found = re.search(r'value="[^"]*(/join/[\w-]+)"', page.text)
    assert found, page.text
    return found.group(1)


def join(app, path: str, password: str = PASSWORD, again: str | None = None) -> tuple[TestClient, int]:
    b = browser(app)
    return b, b.post(path, data={"password": password, "again": password if again is None else again}).status_code


def test_invite_join_and_sign_in_again(app):
    admin = first_login(app)
    path = link(admin, " Friend@Gmail.com ")
    page = browser(app).get(path)
    assert page.status_code == 200 and "friend@gmail.com" in page.text
    friend, code = join(app, path)
    assert code == 303 and friend.get("/options").status_code == 200
    assert login(browser(app), "FRIEND@gmail.com", PASSWORD) == 303
    assert login(browser(app), "friend@gmail.com", "wrong password") == 200


def test_link_works_once(app):
    path = link(first_login(app), "friend@gmail.com")
    assert join(app, path)[1] == 303
    assert browser(app).get(path).status_code == 404
    assert join(app, path, "another long phrase")[1] == 404
    assert login(browser(app), "friend@gmail.com", "another long phrase") == 200


def test_link_expires_is_replaced_and_can_be_cancelled(app, container):
    admin = first_login(app)
    old = link(admin, "friend@gmail.com")
    new = link(admin, "friend@gmail.com")
    assert browser(app).get(old).status_code == 404 and browser(app).get(new).status_code == 200
    with session_scope(container.sessions) as s:
        invite = s.scalars(select(m.Invite)).one()
        invite.expires_at = repo.now_ist() - timedelta(seconds=1)
    assert join(app, new)[1] == 404
    third = link(admin, "friend@gmail.com")
    with session_scope(container.sessions) as s:
        invite_id = s.scalars(select(m.Invite.id)).one()
    assert admin.post(f"/people/invites/{invite_id}/cancel").status_code == 303
    assert browser(app).get(third).status_code == 404


@pytest.mark.parametrize("password, again", [("short", "short"), (PASSWORD, "something different"), ("x" * 201, "x" * 201)])
def test_bad_passwords_do_not_use_up_the_link(app, password, again):
    path = link(first_login(app), "friend@gmail.com")
    assert join(app, path, password, again)[1] == 200
    assert join(app, path)[1] == 303


def test_secrets_are_stored_only_as_fingerprints(app, container):
    path = link(first_login(app), "friend@gmail.com")
    join(app, path)
    with session_scope(container.sessions) as s:
        assert path.rsplit("/", 1)[1] not in s.scalars(select(m.Invite.token_hash)).one()
        assert PASSWORD not in s.scalars(select(m.Account.password_hash)).one()


def test_env_login_stops_once_an_admin_joins_but_not_for_a_viewer(app):
    old = first_login(app)
    join(app, link(old, "friend@gmail.com"))
    assert old.get("/people").status_code == 200
    me, code = join(app, link(old, "me@gmail.com", admin="1"))
    assert code == 303 and me.get("/people").status_code == 200
    assert old.get("/people").headers["location"].startswith("/login")
    assert login(browser(app), "pavan", "correct-horse-battery") == 200


def test_invited_person_reaches_only_the_sensex_pages(app):
    """Goes through every route, so a new page cannot be opened to invited people by accident."""
    friend, _ = join(app, link(first_login(app), "friend@gmail.com"))
    checked = 0
    for route in views.router.routes:
        if not isinstance(route, APIRoute) or route.path in OPEN:
            continue
        path = re.sub(r"\{\w+\}", "1", route.path)
        for method in route.methods:
            r = friend.request(method, path)
            if route.path in SENSEX:
                assert r.status_code == 200, path
            elif method == "GET":
                assert (r.status_code, r.headers.get("location")) == (303, "/options"), path
            else:
                assert r.status_code == 403, path
            assert browser(app).request(method, path).headers["location"].startswith("/login"), path
            checked += 1
    assert checked > 20
    page = friend.get("/options").text
    assert 'href="/holdings"' not in page and 'href="/people"' not in page


def test_removed_person_is_signed_out_at_once_and_can_be_invited_again(app, container):
    admin = first_login(app)
    friend, _ = join(app, link(admin, "friend@gmail.com"))
    with session_scope(container.sessions) as s:
        account_id = s.scalars(select(m.Account.id)).one()
    assert admin.post(f"/people/{account_id}/remove").status_code == 303
    assert friend.get("/options").headers["location"].startswith("/login")
    assert login(browser(app), "friend@gmail.com", PASSWORD) == 200
    assert join(app, link(admin, "friend@gmail.com"), "a brand new phrase")[1] == 303


def test_new_password_link_signs_out_other_devices_and_keeps_the_role(app):
    me, _ = join(app, link(first_login(app), "me@gmail.com", admin="1"))
    again, code = join(app, link(me, "me@gmail.com"), "a brand new phrase")
    assert code == 303 and again.get("/people").status_code == 200
    assert me.get("/people").headers["location"].startswith("/login")


def test_admin_cannot_remove_themself(app, container):
    me, _ = join(app, link(first_login(app), "me@gmail.com", admin="1"))
    with session_scope(container.sessions) as s:
        account_id = s.scalars(select(m.Account.id)).one()
    assert "err=" in me.post(f"/people/{account_id}/remove").headers["location"]
    assert me.get("/people").status_code == 200


def test_other_sites_cannot_invite_or_join(app):
    admin = first_login(app)
    path, evil = link(admin, "friend@gmail.com"), {"origin": "https://evil.example"}
    assert admin.post("/people/invite", data={"email": "x@gmail.com", "admin": "1"}, headers=evil).status_code == 403
    assert browser(app).post(path, data={"password": PASSWORD, "again": PASSWORD}, headers=evil).status_code == 403


@pytest.mark.parametrize("bad", ["", "friend", "a@b", "a b@gmail.com", "<x>@gmail.com"])
def test_bad_addresses_are_refused(container, bad):
    with session_scope(container.sessions) as s, pytest.raises(accounts.AccountError):
        accounts.invite(s, bad)
