#!/usr/bin/env python3
"""Cognito (Google federation) setup for agentic-work and ob-note. Idempotent.

Creates/updates, then writes cognito_* keys to application/config.json:
  1. Cognito user pool (email sign-in, no self sign-up)
  2. Google identity provider (needs the Google OAuth *web* client secret)
  3. Hosted UI domain prefix
  4. Public app clients (Authorization Code + PKCE): one for agentic-work, one for
     ob-note (each with its own callback URL)
  5. Writes cognito_* to ob-note/config.json too, so ob-note and use-vault
     (CUSTOM_JWT runtime) trust this pool. agent-gateway stays AWS_IAM.

Run automatically by installer.py (skipped when already configured).
Manual usage:
  GOOGLE_CLIENT_SECRET=... python3 scripts/setup_cognito_gateway.py [--dry-run]

Manual step: add  https://<domain>.auth.<region>.amazoncognito.com/oauth2/idpresponse
to "Authorized redirect URIs" of the Google OAuth client.

agent-gateway is NOT touched: it keeps AWS_IAM inbound auth.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

import boto3
from botocore.exceptions import ClientError

ROOT = Path(__file__).resolve().parent.parent
CONFIG_PATH = ROOT / "application" / "config.json"
GATEWAY_NAME = "agent-gateway"


def load() -> dict:
    return json.loads(CONFIG_PATH.read_text(encoding="utf-8"))


def save(cfg: dict) -> None:
    CONFIG_PATH.write_text(json.dumps(cfg, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def ensure_pool(idp, name: str, dry: bool) -> str:
    for page in idp.get_paginator("list_user_pools").paginate(MaxResults=60):
        for p in page["UserPools"]:
            if p["Name"] == name:
                print(f"  user pool exists: {p['Id']}")
                return p["Id"]
    print(f"  creating user pool {name}")
    if dry:
        return "DRY_RUN_POOL"
    r = idp.create_user_pool(
        PoolName=name,
        UsernameAttributes=["email"],
        AutoVerifiedAttributes=["email"],
        AdminCreateUserConfig={"AllowAdminCreateUserOnly": True},
        Schema=[{"Name": "email", "Required": True, "Mutable": True}],
    )
    return r["UserPool"]["Id"]


def ensure_google_idp(idp, pool_id: str, google_id: str, google_secret: str, dry: bool) -> None:
    details = {
        "client_id": google_id,
        "client_secret": google_secret,
        "authorize_scopes": "openid email profile",
    }
    # email_verified must be mapped: Cognito otherwise stores "false" for federated
    # users, and the apps (rightly) refuse unverified emails.
    mapping = {
        "email": "email",
        "email_verified": "email_verified",
        "name": "name",
        "picture": "picture",
        "username": "sub",
    }
    try:
        idp.describe_identity_provider(UserPoolId=pool_id, ProviderName="Google")
        print("  Google IdP exists -> updating")
        if not dry:
            idp.update_identity_provider(
                UserPoolId=pool_id,
                ProviderName="Google",
                ProviderDetails=details,
                AttributeMapping=mapping,
            )
    except ClientError as e:
        if e.response["Error"]["Code"] != "ResourceNotFoundException":
            raise
        print("  creating Google IdP")
        if not dry:
            idp.create_identity_provider(
                UserPoolId=pool_id,
                ProviderName="Google",
                ProviderType="Google",
                ProviderDetails=details,
                AttributeMapping=mapping,
            )


def ensure_domain(idp, pool_id: str, prefix: str, dry: bool) -> str:
    d = idp.describe_user_pool(UserPoolId=pool_id)["UserPool"].get("Domain") if pool_id != "DRY_RUN_POOL" else None
    if d:
        print(f"  domain exists: {d}")
        return d
    print(f"  creating domain {prefix}")
    if not dry:
        idp.create_user_pool_domain(UserPoolId=pool_id, Domain=prefix)
    return prefix


def ensure_client(
    idp,
    pool_id: str,
    name: str,
    callback: str,
    dry: bool,
    *,
    callbacks: list[str] | None = None,
    logouts: list[str] | None = None,
) -> str:
    kwargs = dict(
        ClientName=name,
        GenerateSecret=False,
        SupportedIdentityProviders=["Google"],
        CallbackURLs=callbacks
        or [callback, "http://localhost:8000/api/session/cognito/callback"],
        LogoutURLs=logouts or [callback.rsplit("/api/", 1)[0] + "/"],
        AllowedOAuthFlows=["code"],
        AllowedOAuthFlowsUserPoolClient=True,
        AllowedOAuthScopes=["openid", "email", "profile"],
        ExplicitAuthFlows=["ALLOW_REFRESH_TOKEN_AUTH"],
        PreventUserExistenceErrors="ENABLED",
        RefreshTokenValidity=30,
        AccessTokenValidity=60,
        IdTokenValidity=60,
        TokenValidityUnits={"AccessToken": "minutes", "IdToken": "minutes", "RefreshToken": "days"},
    )
    if pool_id != "DRY_RUN_POOL":
        for page in idp.get_paginator("list_user_pool_clients").paginate(UserPoolId=pool_id, MaxResults=60):
            for c in page["UserPoolClients"]:
                if c["ClientName"] == name:
                    print(f"  app client exists -> updating: {c['ClientId']}")
                    if not dry:
                        # GenerateSecret is create-only; update rejects it.
                        update_kwargs = {k: v for k, v in kwargs.items() if k != "GenerateSecret"}
                        idp.update_user_pool_client(
                            UserPoolId=pool_id, ClientId=c["ClientId"], **update_kwargs
                        )
                    return c["ClientId"]
    print(f"  creating app client {name}")
    if dry:
        return "DRY_RUN_CLIENT"
    return idp.create_user_pool_client(UserPoolId=pool_id, **kwargs)["UserPoolClient"]["ClientId"]


GCP_CONSOLE_URL = "https://console.cloud.google.com/"
GCP_CREDENTIALS_URL = "https://console.cloud.google.com/apis/credentials"
GCP_CONSENT_URL = "https://console.cloud.google.com/auth/overview"


def print_google_guide(redirect_uri: str, origins: list[str]) -> None:
    """Explain how to obtain the Google OAuth web client ID and secret."""
    print(
        f"""
