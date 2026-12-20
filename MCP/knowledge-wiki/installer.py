#!/usr/bin/env python3
"""
Unified installation script for knowledge-wiki MCP (AgentCore Runtime, IAM auth).

Sequentially: IAM role → Docker/ECR → AgentCore runtime (+ resource policy).
Format follows ob-note/MCP/use-vault installer.

Prerequisites:
  - knowledge-wiki ``application/config.json`` with region/accountId
  - Docker + AWS CLI
  - ``knowledge_wiki_api_url`` (or reachable host) for Runtime HTTP mode / distill

Usage:
  cd MCP/knowledge-wiki && python installer.py
  # or from knowledge-wiki root:
  python installer.py --knowledge-wiki-only
"""

from __future__ import annotations

import base64
import json
import logging
import os
import shutil
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

import boto3
from botocore.exceptions import ClientError, NoCredentialsError

logging.basicConfig(
    level=logging.INFO,
    format="%(filename)s:%(lineno)d | %(message)s",
    handlers=[logging.StreamHandler(sys.stderr)],
)
logger = logging.getLogger("knowledge-wiki-installer")

script_dir = os.path.dirname(os.path.abspath(__file__))
config_path = os.path.join(script_dir, "config.json")
_repo_root = Path(script_dir).resolve().parents[1]
parent_config_path = str(_repo_root / "application" / "config.json")
langgraph_config_path = str(_repo_root / "runtime_agent" / "langgraph" / "config.json")

MCP_DESCRIPTION = "knowledge-wiki knowledge-wiki Streamable HTTP MCP"
RUNTIME_PREFIX = "knowledge_wiki"
ROLE_SLUG = "knowledge-wiki-mcp"
CONFIG_PREFIX = "knowledge_wiki_mcp"


def load_config() -> dict[str, Any]:
    """Load package config.json; bootstrap from application/config.json if needed."""
    config: dict[str, Any] = {}
    try:
        with open(config_path, "r", encoding="utf-8") as f:
            loaded = json.load(f)
            if isinstance(loaded, dict):
                config = loaded
    except Exception as e:
        print(f"Failed to parse local config.json: {e}")
        config = {}

    parent: dict[str, Any] = {}
    if os.path.isfile(parent_config_path):
        try:
            with open(parent_config_path, "r", encoding="utf-8") as f:
                data = json.load(f)
                if isinstance(data, dict):
                    parent = data
        except Exception as e:
            print(f"Warning: failed to read parent config.json: {e}")

    # Prefer parent for AWS identity / wiki API URL when local is incomplete
    if parent:
        config.setdefault(
            "projectName",
            parent.get("projectName") or parent.get("project_name") or "knowledge-wiki",
        )
        config.setdefault("region", parent.get("region") or "us-west-2")
        if parent.get("accountId"):
            config["accountId"] = parent["accountId"]
        sharing = (parent.get("sharing_url") or "").strip()
        if sharing:
            config.setdefault("sharing_url", sharing)
        api = (
            (parent.get("knowledge_wiki_api_url") or "").strip()
            or (config.get("knowledge_wiki_api_url") or "").strip()
            or sharing
        )
        if api:
            config.setdefault("knowledge_wiki_api_url", api.rstrip("/"))
        if parent.get("s3_bucket"):
            config.setdefault("s3_bucket", parent["s3_bucket"])
        if parent.get("region"):
            config["region"] = parent["region"]

    # Local aliases
    if config.get("project_name") and not config.get("projectName"):
        config["projectName"] = config["project_name"]
    if config.get("projectName") and not config.get("project_name"):
        config["project_name"] = config["projectName"]

    if not config.get("region") or not config.get("accountId"):
        session = boto3.Session()
        config.setdefault("region", session.region_name or "us-west-2")
        try:
            sts = boto3.client("sts", region_name=config["region"])
            config["accountId"] = sts.get_caller_identity()["Account"]
        except Exception as e:
            print(f"Warning: could not resolve accountId: {e}")

    config.setdefault("projectName", "knowledge-wiki")
    config.setdefault("project_name", config["projectName"])
    if not config.get("knowledge_wiki_api_url"):
        # Runtime needs a publicly reachable FastAPI host for distill/HTTP reads.
        # Local default is fine for package config bootstrap only.
        fallback = (config.get("sharing_url") or "").strip().rstrip("/")
        config["knowledge_wiki_api_url"] = fallback or "http://127.0.0.1:8501"
    config.setdefault(
        "knowledge_wiki_default_actor_id",
        "kyopark2014@gmail.com",
    )

    save_config_file(config)
    return config


