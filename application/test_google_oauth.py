"""Server-side Google OAuth: refresh, own-account check, fallback when no secret."""
import base64
import json
import time

import pytest

from application import google_oauth as g

PROVIDER = g.GoogleProvider(
    name="google_test",
    label="Test",
    scopes=("https://www.googleapis.com/auth/gmail.readonly",),
    selected_names=frozenset({"gmail"}),
)


def _id_token(email, verified=True):
    body = base64.urlsafe_b64encode(
        json.dumps({"email": email, "email_verified": verified}).encode()
    ).decode().rstrip("=")
    return f"h.{body}.s"


@pytest.fixture
def oauth(monkeypatch):
    store, pending = {}, {}
    monkeypatch.setattr(g, "_client_cache", None)
    monkeypatch.setattr(g, "get_client", lambda: {"client_id": "cid", "client_secret": "sec"})
    monkeypatch.setattr(g, "is_available", lambda: True)
    monkeypatch.setattr(g.oauth_token_store, "get", lambda u, p: store.get((u, p)))
    monkeypatch.setattr(g.oauth_token_store, "put", lambda u, p, d: store.__setitem__((u, p), d))
    monkeypatch.setattr(g.oauth_token_store, "delete", lambda u, p: store.pop((u, p), None))
    monkeypatch.setattr(g.oauth_token_store, "put_pending", lambda p, s, d: pending.__setitem__((p, s), d))
    monkeypatch.setattr(g.oauth_token_store, "pop_pending", lambda p, s: pending.pop((p, s), None))
    monkeypatch.setattr(g, "_utils", lambda: type("U", (), {"sanitize_user_path_segment": staticmethod(lambda u: u)}))
    o = g.GoogleOAuth(PROVIDER)
    o.store, o.pending = store, pending
    return o


def test_refresh_renews_expired_token_and_keeps_refresh_token(oauth, monkeypatch):
    oauth.store[("a@x.com", "google_test")] = {
        "access_token": "old", "refresh_token": "rt", "expires_at": time.time() - 5,
    }
    calls = []
    monkeypatch.setattr(g, "_http_json", lambda url, data: calls.append(data) or
                        {"access_token": "new", "expires_in": 3600})
    assert oauth.get_access_token("a@x.com") == "new"
    assert b"grant_type=refresh_token" in calls[0] and b"refresh_token=rt" in calls[0]
    assert oauth.store[("a@x.com", "google_test")]["refresh_token"] == "rt"


def test_token_inside_skew_window_is_renewed(oauth, monkeypatch):
    # Still valid for 5 min, but a run could outlive it: renew now, not mid-run.
    oauth.store[("a@x.com", "google_test")] = {
        "access_token": "old", "refresh_token": "rt", "expires_at": time.time() + 300,
    }
    monkeypatch.setattr(g, "_http_json", lambda url, data: {"access_token": "new", "expires_in": 3600})
    assert oauth.get_access_token("a@x.com") == "new"


def test_failed_refresh_returns_none_unless_expired_allowed(oauth, monkeypatch):
    oauth.store[("a@x.com", "google_test")] = {
        "access_token": "old", "refresh_token": "rt", "expires_at": time.time() - 5,
    }
    def boom(url, data):
        raise RuntimeError("invalid_grant")
    monkeypatch.setattr(g, "_http_json", boom)
    assert oauth.get_access_token("a@x.com") is None
    assert oauth.get_access_token("a@x.com", allow_expired=True) == "old"


def test_finish_rejects_other_google_account(oauth, monkeypatch):
    url = oauth.start("a@x.com", "https://app/cb")
    state = next(iter(k[1] for k in oauth.pending))
    assert "access_type=offline" in url and "prompt=consent" in url and "code_challenge=" in url
    monkeypatch.setattr(g, "_http_json", lambda u, d: {
        "access_token": "t", "refresh_token": "rt", "expires_in": 3600, "id_token": _id_token("bob@x.com")})
    with pytest.raises(ValueError):
        oauth.finish(state, "code")
    assert ("a@x.com", "google_test") not in oauth.store  # nothing stored


