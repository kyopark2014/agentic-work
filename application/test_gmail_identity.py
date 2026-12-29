"""Gmail connect must use the signed-in user's own Google account."""

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from application import session_cookie
from application.api import routes_auth as r


@pytest.fixture
def client(monkeypatch):
    app = FastAPI()
    app.include_router(r.router)
    monkeypatch.setattr(r, "_google_client_id", lambda: "cid")
    monkeypatch.setattr(r, "local_auth_bypass_enabled", lambda _req: False)
    monkeypatch.setattr(r.allow_list, "is_allowed_user", lambda _u: True)
    monkeypatch.setattr(session_cookie, "get_signing_key", lambda: b"k" * 32)
    saved = {}
    from application import google_gmail_auth

    monkeypatch.setattr(
        google_gmail_auth,
        "save_access_token",
        lambda uid, tok, **kw: saved.setdefault("uid", uid)
        and {"connected": True, "fresh": True, "write": False, "scopes": [], "updated_at": None},
    )
    c = TestClient(app)
    c.cookies.set(r.SESSION_COOKIE, session_cookie.sign_session("alice@x.com"))
    c.saved = saved
    return c


def _profile(monkeypatch, email):
    monkeypatch.setattr(
        r, "verify_google_access_token", lambda t, cid: {"email": email, "sub": "s"}
    )


def test_same_account_connects(client, monkeypatch):
    _profile(monkeypatch, "Alice@X.com")
    res = client.post("/api/session/google-gmail", json={"access_token": "tok"})
    assert res.status_code == 200, res.text
    assert client.saved["uid"] == "alice@x.com"


def test_other_account_rejected_and_not_stored(client, monkeypatch):
    _profile(monkeypatch, "bob@x.com")
    res = client.post("/api/session/google-gmail", json={"access_token": "tok"})
    assert res.status_code == 403
    assert "uid" not in client.saved


def test_legacy_login_payloads_get_410(client):
    for body in ({"credential": "x"}, {"access_token": "x"}):
        assert client.post("/api/session", json=body).status_code == 410


def test_gmail_scopes_and_selection():
    from application import google_gmail_auth as g

    assert any(s.endswith("gmail.modify") for s in g.GMAIL_SCOPES)
    assert any(s.endswith("gmail.compose") for s in g.GMAIL_SCOPES)
    assert g.mcp_selected(["gmail"]) and not g.mcp_selected(["drive"])


def test_route_trusts_google_reported_scopes(client, monkeypatch):
    from application import google_gmail_auth

    seen = {}
    monkeypatch.setattr(
        r, "verify_google_access_token",
        lambda t, cid: {"email": "alice@x.com", "scope": "openid real"},
    )

    def save(uid, tok, **kw):
        seen.update(kw)
        raise ValueError("no scope")

    monkeypatch.setattr(google_gmail_auth, "save_access_token", save)
    res = client.post("/api/session/google-gmail", json={"access_token": "t", "scope": "claimed"})
    assert res.status_code == 400 and seen["scope"] == "openid real"