def save_config_file(config: dict[str, Any]) -> None:
    with open(config_path, "w", encoding="utf-8") as f:
        json.dump(config, f, indent=2, ensure_ascii=False)
        f.write("\n")


def update_config(key: str, value: Any) -> bool:
    try:
        config = load_config()
        config[key] = value
        save_config_file(config)
        return True
    except Exception as e:
        print(f"Error updating config: {e}")
        return False


def _mirror_mcp_keys(path: str, config: dict[str, Any]) -> None:
    if not os.path.isfile(path):
        print(f"Config not found (skip sync): {path}")
        return
    with open(path, "r", encoding="utf-8") as f:
        parent = json.load(f)
    if not isinstance(parent, dict):
        return
    parent[f"{CONFIG_PREFIX}_runtime_arn"] = config.get("agent_runtime_arn")
    parent[f"{CONFIG_PREFIX}_url"] = config.get("knowledge_wiki_mcp_url") or config.get(
        "mcp_url"
    )
    parent[f"{CONFIG_PREFIX}_role"] = config.get("agent_runtime_role")
    parent[f"{CONFIG_PREFIX}_ecr_repository"] = config.get("ecr_repository")
    parent[f"{CONFIG_PREFIX}_image_tag"] = config.get("latest_image_tag")
    parent[f"{CONFIG_PREFIX}_region"] = config.get("region")
    # Prefer AgentCore Runtime URL over local :8011 after deploy.
    parent["knowledge_wiki_local"] = False
    if config.get("knowledge_wiki_api_url"):
        parent["knowledge_wiki_api_url"] = config["knowledge_wiki_api_url"]
    with open(path, "w", encoding="utf-8") as f:
        json.dump(parent, f, indent=2, ensure_ascii=False)
        f.write("\n")
    print(f"✓ Synced MCP keys to {path}")


def sync_parent_config(config: dict[str, Any]) -> None:
    """Mirror knowledge-wiki MCP keys into application + langgraph configs."""
    for path in (parent_config_path, langgraph_config_path):
        try:
            _mirror_mcp_keys(path, config)
        except Exception as e:
            print(f"Warning: failed to sync {path}: {e}")


def mcp_runtime_url(agent_runtime_arn: str, region: str) -> str:
    encoded = agent_runtime_arn.replace(":", "%3A").replace("/", "%2F")
    return (
        f"https://bedrock-agentcore.{region}.amazonaws.com/runtimes/"
        f"{encoded}/invocations?qualifier=DEFAULT"
    )


def runtime_repository_name(config: dict[str, Any]) -> str:
    """ECR / Agent Runtime name: fixed ``knowledge_wiki`` (no project suffix)."""
    return RUNTIME_PREFIX.replace("-", "_")


def role_name_for(config: dict[str, Any]) -> str:
    project = (config.get("projectName") or "knowledge-wiki").strip() or "knowledge-wiki"
    region = config.get("region") or "us-west-2"
    name = f"role-{ROLE_SLUG}-for-{project}-{region}"
    if len(name) > 64:
        name = f"role-uv-mcp-{project[:20]}-{region}"[:64]
    return name


def knowledge_wiki_api_url(config: dict[str, Any]) -> str:
    return (
        (config.get("knowledge_wiki_api_url") or config.get("sharing_url") or "")
        .strip()
        .rstrip("/")
        or "http://127.0.0.1:8501"
    )


def user_token_public_key(config: dict[str, Any]) -> str:
    """Ed25519 PUBLIC key that verifies the ECS-minted per-user token.

    Derived exactly like application/runtime_identity.py; only the public half
    reaches this runtime, so it can verify but never mint a token.
    """
    import base64
    import hashlib
    import hmac

    try:
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

        project = config.get("projectName") or "agentcore"
        secret = boto3.client(
            "secretsmanager", region_name=config["region"]
        ).get_secret_value(SecretId=f"{project}/session-signing-key")["SecretString"]
        seed = hmac.new(
            secret.strip().encode("utf-8"),
            b"runtime-identity/ed25519/v1",
            hashlib.sha256,
        ).digest()
        raw = Ed25519PrivateKey.from_private_bytes(seed).public_key().public_bytes(
            serialization.Encoding.Raw, serialization.PublicFormat.Raw
        )
        return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")
    except Exception as exc:
        print(f"Warning: user token public key not derived: {exc}")
        return ""