==================== Google OAuth client 준비 가이드 ====================
Cognito 로그인에는 Google OAuth '웹 애플리케이션' 클라이언트의 ID와 secret이 필요합니다.

1. Google Cloud Console 로그인 : {GCP_CONSOLE_URL}
2. 프로젝트 선택/생성 후 OAuth 동의 화면 구성 : {GCP_CONSENT_URL}
   (User Type: 외부/내부, 앱 이름·지원 이메일 입력, 필요 시 테스트 사용자 추가)
3. 사용자 인증 정보 : {GCP_CREDENTIALS_URL}
   + 사용자 인증 정보 만들기 > OAuth 클라이언트 ID > 애플리케이션 유형: 웹 애플리케이션
4. '승인된 리디렉션 URI'에 아래 값을 추가 (Cognito가 Google로 보내는 주소):
     {redirect_uri}
5. (Drive 연동을 쓰면) '승인된 JavaScript 원본'에 추가:
     {chr(10).join("     " + o for o in origins).strip()}
6. 생성 후 표시되는 '클라이언트 ID'와 '클라이언트 보안 비밀번호'를 확인합니다.
   - 클라이언트 ID  -> application/config.json 의 google_client_id
   - 클라이언트 secret -> 환경변수 GOOGLE_CLIENT_SECRET 또는 설치 중 입력
     (입력값은 Secrets Manager <project>/google-oauth-client 에 저장됩니다)
