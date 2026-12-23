"""wiki / agentic-work-context MCP servers take the caller from a verified Cognito ID token."""

from __future__ import annotations

import importlib.util
import os
import time

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa

HERE = os.path.dirname(os.path.abspath(__file__))
POOL, REGION, CLIENT = "us-west-2_TEST", "us-west-2", "client-a"
ISS = f"https://cognito-idp.{REGION}.amazonaws.com/{POOL}"
KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
OTHER = rsa.generate_private_key(public_exponent=65537, key_size=2048)


class _Signing:
    def __init__(self, key):
        self.key = key.public_key()


class _FakeJwks:
    def get_signing_key_from_jwt(self, _token):
        return _Signing(KEY)


def _load(sub):
    spec = importlib.util.spec_from_file_location(
        f"ci_{sub}", os.path.join(HERE, sub, "caller_identity.py")
    )
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def _token(key=KEY, **over):
    now = int(time.time())
    claims = {
        "iss": ISS, "aud": CLIENT, "token_use": "id", "email": "Alice@X.com",
        "email_verified": True, "iat": now, "exp": now + 600, **over,
    }
    return jwt.encode({k: v for k, v in claims.items() if v is not None}, key, algorithm="RS256")


@pytest.fixture(params=["llm-wiki", "knowledge-wiki", "agentic-work-context"])
def ci(request, monkeypatch):
    monkeypatch.setenv("COGNITO_USER_POOL_ID", POOL)
    monkeypatch.setenv("COGNITO_REGION", REGION)
    monkeypatch.setenv("COGNITO_ALLOWED_CLIENT_IDS", CLIENT)
    mod = _load(request.param)
    monkeypatch.setattr(mod, "_client", lambda *_: _FakeJwks())
    return mod


def _as(ci, token):
    ci.set_from_headers({"authorization": f"Bearer {token}"} if token else {})


def test_owner_comes_from_the_token_not_the_model(ci):
    _as(ci, _token())
    assert ci.bind_actor("victim@x.com") == "alice@x.com"
    assert ci.bind_actor("") == "alice@x.com"


@pytest.mark.parametrize(
    "make",
    [
        lambda: _token(aud="other"),
        lambda: _token(token_use="access"),
        lambda: _token(email_verified=False),
        lambda: _token(iss="https://evil.example"),
        lambda: _token(exp=int(time.time()) - 10),
        lambda: _token(key=OTHER),
        lambda: "garbage",
        lambda: None,
    ],
)
def test_missing_or_invalid_token_is_refused(ci, make):
    _as(ci, make())
    with pytest.raises(PermissionError):
        ci.bind_actor("alice@x.com")


def test_old_vaultuser_header_is_not_accepted(ci):
    ci.set_from_headers({"x-amzn-bedrock-agentcore-runtime-custom-vault-token": "v1.a.b"})
    with pytest.raises(PermissionError):
        ci.bind_actor("alice@x.com")