USER_TOKEN_HEADER = "X-Amzn-Bedrock-AgentCore-Runtime-Custom-Vault-Token"
REQUEST_HEADER_CONFIGURATION = {"requestHeaderAllowlist": [USER_TOKEN_HEADER]}


def _user_token_env(config: dict[str, Any]) -> dict[str, str]:
    pub = user_token_public_key(config)
    # No key -> the server stays in observe mode (it cannot verify anything).
    return {"USER_TOKEN_PUBKEY": pub} if pub else {}


def runtime_environment_variables(config: dict[str, Any]) -> dict[str, str]:
    """AgentCore Runtime env: S3-backed wiki reads (no public FastAPI required)."""
    aws_region = config["region"]
    s3_bucket = (config.get("s3_bucket") or "").strip()
    env_vars: dict[str, str] = {
        "AWS_REGION": aws_region,
        "AWS_DEFAULT_REGION": aws_region,
        "PROJECT_NAME": config.get("projectName") or "knowledge-wiki",
        "SESSION_STORAGE_DIR": "/tmp/knowledge-wiki-session",
    }
    if s3_bucket:
        env_vars["S3_BUCKET"] = s3_bucket
        env_vars["KNOWLEDGE_WIKI_S3_BUCKET"] = s3_bucket
    api = knowledge_wiki_api_url(config)
    if api and "127.0.0.1" not in api and "localhost" not in api:
        # CloudFront/static CDN is not a wiki API — skip unless clearly an app URL.
        if "cloudfront.net" not in api.lower():
            env_vars["KNOWLEDGE_WIKI_API_URL"] = api
    env_vars.update(_user_token_env(config))
    return env_vars


# ============================================================================
# IAM
# ============================================================================


def create_trust_policy_for_bedrock(config: dict[str, Any]) -> dict[str, Any]:
    account_id = config["accountId"]
    return {
        "Version": "2012-10-17",
        "Statement": [
            {
                "Effect": "Allow",
                "Principal": {"Service": "bedrock-agentcore.amazonaws.com"},
                "Action": "sts:AssumeRole",
            },
            {
                "Effect": "Allow",
                "Principal": {"AWS": f"arn:aws:iam::{account_id}:root"},
                "Action": "sts:AssumeRole",
            },
        ],
    }


def inline_policy_document(config: dict[str, Any]) -> dict[str, Any]:
    region = config["region"]
    account_id = config["accountId"]
    s3_bucket = (config.get("s3_bucket") or "").strip()
    statements: list[dict[str, Any]] = [
        {
            "Sid": "EcrPull",
            "Effect": "Allow",
            "Action": [
                "ecr:GetAuthorizationToken",
                "ecr:BatchGetImage",
                "ecr:GetDownloadUrlForLayer",
                "ecr:BatchCheckLayerAvailability",
                "ecr:DescribeImages",
                "ecr:DescribeRepositories",
            ],
            "Resource": ["*"],
        },
        {
            "Sid": "CloudWatchLogs",
            "Effect": "Allow",
            "Action": [
                "logs:CreateLogGroup",
                "logs:CreateLogStream",
                "logs:PutLogEvents",
                "logs:DescribeLogGroups",
                "logs:DescribeLogStreams",
            ],
            "Resource": [
                f"arn:aws:logs:{region}:{account_id}:log-group:/aws/bedrock-agentcore/*",
                f"arn:aws:logs:{region}:{account_id}:log-group:/aws/bedrock-agentcore/*:log-stream:*",
            ],
        },
        {
            "Sid": "CloudWatchMetrics",
            "Effect": "Allow",
            "Action": [
                "cloudwatch:PutMetricData",
                "xray:PutTraceSegments",
                "xray:PutTelemetryRecords",
            ],
            "Resource": ["*"],
        },
    ]
    if s3_bucket:
        statements.append(
            {
                "Sid": "OptionalConfigRead",
                "Effect": "Allow",
                "Action": ["s3:GetObject", "s3:ListBucket"],
                "Resource": [
                    f"arn:aws:s3:::{s3_bucket}",
                    f"arn:aws:s3:::{s3_bucket}/*",
                ],
            }
        )
    return {"Version": "2012-10-17", "Statement": statements}


