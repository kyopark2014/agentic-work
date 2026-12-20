"""Signer (agentic-work) <-> verifier (ob-note) round trip and forgery cases."""
import base64, hashlib, hmac, importlib, os, sys, time, json
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

os.environ["SESSION_SIGNING_KEY"] = "test-agentic-work-key"
from application import session_cookie
session_cookie.reset_signing_key_cache()
from application import runtime_identity as ri

# ob-note verifier lives in a different package of the same name -> load by path
import importlib.util
spec = importlib.util.spec_from_file_location(
    "vut", os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "ob-note", "application", "vault_user_token.py"))
vut = importlib.util.module_from_spec(spec); spec.loader.exec_module(vut)
os.environ["VAULT_USER_TOKEN_PUBKEY"] = ri.public_key_b64()

def test_roundtrip():
    t = ri.mint_vault_token("alice@x.com")
    assert vut.verify_token(t) == "alice@x.com"
    assert vut.verify_authorization(f"VaultUser {t}") == "alice@x.com"

def test_wrong_key_rejected():
    os.environ["SESSION_SIGNING_KEY"] = "attacker-key"
    session_cookie.reset_signing_key_cache()
    forged = ri.mint_vault_token("victim@x.com")
    os.environ["SESSION_SIGNING_KEY"] = "test-agentic-work-key"
    session_cookie.reset_signing_key_cache()
    assert vut.verify_token(forged) is None

def test_tampered_uid_rejected():
    t = ri.mint_vault_token("alice@x.com")
    v, p, s = t.split(".")
    pad = "=" * (-len(p) % 4)
    claims = json.loads(base64.urlsafe_b64decode(p + pad))
    claims["uid"] = "bob@x.com"
    p2 = base64.urlsafe_b64encode(json.dumps(claims, separators=(",", ":")).encode()).decode().rstrip("=")
    assert vut.verify_token(f"{v}.{p2}.{s}") is None

def test_expired_and_overlong_rejected():
    assert vut.verify_token(ri.mint_vault_token("a@x.com", max_age_seconds=-5)) is None
    assert vut.verify_token(ri.mint_vault_token("a@x.com", max_age_seconds=13 * 3600)) is None

def test_runtime_identity_token_not_replayable_as_vault_token():
    t = ri.mint("alice@x.com", "sid-1")
    assert vut.verify_token(t) is None

def test_no_pubkey_fails_closed():
    t = ri.mint_vault_token("alice@x.com")
    os.environ.pop("VAULT_USER_TOKEN_PUBKEY")
    try:
        assert vut.verify_token(t) is None
    finally:
        os.environ["VAULT_USER_TOKEN_PUBKEY"] = ri.public_key_b64()

def test_shared_hmac_cannot_forge():
    secret = b"shared-vault-agent-token"
    payload = base64.urlsafe_b64encode(json.dumps({"uid":"victim@x.com","exp":int(time.time())+60,"aud":"ob-note-vault"}).encode()).decode().rstrip("=")
    sig = base64.urlsafe_b64encode(hmac.new(secret, payload.encode(), hashlib.sha256).digest()).decode().rstrip("=")
    assert vut.verify_token(f"v1.{payload}.{sig}") is None
