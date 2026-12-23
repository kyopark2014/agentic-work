#!/usr/bin/env python3
"""
Unified installation script for agentic-work-context MCP (AgentCore Runtime, IAM auth).

Sequentially: IAM role → Docker/ECR → AgentCore runtime (+ resource policy).
Format follows ob-note/MCP/use-vault installer.

Prerequisites:
  - agentic-work installer (``--aws-context-only`` or full install) has created
    Agent Context + Managed KB (ACL) + Glue connections
  - Docker + AWS CLI available

Usage:
  cd MCP/agentic-work-context && python installer.py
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
logger = logging.getLogger("agentic-work-context-installer")

script_dir = os.path.dirname(os.path.abspath(__file__))
config_path = os.path.join(script_dir, "config.json")
# agentic-work/MCP/agentic-work-context → parents[1] = agentic-work root
_repo_root = Path(script_dir).resolve().parents[1]
aws_context_config_path = str(_repo_root / "aws_context_config.json")
application_config_path = str(_repo_root / "application" / "config.json")
langgraph_config_path = str(
    _repo_root / "runtime_agent" / "langgraph" / "config.json"
)
# Prefer application config as the primary parent mirror target.
parent_config_path = application_config_path

MCP_DESCRIPTION = (
    "AWS Context agentic-work-context Streamable HTTP MCP for agentic-work "
    "(Managed KB ACL docs + Glue businfo via Context API)"
)
# Distinct from sibling aws-context project's ``aws_context`` runtime/ECR.
RUNTIME_PREFIX = "agentic_work_context"
ROLE_SLUG = "agentic-work-context-mcp"
CONFIG_PREFIX = "agentic_work_context_mcp"

# Keys copied from aws_context_config.json into the MCP image config.
_CONTEXT_KEYS = (
    "projectName",
    "accountId",
    "region",
    "agent_context_id",
    "agent_context_arn",
    "agent_context_name",
    "glue_connection_id",
    "glue_connection_arn",
    "kb_connection_id",
    "kb_connection_arn",
    "knowledge_base_id",
    "knowledge_base_arn",
    "knowledge_base_name",
    "context_acl_user",
    "acl_enabled",
    "access_control",
    "glue_database",
    "glue_table",
    "glue_table_arn",
    "glue_query_table",
    "glue_query_table_arn",
    "sharing_url",
    "cloudfront_distribution_id",
    "ob_docs_url",
    "ob_note_url",
    "ob_note_s3_bucket",
    "ob_note_s3_prefix",
    "cognito_user_pool_id",
    "cognito_region",
    "cognito_client_id",
    "cognito_allowed_client_ids",
)


def _read_dict(path: str) -> dict[str, Any]:
    if not os.path.isfile(path):
        return {}
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except Exception as e:
        print(f"Warning: failed to read {path}: {e}")
        return {}


def load_config() -> dict[str, Any]:
    """Load package config; bootstrap from aws_context_config / langgraph / application."""
    config: dict[str, Any] = _read_dict(config_path)

    # Prefer dedicated Context config, then application / langgraph.
    parents = [
        _read_dict(aws_context_config_path),
        _read_dict(application_config_path),
        _read_dict(langgraph_config_path),
    ]
    merged_parent: dict[str, Any] = {}
    for parent in parents:
        for key, value in parent.items():
            if value is not None and key not in merged_parent:
                merged_parent[key] = value

    if merged_parent:
        # aws_context_config / app configs win over a stale local MCP config.json
        # left over from a previous project (e.g. sibling aws-context).
        for key in _CONTEXT_KEYS:
            if merged_parent.get(key) is not None:
                config[key] = merged_parent[key]
        config["projectName"] = (
            merged_parent.get("projectName")
            or merged_parent.get("project_name")
            or config.get("projectName")
            or "agentic-work"
        )
        config["region"] = merged_parent.get("region") or config.get("region") or "us-west-2"
        if merged_parent.get("accountId"):
            config["accountId"] = merged_parent["accountId"]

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

    config.setdefault("projectName", "agentic-work")
    config.setdefault("project_name", config["projectName"])
    config.setdefault("region", "us-west-2")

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


_LEGACY_MCP_PREFIXES = ("aws_context_mcp", "use_context_mcp")


def _mirror_mcp_keys(path: str, config: dict[str, Any]) -> None:
    parent = _read_dict(path)
    for prefix in _LEGACY_MCP_PREFIXES:
        for suffix in (
            "_runtime_arn",
            "_url",
            "_role",
            "_ecr_repository",
            "_image_tag",
            "_region",
        ):
            parent.pop(f"{prefix}{suffix}", None)
    parent[f"{CONFIG_PREFIX}_runtime_arn"] = config.get("agent_runtime_arn")
    parent[f"{CONFIG_PREFIX}_url"] = config.get("agentic_work_context_mcp_url") or config.get(
        "mcp_url"
    )
    parent[f"{CONFIG_PREFIX}_role"] = config.get("agent_runtime_role")
    parent[f"{CONFIG_PREFIX}_ecr_repository"] = config.get("ecr_repository")
    parent[f"{CONFIG_PREFIX}_image_tag"] = config.get("latest_image_tag")
    parent[f"{CONFIG_PREFIX}_region"] = config.get("region")
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(parent, f, indent=2, ensure_ascii=False)
        f.write("\n")
    print(f"✓ Synced MCP keys to {path}")


def sync_parent_config(config: dict[str, Any]) -> None:
    """Mirror agentic-work-context MCP keys into agentic-work configs."""
    for path in (
        aws_context_config_path,
        application_config_path,
        langgraph_config_path,
    ):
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
    """ECR / Agent Runtime name: ``agentic_work_context`` (agentic-work)."""
    return RUNTIME_PREFIX.replace("-", "_")


def role_name_for(config: dict[str, Any]) -> str:
    project = (config.get("projectName") or "agentic-work").strip() or "agentic-work"
    region = config.get("region") or "us-west-2"
    name = f"role-{ROLE_SLUG}-for-{project}-{region}"
    if len(name) > 64:
        name = f"role-sc-mcp-{project[:20]}-{region}"[:64]
    return name


def require_agent_context(config: dict[str, Any]) -> bool:
    if config.get("agent_context_id") and config.get("agent_context_arn"):
        return True
    print(
        "Error: agent_context_id/arn missing. "
        "Run: python installer.py --aws-context-only "
        "(from agentic-work root), then retry."
    )
    return False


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
    agent_context_arn = (
        config.get("agent_context_arn")
        or f"arn:aws:context:{region}:{account_id}:agent-context/*"
    )
    glue_conn = config.get("glue_connection_arn") or (
        f"arn:aws:context:{region}:{account_id}:connection/*"
    )
    kb_conn = config.get("kb_connection_arn") or (
        f"arn:aws:context:{region}:{account_id}:connection/*"
    )
    return {
        "Version": "2012-10-17",
        "Statement": [
            {
                "Sid": "ContextApis",
                "Effect": "Allow",
                "Action": [
                    "context:GetAgentContext",
                    "context:GetConnection",
                    "context:SearchAgentContext",
                    "context:TraverseAgentContext",
                    "context:ExecuteSql",
                    "context:AgenticRetrieve",
                    "context:ListConnections",
                ],
                "Resource": [
                    agent_context_arn,
                    glue_conn,
                    kb_conn,
                    f"arn:aws:context:{region}:{account_id}:agent-context/*",
                    f"arn:aws:context:{region}:{account_id}:connection/*",
                ],
            },
            {
                "Sid": "BedrockKbRetrieveAcl",
                "Effect": "Allow",
                "Action": [
                    "bedrock:Retrieve",
                    "bedrock:GetKnowledgeBase",
                    "bedrock:GetDocumentContent",
                ],
                "Resource": [
                    config.get("knowledge_base_arn")
                    or f"arn:aws:bedrock:{region}:{account_id}:knowledge-base/*",
                    f"arn:aws:bedrock:{region}:{account_id}:knowledge-base/*",
                ],
            },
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
        ],
    }


def create_bedrock_agentcore_role(config: dict[str, Any]) -> Optional[str]:
    iam = boto3.client("iam")
    name = role_name_for(config)
    trust = create_trust_policy_for_bedrock(config)
    policy = inline_policy_document(config)
    policy_name = (
        f"{ROLE_SLUG}-inline-for-{config.get('projectName') or 'agentic-work'}"[:128]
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
                Description="Execution role for agentic-work-context MCP AgentCore Runtime",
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
        if not require_agent_context(config):
            return False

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

        # Refresh local config.json so the image embeds Agent Context ids.
        config = load_config()
        if not require_agent_context(config):
            return False

        timestamp = datetime.now().strftime("%Y%m%d%H%M%S")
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
        print(f"Agent Context: {config.get('agent_context_id')}")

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

        if not run_docker_command(
            [
                "docker",
                "build",
                "--no-cache",
                "--platform",
                "linux/arm64",
                "--provenance=false",
                "--sbom=false",
                "-t",
                f"{ecr_repository}:{image_tag}",
                ".",
            ],
            "Building Docker Image",
        ):
            return False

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


def remove_runtime_resource_policy(control, agent_runtime_arn: str) -> None:
    try:
        control.delete_resource_policy(resourceArn=agent_runtime_arn)
        print("✓ Removed resource policy from MCP Runtime")
    except ClientError as e:
        if e.response["Error"]["Code"] != "ResourceNotFoundException":
            raise


REQUEST_HEADER_CONFIGURATION = {"requestHeaderAllowlist": ["Authorization"]}


def jwt_authorizer_configuration(config: dict[str, Any]) -> dict[str, Any]:
    """Inbound CUSTOM_JWT authorizer pointing at agentic-work's Cognito user pool.

    Tokens are Cognito ID tokens (they carry the email); ``aud`` is the app client
    id, so ``allowedAudience`` is used rather than ``allowedClients``.
    """
    pool = (config.get("cognito_user_pool_id") or "").strip()
    region = (config.get("cognito_region") or config.get("region") or "us-west-2").strip()
    audiences = [
        a
        for a in (
            [str(x).strip() for x in (config.get("cognito_allowed_client_ids") or [])]
            or [(config.get("cognito_client_id") or "").strip()]
        )
        if a
    ]
    if not pool or not audiences:
        raise RuntimeError(
            "cognito_user_pool_id / cognito_client_id missing in config "
            "(run agentic-work scripts/setup_cognito_gateway.py first)"
        )
    return {
        "customJWTAuthorizer": {
            "discoveryUrl": (
                f"https://cognito-idp.{region}.amazonaws.com/{pool}"
                "/.well-known/openid-configuration"
            ),
            "allowedAudience": audiences,
        }
    }


def _cognito_env(config: dict[str, Any]) -> dict[str, str]:
    """The server re-verifies the forwarded ID token against this pool/audiences."""
    cfg = jwt_authorizer_configuration(config)["customJWTAuthorizer"]
    return {
        "COGNITO_USER_POOL_ID": str(config["cognito_user_pool_id"]).strip(),
        "COGNITO_REGION": (config.get("cognito_region") or config.get("region") or "us-west-2").strip(),
        "COGNITO_ALLOWED_CLIENT_IDS": ",".join(cfg["allowedAudience"]),
    }


def _runtime_env(config: dict[str, Any]) -> dict[str, str]:
    return {
        "AWS_REGION": config["region"],
        "AWS_DEFAULT_REGION": config["region"],
        "PROJECT_NAME": config.get("projectName") or "agentic-work",
        "AWS_CONTEXT_CONFIG": "/app/config.json",
        **_cognito_env(config),
    }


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
            authorizerConfiguration=jwt_authorizer_configuration(config),
            requestHeaderConfiguration=REQUEST_HEADER_CONFIGURATION,
            environmentVariables=_runtime_env(config),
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
            authorizerConfiguration=jwt_authorizer_configuration(config),
            requestHeaderConfiguration=REQUEST_HEADER_CONFIGURATION,
            environmentVariables=_runtime_env(config),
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
            # AgentCore refuses authorizerConfiguration changes while a policy is attached.
            remove_runtime_resource_policy(client, existing["agentRuntimeArn"])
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

        update_config("agent_runtime_arn", agent_runtime_arn)
        update_config("agent_runtime_name", runtime_name)
        update_config("agentic_work_context_mcp_url", url)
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


AGENT_GATEWAY_NAME = "agent-gateway"
AWS_CONTEXT_TARGET_NAME = "agentic-work-context"
GATEWAY_AWS_CONTEXT_POLICY = "agent-gateway-agentic-work-context-for-agentic-work"


def _list_all_gateways(control) -> list[dict[str, Any]]:
    gateways: list[dict[str, Any]] = []
    next_token = None
    while True:
        kwargs: dict[str, Any] = {}
        if next_token:
            kwargs["nextToken"] = next_token
        response = control.list_gateways(**kwargs)
        gateways.extend(response.get("items") or [])
        next_token = response.get("nextToken")
        if not next_token:
            return gateways


def _list_all_gateway_targets(control, gateway_id: str) -> list[dict[str, Any]]:
    targets: list[dict[str, Any]] = []
    next_token = None
    while True:
        kwargs: dict[str, Any] = {"gatewayIdentifier": gateway_id}
        if next_token:
            kwargs["nextToken"] = next_token
        response = control.list_gateway_targets(**kwargs)
        targets.extend(response.get("items") or [])
        next_token = response.get("nextToken")
        if not next_token:
            return targets


def _find_gateway_id(control, name: str) -> Optional[str]:
    for gateway in _list_all_gateways(control):
        if gateway.get("name") == name:
            return gateway.get("gatewayId")
    return None


def _wait_gateway_target_ready(
    control, gateway_id: str, target_id: str, *, timeout: int = 600
) -> dict[str, Any]:
    deadline = time.time() + timeout
    while time.time() < deadline:
        current = control.get_gateway_target(
            gatewayIdentifier=gateway_id, targetId=target_id
        )
        status = current.get("status") or ""
        if status == "READY":
            return current
        if status in ("FAILED", "UPDATE_UNSUCCESSFUL", "DELETE_UNSUCCESSFUL"):
            raise RuntimeError(
                f"gateway target {target_id} entered terminal status: {status}"
            )
        print(f"  Waiting for gateway target {AWS_CONTEXT_TARGET_NAME}: {status}")
        time.sleep(8)
    raise TimeoutError(f"Timed out waiting for gateway target {target_id}")


def _delete_gateway_target_wait(control, gateway_id: str, target_id: str) -> None:
    try:
        control.delete_gateway_target(
            gatewayIdentifier=gateway_id, targetId=target_id
        )
    except ClientError as exc:
        if exc.response["Error"]["Code"] != "ResourceNotFoundException":
            raise
        return
    for _ in range(40):
        try:
            control.get_gateway_target(
                gatewayIdentifier=gateway_id, targetId=target_id
            )
            time.sleep(5)
        except ClientError as exc:
            if exc.response["Error"]["Code"] == "ResourceNotFoundException":
                return
            raise


def _role_name_from_arn(role_arn: str) -> str:
    return role_arn.rsplit("/", 1)[-1]


def ensure_agent_gateway_target(**_kwargs) -> Optional[str]:
    """agentic-work-context is no longer an agent-gateway target (the gateway cannot forward
    the caller's JWT). Detach any target/role grant left from earlier installs."""
    config = load_config()
    aws_region = config.get("region") or "us-west-2"
    control = boto3.client("bedrock-agentcore-control", region_name=aws_region)
    gateway_id = _find_gateway_id(control, AGENT_GATEWAY_NAME)
    if not gateway_id:
        return None
    for target in _list_all_gateway_targets(control, gateway_id):
        if target.get("name") == AWS_CONTEXT_TARGET_NAME:
            print(f"Removing gateway target {AWS_CONTEXT_TARGET_NAME}: {target['targetId']}")
            _delete_gateway_target_wait(control, gateway_id, target["targetId"])
    role_arn = (control.get_gateway(gatewayIdentifier=gateway_id).get("roleArn") or "").strip()
    if role_arn:
        try:
            boto3.client("iam").delete_role_policy(
                RoleName=_role_name_from_arn(role_arn), PolicyName=GATEWAY_AWS_CONTEXT_POLICY
            )
            print(f"✓ Removed gateway role policy {GATEWAY_AWS_CONTEXT_POLICY}")
        except ClientError as exc:
            if exc.response["Error"]["Code"] != "NoSuchEntity":
                raise
    update_config("agentcore_aws_context_gateway_target_id", "")
    return None


# ============================================================================
# Main
# ============================================================================


def main(argv: list[str] | None = None) -> int:
    import argparse

    parser = argparse.ArgumentParser(
        description="Deploy agentic-work-context MCP as AgentCore Runtime (Cognito JWT auth)"
    )
    parser.parse_args(argv)

    os.chdir(script_dir)

    print("\n" + "=" * 60)
    print("agentic-work-context MCP — AgentCore Runtime Installation")
    print("=" * 60)

    config = load_config()
    print("Configuration file loaded successfully")
    print(f"  - Project Name: {config.get('projectName')}")
    print(f"  - Region: {config.get('region')}")
    print(f"  - Account ID: {config.get('accountId')}")
    print(f"  - Agent Context: {config.get('agent_context_id')}")

    if not require_agent_context(config):
        return 1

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

    print("\n4. Detaching agentic-work-context from agent-gateway (JWT runtime, direct connection)...")
    try:
        ensure_agent_gateway_target()
    except Exception as exc:
        print(f"Installation failed: could not detach agent-gateway target: {exc}")
        return 1

    print("\n" + "=" * 60)
    print("All installation steps completed successfully!")
    print("=" * 60)

    config = load_config()
    role_arn = config.get("agent_runtime_role")
    arn = config.get("agent_runtime_arn")
    url = config.get("agentic_work_context_mcp_url") or config.get("mcp_url")

    if role_arn:
        print(f"\nCreated AgentCore Runtime Role ARN: {role_arn}")
    if arn:
        print(f"Created AgentCore Runtime ARN: {arn}")
    if url:
        print(f"MCP URL: {url}")

    print("\nInstallation complete!")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as e:
        print(f"Installation failed: {e}")
        raise SystemExit(1) from e