def create_bedrock_agentcore_role(config: dict[str, Any]) -> Optional[str]:
    """Create/update execution role with inline policy (create_mcp parity)."""
    iam = boto3.client("iam")
    name = role_name_for(config)
    trust = create_trust_policy_for_bedrock(config)
    policy = inline_policy_document(config)
    policy_name = (
        f"{ROLE_SLUG}-inline-for-{config.get('projectName') or 'knowledge-wiki'}"[:128]
    )

    try:
        try:
            existing = iam.get_role(RoleName=name)
            role_arn = existing["Role"]["Arn"]
            print(f"Existing role found: {role_arn}")
            iam.update_assume_role_policy(
                RoleName=name,
                PolicyDocument=json.dumps(trust),
            )
            print("✓ Trust policy updated")
        except iam.exceptions.NoSuchEntityException:
            resp = iam.create_role(
                RoleName=name,
                AssumeRolePolicyDocument=json.dumps(trust),
                Description="Execution role for knowledge-wiki MCP AgentCore Runtime",
            )
            role_arn = resp["Role"]["Arn"]
            print(f"✓ New role created: {role_arn}")

        iam.put_role_policy(
            RoleName=name,
            PolicyName=policy_name,
            PolicyDocument=json.dumps(policy),
        )
        print(f"✓ Inline policy attached: {policy_name}")
        return role_arn
    except Exception as e:
        print(f"Role creation failed: {e}")
        return None


def create_iam_policies() -> bool:
    print(f"\n{'=' * 60}")
    print("Creating IAM policies and roles")
    print(f"{'=' * 60}")

    try:
        config = load_config()

        print("\n1. Creating Bedrock AgentCore role...")
        role_arn = create_bedrock_agentcore_role(config)
        if not role_arn:
            return False

        print("\n2. Updating configuration...")
        update_config("agent_runtime_role", role_arn)
        print(f"✓ agent_runtime_role = {role_arn}")

        print("\nWaiting 12s for IAM role propagation…")
        time.sleep(12)

        print("\n✓ IAM policies and roles creation completed")
        return True
    except Exception as e:
        print(f"Error creating IAM policies: {e}")
        return False


# ============================================================================
# Docker Build and ECR Push
# ============================================================================


def check_aws_cli() -> bool:
    if not shutil.which("aws"):
        print("Error: AWS CLI is not installed")
        return False
    return True


def check_aws_credentials() -> bool:
    try:
        sts = boto3.client("sts")
        sts.get_caller_identity()
        return True
    except NoCredentialsError:
        print("Error: AWS credentials are not configured properly")
        return False
    except Exception as e:
        print(f"Error: Failed to verify AWS credentials: {e}")
        return False


def ensure_ecr_repository(ecr_client, repository_name: str) -> bool:
    try:
        ecr_client.describe_repositories(repositoryNames=[repository_name])
        print(f"Repository {repository_name} exists.")
        return True
    except ClientError as e:
        if e.response["Error"]["Code"] != "RepositoryNotFoundException":
            print(f"Error: Failed to check repository: {e}")
            return False
        print(f"Repository {repository_name} does not exist. Creating it...")
        try:
            ecr_client.create_repository(repositoryName=repository_name)
            print(f"Repository {repository_name} created successfully.")
            return True
        except Exception as create_error:
            print(f"Error: Failed to create repository: {create_error}")
            return False