def test_finish_stores_refresh_token_for_own_account(oauth, monkeypatch):
    oauth.start("a@x.com", "https://app/cb")
    state = next(iter(k[1] for k in oauth.pending))
    monkeypatch.setattr(g, "_http_json", lambda u, d: {
        "access_token": "t", "refresh_token": "rt", "expires_in": 3600,
        "id_token": _id_token("A@X.com"), "scope": "s"})
    assert oauth.finish(state, "code") == "a@x.com"
    rec = oauth.store[("a@x.com", "google_test")]
    assert rec["refresh_token"] == "rt" and rec["access_token"] == "t"
    st = oauth.status_for_user("a@x.com")
    assert st["connected"] and st["fresh"] and st["refreshable"]


def test_state_is_single_use(oauth, monkeypatch):
    oauth.start("a@x.com", "https://app/cb")
    state = next(iter(k[1] for k in oauth.pending))
    monkeypatch.setattr(g, "_http_json", lambda u, d: {
        "access_token": "t", "expires_in": 3600, "id_token": _id_token("a@x.com")})
    oauth.finish(state, "c")
    with pytest.raises(ValueError):
        oauth.finish(state, "c")


def test_start_unavailable_without_secret(oauth, monkeypatch):
    monkeypatch.setattr(g, "get_client", lambda: None)
    with pytest.raises(g.GoogleOAuthUnavailable):
        oauth.start("a@x.com", "https://app/cb")


def test_browser_token_without_refresh_is_not_refreshable(oauth):
    oauth.save_access_token("a@x.com", "browser-token", expires_in=3600)
    st = oauth.status_for_user("a@x.com")
    assert st["connected"] and st["refreshable"] is False


# --------------------------------------------------------------- one shared grant
def test_drive_and_gmail_keep_their_own_scopes_and_selection():
    from application import google_drive_auth as d
    from application import google_gmail_auth as m

    assert d.PROVIDER.name == "google_drive" and m.PROVIDER.name == "google_gmail"
    assert all("drive" in s for s in d.DRIVE_SCOPES)
    assert all("gmail" in s for s in m.GMAIL_SCOPES)
    assert d.mcp_selected(["drive"]) and not d.mcp_selected(["gmail"])
    assert m.mcp_selected(["gmail"]) and not m.mcp_selected(["drive"])


def test_existing_drive_browser_token_keeps_working(monkeypatch):
    """A connection made before this change (no refresh token) is still read as-is."""
    from application import google_drive_auth as d

    store = {("a@x.com", "google_drive"): {
        "access_token": "legacy", "expires_at": time.time() + 3000, "scope": "drive.readonly"}}
    monkeypatch.setattr(g.oauth_token_store, "get", lambda u, p: store.get((u, p)))
    monkeypatch.setattr(g, "is_available", lambda: True)
    monkeypatch.setattr(g, "get_client", lambda: {"client_id": "c", "client_secret": "s"})
    # 3000s left is outside the 10 min skew window, so it is used without a refresh call.
    monkeypatch.setattr(g, "_http_json", lambda *a, **k: (_ for _ in ()).throw(AssertionError("no refresh")))
    assert d.get_access_token("a@x.com") == "legacy"
    st = d.status_for_user("a@x.com")
    assert st["connected"] and st["fresh"] and st["refreshable"] is False


KEY = "google_workspace"


@pytest.fixture
def services(oauth):
    from application import google_calendar_auth, google_drive_auth, google_gmail_auth

    return (google_gmail_auth, google_calendar_auth, google_drive_auth)


def _grant(oauth, monkeypatch, service, scopes, refresh="rt", token="shared"):
    service.start("a@x.com", "https://app/cb")
    state = next(iter(k[1] for k in oauth.pending))
    monkeypatch.setattr(g, "_http_json", lambda u, d: {
        "access_token": token, "refresh_token": refresh, "expires_in": 3600,
        "id_token": _id_token("a@x.com"), "scope": " ".join(("openid", *scopes))})
    return service.finish(state, "code")


