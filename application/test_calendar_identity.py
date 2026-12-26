"""Calendar connect must use the signed-in user's own Google account."""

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
    from application import google_calendar_auth

    monkeypatch.setattr(
        google_calendar_auth,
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
    res = client.post("/api/session/google-calendar", json={"access_token": "tok"})
    assert res.status_code == 200, res.text
    assert client.saved["uid"] == "alice@x.com"


def test_other_account_rejected_and_not_stored(client, monkeypatch):
    _profile(monkeypatch, "bob@x.com")
    res = client.post("/api/session/google-calendar", json={"access_token": "tok"})
    assert res.status_code == 403
    assert "uid" not in client.saved


def test_legacy_login_payloads_get_410(client):
    for body in ({"credential": "x"}, {"access_token": "x"}):
        assert client.post("/api/session", json=body).status_code == 410


def test_calendar_scopes_and_selection():
    from application import google_calendar_auth as c

    assert any(x.endswith("calendar.events") for x in c.CALENDAR_SCOPES)
    assert any(x.endswith("calendar.events.readonly") for x in c.CALENDAR_SCOPES)
    assert c.PROVIDER.name == "google_calendar"
    assert c.mcp_selected(["gcalendar"]) and c.mcp_selected(["calendar"]) and c.mcp_selected(["Google-Calendar"])
    assert not c.mcp_selected(["gmail", "drive"])


def test_calendar_token_key_is_separate_from_gmail_and_drive():
    from application import google_calendar_auth as c
    from application import google_drive_auth as d
    from application import google_gmail_auth as m

    assert len({c.PROVIDER.name, d.PROVIDER.name, m.PROVIDER.name}) == 3