def docker_login(account_id: str, region: str) -> bool:
    ecr_registry = f"{account_id}.dkr.ecr.{region}.amazonaws.com"
    try:
        ecr_client = boto3.client("ecr", region_name=region)
        token = ecr_client.get_authorization_token()["authorizationData"][0][
            "authorizationToken"
        ]
        username, password = base64.b64decode(token).decode("utf-8").split(":")
        process = subprocess.Popen(
            ["docker", "login", "--username", username, "--password-stdin", ecr_registry],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        _, stderr = process.communicate(input=password)
        if process.returncode != 0:
            print(f"Error: Docker login failed: {stderr}")
            return False
        return True
    except Exception as e:
        print(f"Error: Failed to login to ECR: {e}")
        return False


def run_docker_command(command: list[str], description: str) -> bool:
    print(f"===== {description} =====")
    try:
        subprocess.run(command, check=True, text=True)
        return True
    except subprocess.CalledProcessError as e:
        print(f"Error: {description} failed: {e}")
        return False
    except Exception as e:
        print(f"Error: {description} failed: {e}")
        return False


def push_to_ecr() -> bool:
    print(f"\n{'=' * 60}")
    print("Building Docker image and pushing to ECR")
    print(f"{'=' * 60}")

    try:
        if not shutil.which("docker"):
            print("Error: docker is required")
            return False

        timestamp = datetime.now().strftime("%Y%m%d%H%M%S")
        config = load_config()
        aws_account_id = config.get("accountId")
        aws_region = config.get("region")
        project_name = config.get("projectName")

        if not all([aws_account_id, aws_region, project_name]):
            print("Error: Missing required configuration in config.json")
            print("Required: accountId, region, projectName")
            return False

        ecr_repository = runtime_repository_name(config)
        image_tag = timestamp
        ecr_uri = (
            f"{aws_account_id}.dkr.ecr.{aws_region}.amazonaws.com/"
            f"{ecr_repository}:{image_tag}"
        )

        print("===== Checking AWS Configuration =====")
        print(f"AWS Account ID: {aws_account_id}")
        print(f"AWS Region: {aws_region}")
        print(f"ECR Repository: {ecr_repository}")
        print(f"ECR URI: {ecr_uri}")

        if not check_aws_cli():
            return False
        print("===== Checking AWS Credentials =====")
        if not check_aws_credentials():
            return False

        print("===== Checking ECR Repository =====")
        ecr_client = boto3.client("ecr", region_name=aws_region)
        if not ensure_ecr_repository(ecr_client, ecr_repository):
            return False

        print("===== AWS ECR Login =====")
        if not docker_login(aws_account_id, aws_region):
            return False

        repo_root = Path(script_dir).resolve().parents[1]
        dockerfile = os.path.join(script_dir, "Dockerfile")
        kit_src = repo_root / "knowledge_wiki"
        kit_dst = Path(script_dir) / "knowledge_wiki"
        staged_kit = False
        if kit_src.is_dir():
            if kit_dst.exists():
                shutil.rmtree(kit_dst)
            shutil.copytree(
                kit_src,
                kit_dst,
                ignore=shutil.ignore_patterns("__pycache__", "*.pyc", ".pytest_cache"),
            )
            staged_kit = True
            print(f"✓ Staged knowledge_wiki kit → {kit_dst}")

        try:
            if not run_docker_command(
                [
                    "docker",
                    "build",
                    "--no-cache",
                    "--platform",
                    "linux/arm64",
                    "--provenance=false",
                    "--sbom=false",
                    "-f",
                    dockerfile,
                    "-t",
                    f"{ecr_repository}:{image_tag}",
                    script_dir,
                ],
                "Building Docker Image",
            ):
                return False
        finally:
            if staged_kit and kit_dst.exists():
                shutil.rmtree(kit_dst)
                print("✓ Removed staged knowledge_wiki kit from MCP dir")

        if not run_docker_command(
            ["docker", "tag", f"{ecr_repository}:{image_tag}", ecr_uri],
            "Tagging for ECR Repository",
        ):
            return False

        if not run_docker_command(
            ["docker", "push", ecr_uri],
            "Pushing Image to ECR Repository",
        ):
            return False

        print("===== Complete =====")
        print("Image has been successfully built and pushed to ECR.")
        print(f"Image URI: {ecr_uri}")

        update_config("latest_image_tag", image_tag)
        update_config("ecr_repository", ecr_repository)
        return True
    except Exception as e:
        print(f"Error building and pushing Docker image: {e}")
        return False


# ============================================================================
# Agent Runtime Creation/Update
# ============================================================================


def get_latest_image_tag(config: dict[str, Any]) -> Optional[str]:
    try:
        aws_region = config["region"]
        repository_name = runtime_repository_name(config)
        ecr_client = boto3.client("ecr", region_name=aws_region)
        response = ecr_client.describe_images(repositoryName=repository_name)
        images = response["imageDetails"]
        if not images:
            print(f"Error: No images found in repository {repository_name}")
            return None
        images_sorted = sorted(images, key=lambda x: x["imagePushedAt"], reverse=True)
        latest_image = images_sorted[0]
        if "imageTags" not in latest_image or not latest_image["imageTags"]:
            print("Error: Latest image has no tags")
            return None
        image_tag = latest_image["imageTags"][0]
        print(f"Latest image tag: {image_tag}")
        return image_tag
    except Exception as e:
        print(f"Error getting latest image tag: {e}")
        return None


def find_agent_runtime_by_name(control, name: str) -> Optional[dict]:
    next_token = None
    while True:
        kwargs: dict[str, Any] = {}
        if next_token:
            kwargs["nextToken"] = next_token
        response = control.list_agent_runtimes(**kwargs)
        for item in response.get("agentRuntimes", []):
            if item.get("agentRuntimeName") == name:
                return item
        next_token = response.get("nextToken")
        if not next_token:
            return None


def put_runtime_resource_policy(
    control,
    *,
    agent_runtime_arn: str,
    account_id: str,
) -> None:
    policy = {
        "Version": "2012-10-17",
        "Statement": [
            {
                "Sid": "AllowInvokeFromAccount",
                "Effect": "Allow",
                "Principal": {"AWS": f"arn:aws:iam::{account_id}:root"},
                "Action": [
                    "bedrock-agentcore:InvokeAgentRuntime",
                    "bedrock-agentcore:InvokeAgentRuntimeForUser",
                ],
                "Resource": agent_runtime_arn,
            }
        ],
    }
    try:
        control.put_resource_policy(
            resourceArn=agent_runtime_arn,
            policy=json.dumps(policy),
        )
        print("✓ Resource policy set on MCP Runtime")
    except ClientError as e:
        print(f"Warning: Could not put resource policy: {e}")


def create_agent_runtime_func(
    config: dict[str, Any],
    repository_name: str,
    runtime_name: str,
    image_tag: str,
) -> Optional[str]:
    aws_region = config["region"]
    account_id = config["accountId"]
    agent_runtime_role = config.get("agent_runtime_role")
    if not agent_runtime_role:
        print("Error: agent_runtime_role not found in config.json")
        return None

    env_vars = runtime_environment_variables(config)

    try:
        client = boto3.client("bedrock-agentcore-control", region_name=aws_region)
        response = client.create_agent_runtime(
            agentRuntimeName=runtime_name,
            description=MCP_DESCRIPTION,
            agentRuntimeArtifact={
                "containerConfiguration": {
                    "containerUri": (
                        f"{account_id}.dkr.ecr.{aws_region}.amazonaws.com/"
                        f"{repository_name}:{image_tag}"
                    )
                }
            },
            networkConfiguration={"networkMode": "PUBLIC"},
            roleArn=agent_runtime_role,
            protocolConfiguration={"serverProtocol": "MCP"},
            requestHeaderConfiguration=REQUEST_HEADER_CONFIGURATION,
            environmentVariables=env_vars,
            platformVersion="V2",
        )
        print(f"✓ Agent runtime created: {response['agentRuntimeArn']}")
        return response["agentRuntimeArn"]
    except ClientError as e:
        if e.response["Error"]["Code"] == "ConflictException":
            print(f"Agent runtime {runtime_name} already exists")
            return None
        print(f"Error creating agent runtime: {e}")
        return None
    except Exception as e:
        print(f"Error creating agent runtime: {e}")
        return None


def update_agent_runtime_func(
    config: dict[str, Any],
    repository_name: str,
    agent_runtime_id: str,
    image_tag: str,
) -> Optional[str]:
    aws_region = config["region"]
    account_id = config["accountId"]
    agent_runtime_role = config.get("agent_runtime_role")
    if not agent_runtime_role:
        print("Error: agent_runtime_role not found in config.json")
        return None

    env_vars = runtime_environment_variables(config)

    try:
        client = boto3.client("bedrock-agentcore-control", region_name=aws_region)
        response = client.update_agent_runtime(
            agentRuntimeId=agent_runtime_id,
            description=MCP_DESCRIPTION,
            agentRuntimeArtifact={
                "containerConfiguration": {
                    "containerUri": (
                        f"{account_id}.dkr.ecr.{aws_region}.amazonaws.com/"
                        f"{repository_name}:{image_tag}"
                    )
                }
            },
            roleArn=agent_runtime_role,
            networkConfiguration={"networkMode": "PUBLIC"},
            protocolConfiguration={"serverProtocol": "MCP"},
            requestHeaderConfiguration=REQUEST_HEADER_CONFIGURATION,
            environmentVariables=env_vars,
            platformVersion="V2",
        )
        print(f"✓ Agent runtime updated: {response['agentRuntimeArn']}")
        return response["agentRuntimeArn"]
    except Exception as e:
        print(f"Error updating agent runtime: {e}")
        return None


def create_agent_runtime() -> bool:
    print(f"\n{'=' * 60}")
    print("Creating/updating AgentCore runtime")
    print(f"{'=' * 60}")

    try:
        config = load_config()
        aws_region = config["region"]
        repository_name = runtime_repository_name(config)
        runtime_name = repository_name

        print(f"\n1. Repository name: {repository_name}")
        print(f"   Agent runtime name: {runtime_name}")

        image_tag = config.get("latest_image_tag") or get_latest_image_tag(config)
        if not image_tag:
            print("Error: Could not get latest image tag")
            return False
        print(f"Using image tag: {image_tag}")

        client = boto3.client("bedrock-agentcore-control", region_name=aws_region)
        existing = find_agent_runtime_by_name(client, runtime_name)

        print("\n2. Creating/updating Agent Runtime...")
        if existing:
            print(f"Updating agent runtime: {runtime_name}")
            agent_runtime_arn = update_agent_runtime_func(
                config, repository_name, existing["agentRuntimeId"], image_tag
            )
        else:
            print(f"Creating agent runtime: {runtime_name}")
            agent_runtime_arn = create_agent_runtime_func(
                config, repository_name, runtime_name, image_tag
            )

        if not agent_runtime_arn:
            print("Error: Failed to create/update agent runtime")
            return False

        url = mcp_runtime_url(agent_runtime_arn, aws_region)
        put_runtime_resource_policy(
            client,
            agent_runtime_arn=agent_runtime_arn,
            account_id=str(config["accountId"]),
        )

        update_config("agent_runtime_arn", agent_runtime_arn)
        update_config("agent_runtime_name", runtime_name)
        update_config("knowledge_wiki_mcp_url", url)
        update_config("mcp_url", url)
        update_config("latest_image_tag", image_tag)
        update_config("ecr_repository", repository_name)

        config = load_config()
        sync_parent_config(config)

        print(f"\nMCP URL: {url}")
        print("\n✓ Agent runtime creation/update completed")
        return True
    except Exception as e:
        print(f"Error creating/updating agent runtime: {e}")
        return False


# ============================================================================
# Main
# ============================================================================


def main(argv: list[str] | None = None) -> int:
    import argparse

    parser = argparse.ArgumentParser(
        description="Deploy knowledge-wiki MCP as AgentCore Runtime (IAM auth)"
    )
    parser.parse_args(argv)

    os.chdir(script_dir)

    print("\n" + "=" * 60)
    print("knowledge-wiki MCP — AgentCore Runtime Installation")
    print("=" * 60)

    config = load_config()
    print("Configuration file loaded successfully")
    print(f"  - Project Name: {config.get('projectName')}")
    print(f"  - Region: {config.get('region')}")
    print(f"  - Account ID: {config.get('accountId')}")
    print(f"  - KNOWLEDGE_WIKI_API_URL: {knowledge_wiki_api_url(config)}")

    steps = [
        ("Creating IAM policies and roles", create_iam_policies),
        ("Building Docker image and pushing to ECR", push_to_ecr),
        ("Creating/updating AgentCore runtime", create_agent_runtime),
    ]

    for step_name, step_func in steps:
        if not step_func():
            print(f"\nInstallation failed: Error occurred in step '{step_name}'.")
            print("   Previous steps completed, but installation was aborted.")
            return 1

    print("\n" + "=" * 60)
    print("All installation steps completed successfully!")
    print("=" * 60)

    config = load_config()
    role_arn = config.get("agent_runtime_role")
    arn = config.get("agent_runtime_arn")
    url = config.get("knowledge_wiki_mcp_url") or config.get("mcp_url")

    if role_arn:
        print(f"\nCreated AgentCore Runtime Role ARN: {role_arn}")
    if arn:
        print(f"Created AgentCore Runtime ARN: {arn}")
    if url:
        print(f"MCP URL: {url}")
    s3_bucket = (config.get("s3_bucket") or "").strip()
    if s3_bucket:
        print(f"S3_BUCKET (wiki reads): {s3_bucket}")

    if role_arn and arn:
        print("\nInstallation complete!")
        return 0
    print("\nInstallation completed with warnings!")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as e:
        print(f"Installation failed: {e}")
        raise SystemExit(1) from e