def test_every_service_requests_all_scopes(oauth, services):
    from urllib.parse import parse_qs, urlparse

    for service in services:
        url = service.start("a@x.com", "https://app/cb")
        requested = set(parse_qs(urlparse(url).query)["scope"][0].split())
        assert requested == {"openid", "email", *g.GMAIL_SCOPES, *g.CALENDAR_SCOPES, *g.DRIVE_SCOPES}
        assert service.status_for_user("a@x.com")["scopes"] == list(g.SHARED_SCOPES)


def test_one_consent_connects_and_disconnects_all(oauth, services, monkeypatch):
    _grant(oauth, monkeypatch, services[1], g.SHARED_SCOPES)
    assert list(oauth.store) == [("a@x.com", KEY)]
    for service in services:
        assert service.get_access_token("a@x.com") == "shared"
        st = service.status_for_user("a@x.com")
        assert st["connected"] and st["fresh"] and st["refreshable"]
    services[2].clear_token("a@x.com")
    assert not oauth.store
    assert not any(s.status_for_user("a@x.com")["connected"] for s in services)


def test_partial_grant_connects_only_covered_services(oauth, services, monkeypatch):
    gmail, calendar, drive = services
    _grant(oauth, monkeypatch, gmail, (*g.CALENDAR_SCOPES, g.DRIVE_SCOPES[0]))
    assert calendar.get_access_token("a@x.com") == "shared"
    for service in (gmail, drive):
        assert service.get_access_token("a@x.com", allow_expired=True) is None
        assert not service.status_for_user("a@x.com")["connected"]


def test_grant_without_any_service_is_rejected(oauth, services, monkeypatch):
    _grant(oauth, monkeypatch, services[0], g.SHARED_SCOPES)
    with pytest.raises(ValueError, match="권한"):
        _grant(oauth, monkeypatch, services[0], (), token="empty")
    assert oauth.store[("a@x.com", KEY)]["access_token"] == "shared"


def test_shared_token_is_refreshed_once(oauth, services, monkeypatch):
    _grant(oauth, monkeypatch, services[0], g.SHARED_SCOPES)
    oauth.store[("a@x.com", KEY)]["expires_at"] = time.time() - 5
    calls = []
    monkeypatch.setattr(g, "_http_json", lambda u, d: calls.append(d) or {
        "access_token": "new", "expires_in": 3600})
    assert [s.get_access_token("a@x.com") for s in services] == ["new"] * 3
    assert len(calls) == 1


def test_legacy_connections_survive_until_covered(oauth, services, monkeypatch):
    gmail, _, drive = services
    legacy = {"access_token": "legacy", "refresh_token": "old", "expires_at": time.time() + 3000}
    oauth.store[("a@x.com", "google_gmail")] = dict(legacy)
    oauth.store[("a@x.com", "google_drive")] = dict(legacy)
    _grant(oauth, monkeypatch, gmail, g.GMAIL_SCOPES)
    assert ("a@x.com", "google_gmail") not in oauth.store
    assert gmail.get_access_token("a@x.com") == "shared"
    assert drive.get_access_token("a@x.com") == "legacy"
    gmail.clear_token("a@x.com")
    assert not oauth.store


def test_browser_fallback_token_is_shared(oauth, services):
    st = services[0].save_access_token(
        "a@x.com", "browser", expires_in=3600, scope=" ".join(g.SHARED_SCOPES))
    assert st["connected"] and not st["refreshable"]
    assert services[2].get_access_token("a@x.com") == "browser"


def test_narrow_browser_token_keeps_renewable_grant(oauth, services, monkeypatch):
    _grant(oauth, monkeypatch, services[0], g.SHARED_SCOPES)
    services[0].save_access_token("a@x.com", "browser", scope=" ".join(g.GMAIL_SCOPES))
    assert services[2].get_access_token("a@x.com") == "shared"
