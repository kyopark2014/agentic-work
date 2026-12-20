"""wiki MCP servers take the owner from a signed token, not from tool arguments."""

from __future__ import annotations

import base64
import importlib.util
import json
import os
import time

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

HERE = os.path.dirname(os.path.abspath(__file__))


def _load(sub):
    spec = importlib.util.spec_from_file_location(
        f"ci_{sub}", os.path.join(HERE, sub, "caller_identity.py")
    )
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def _b64(b):
    return base64.urlsafe_b64encode(b).decode().rstrip("=")


def _mint(priv, uid, **over):
    claims = {"uid": uid, "aud": "ob-note-vault", "exp": int(time.time()) + 600, **over}
    p = _b64(json.dumps(claims, separators=(",", ":")).encode())
    return f"v1.{p}.{_b64(priv.sign(p.encode()))}"


@pytest.fixture(params=["llm-wiki", "knowledge-wiki", "aws-context"])
def ci(request, monkeypatch):
    priv = Ed25519PrivateKey.generate()
    pub = priv.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    monkeypatch.setenv("USER_TOKEN_PUBKEY", _b64(pub))
    monkeypatch.delenv("USER_TOKEN_MODE", raising=False)
    mod = _load(request.param)
    mod.priv = priv
    return mod


def _as(ci, token):
    ci.set_from_headers({ci.HEADER: token} if token else {})


def test_enforce_is_the_default_once_a_key_is_configured(ci):
    assert ci.mode() == "enforce"


def test_owner_comes_from_the_token_not_the_model(ci):
    _as(ci, _mint(ci.priv, "alice@x.com"))
    assert ci.bind_actor("victim@x.com") == "alice@x.com"
    assert ci.bind_actor("") == "alice@x.com"


def test_no_token_is_refused(ci):
    _as(ci, None)
    with pytest.raises(PermissionError):
        ci.bind_actor("victim@x.com")


@pytest.mark.parametrize("bad", ["garbage", "v1.a.b", ""])
def test_malformed_token_is_refused(ci, bad):
    _as(ci, bad)
    with pytest.raises(PermissionError):
        ci.bind_actor("victim@x.com")


def test_forged_expired_and_wrong_audience_are_refused(ci):
    for tok in (
        _mint(Ed25519PrivateKey.generate(), "alice@x.com"),
        _mint(ci.priv, "alice@x.com", exp=int(time.time()) - 1),
        _mint(ci.priv, "alice@x.com", aud="other"),
        _mint(ci.priv, "alice@x.com", exp=int(time.time()) + 13 * 3600),
    ):
        _as(ci, tok)
        with pytest.raises(PermissionError):
            ci.bind_actor("alice@x.com")


def test_identity_does_not_leak_to_the_next_request(ci):
    _as(ci, _mint(ci.priv, "alice@x.com"))
    assert ci.bind_actor("x") == "alice@x.com"
    _as(ci, None)
    with pytest.raises(PermissionError):
        ci.bind_actor("x")


def test_observe_mode_keeps_legacy_behavior_during_rollout(ci, monkeypatch):
    monkeypatch.setenv("USER_TOKEN_MODE", "observe")
    _as(ci, None)
    assert ci.bind_actor("ksdyb") == "ksdyb"


def test_without_a_key_it_defaults_to_observe(ci, monkeypatch):
    monkeypatch.delenv("USER_TOKEN_PUBKEY")
    assert ci.mode() == "observe"