========================================================================
"""
)


def _prompt_google_client_id() -> str:
    if not sys.stdin.isatty():
        sys.exit("google_client_id is missing in application/config.json (see guide above)")
    value = input("Google OAuth client ID: ").strip()
    if not value:
        sys.exit("Google OAuth client ID is required")
    return value


def _load_google_secret(sm, project: str, google_id: str, dry: bool, interactive: bool) -> tuple[str, str]:
    """Return (client_id, client_secret): env > Secrets Manager > prompt (stored)."""
    secret = os.environ.get("GOOGLE_CLIENT_SECRET", "")
    if secret:
        return google_id, secret
    secret_id = f"{project}/google-oauth-client"
    try:
        val = json.loads(sm.get_secret_value(SecretId=secret_id)["SecretString"])
        return val.get("client_id") or google_id, val["client_secret"]
    except ClientError as e:
        if e.response["Error"]["Code"] != "ResourceNotFoundException":
            raise
    if dry:
        return google_id, ""
    if not (interactive and sys.stdin.isatty()):
        sys.exit(
            f"Google client secret not found ({secret_id}); set GOOGLE_CLIENT_SECRET "
            "(see the Google OAuth guide above)"
        )
    import getpass

    secret = getpass.getpass("Google OAuth web client secret (stored in Secrets Manager): ").strip()
    if not secret:
        sys.exit("Google client secret is required")
    sm.create_secret(
        Name=secret_id,
        SecretString=json.dumps({"client_id": google_id, "client_secret": secret}),
    )
    print(f"  stored Google client secret in {secret_id}")
    return google_id, secret


def is_configured(cfg: dict, ob_cfg: dict, idp, skills_cfg: dict | None = None) -> bool:
    """True when the pool exists and both configs already carry cognito_* keys."""
    keys = ("cognito_user_pool_id", "cognito_client_id", "cognito_domain")
    if not all(cfg.get(k) for k in keys):
        return False
    if ob_cfg.get("sharing_url") and not all(ob_cfg.get(k) for k in keys):
        return False
    if skills_cfg is not None and not all(skills_cfg.get(k) for k in keys):
        return False
    try:
        idp.describe_user_pool(UserPoolId=cfg["cognito_user_pool_id"])
    except ClientError:
        return False
    return True


def setup(dry_run: bool = False, ob_note_dir: str | None = None, agent_skills_dir: str | None = None, *,
          skip_if_done: bool = False,
          interactive: bool = False, config_path: Path | None = None) -> bool:
    """Create/update Cognito federation. Returns False when skipped as already done."""
    global CONFIG_PATH
    if config_path:
        CONFIG_PATH = Path(config_path)
    cfg = load()
    project = cfg["projectName"]
    region = cfg.get("region", "us-west-2")
    google_id = (cfg.get("google_client_id") or "").strip()
    ob_cfg_path = Path(ob_note_dir or ROOT.parent / "ob-note") / "config.json"
    ob_cfg = json.loads(ob_cfg_path.read_text(encoding="utf-8")) if ob_cfg_path.exists() else {}
    skills_cfg_path = Path(agent_skills_dir or ROOT.parent / "agent-skills") / "application" / "config.json"
    skills_cfg = (
        json.loads(skills_cfg_path.read_text(encoding="utf-8"))
        if skills_cfg_path.exists()
        else None
    )
    idp = boto3.client("cognito-idp", region_name=region)

    if skip_if_done and is_configured(cfg, ob_cfg, idp, skills_cfg):
        print(f"Cognito already configured ({cfg['cognito_user_pool_id']}) - skipping setup")
        return False

    sm = boto3.client("secretsmanager", region_name=region)
    domain_prefix = f"{project}-{cfg['accountId']}"[:63].lower()
    redirect_uri = f"https://{domain_prefix}.auth.{region}.amazoncognito.com/oauth2/idpresponse"
    origins = [u for u in (cfg.get("sharing_url"), ob_cfg.get("sharing_url")) if u]
    secret_exists = True
    if not os.environ.get("GOOGLE_CLIENT_SECRET"):
        try:
            sm.describe_secret(SecretId=f"{project}/google-oauth-client")
        except ClientError as e:
            if e.response["Error"]["Code"] != "ResourceNotFoundException":
                raise
            secret_exists = False
    if not google_id or not (secret_exists or os.environ.get("GOOGLE_CLIENT_SECRET")):
        print_google_guide(redirect_uri, origins)
    if not google_id:
        google_id = _prompt_google_client_id()
        if not dry_run:
            cfg["google_client_id"] = google_id
            save(cfg)
    google_id, secret = _load_google_secret(sm, project, google_id, dry_run, interactive)
    callback = cfg["sharing_url"].rstrip("/") + "/api/session/cognito/callback"
    ob_callback = (ob_cfg.get("sharing_url") or "").rstrip("/") + "/api/session/cognito/callback"

    print("[1/4] user pool")
    pool_id = ensure_pool(idp, f"{project}-users", dry_run)
    print("[2/4] Google IdP")
    ensure_google_idp(idp, pool_id, google_id, secret, dry_run)
    print("[3/4] hosted UI domain")
    domain = ensure_domain(idp, pool_id, domain_prefix, dry_run)
    print("[4/4] app client")
    client_id = ensure_client(idp, pool_id, f"{project}-web", callback, dry_run)
    ob_client_id = ""
    if ob_cfg.get("sharing_url"):
        ob_client_id = ensure_client(idp, pool_id, "ob-note-web", ob_callback, dry_run)
    else:
        print("  ob-note sharing_url missing -> skipping ob-note app client")

    skills_client_id = ""
    if skills_cfg is not None:
        # agent-skills runs locally on :8501 and may also be served from sharing_url.
        sk_callbacks = ["http://localhost:8501/api/session/cognito/callback"]
        sk_logouts = ["http://localhost:8501/"]
        sk_url = (skills_cfg.get("sharing_url") or "").rstrip("/")
        if sk_url.startswith("https://"):
            sk_callbacks.append(f"{sk_url}/api/session/cognito/callback")
            sk_logouts.append(f"{sk_url}/")
        skills_client_id = ensure_client(
            idp, pool_id, "agent-skills-web", sk_callbacks[0], dry_run,
            callbacks=sk_callbacks, logouts=sk_logouts,
        )

    full_domain = f"{domain}.auth.{region}.amazoncognito.com"
    print(f"\nGoogle redirect URI to register: https://{full_domain}/oauth2/idpresponse")

    # Every app client whose ID tokens the JWT-protected MCP runtimes must accept.
    all_clients = [c for c in (ob_client_id, client_id, skills_client_id) if c]

    if not dry_run:
        cfg.update(
            cognito_user_pool_id=pool_id,
            cognito_region=region,
            cognito_domain=full_domain,
            cognito_client_id=client_id,
            cognito_allowed_client_ids=all_clients,
        )
        save(cfg)
        print(f"wrote cognito_* to {CONFIG_PATH}")
        if ob_client_id:
            ob_cfg.update(
                cognito_user_pool_id=pool_id,
                cognito_region=region,
                cognito_domain=full_domain,
                cognito_client_id=ob_client_id,
                cognito_allowed_client_ids=all_clients,
            )
            ob_cfg_path.write_text(json.dumps(ob_cfg, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
            print(f"wrote cognito_* to {ob_cfg_path}")
        if skills_client_id and skills_cfg is not None:
            skills_cfg.update(
                cognito_user_pool_id=pool_id,
                cognito_region=region,
                cognito_domain=full_domain,
                cognito_client_id=skills_client_id,
                cognito_allowed_client_ids=all_clients,
            )
            skills_cfg_path.write_text(
                json.dumps(skills_cfg, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
            )
            print(f"wrote cognito_* to {skills_cfg_path}")
    print(
        f"agentic-work client: {client_id}  ob-note client: {ob_client_id or '-'}  "
        f"agent-skills client: {skills_client_id or '-'}"
    )
    return True


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--skip-if-done", action="store_true")
    ap.add_argument(
        "--ob-note-dir",
        default=str(ROOT.parent / "ob-note"),
        help="ob-note checkout whose config.json receives the cognito_* values",
    )
    ap.add_argument(
        "--agent-skills-dir",
        default=str(ROOT.parent / "agent-skills"),
        help="agent-skills checkout whose application/config.json receives the cognito_* values",
    )
    args = ap.parse_args()
    setup(args.dry_run, args.ob_note_dir, args.agent_skills_dir, skip_if_done=args.skip_if_done, interactive=True)


if __name__ == "__main__":
    main()
