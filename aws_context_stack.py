#!/usr/bin/env python3
"""
AWS Context stack for agentic-work.

Creates:
  1) Bedrock Managed Knowledge Base (Smart Parsing) with per-user S3 ACL
     data sources (``agentic-work-{user}-s3``, e.g. ``agentic-work-kyopark2014-s3``)
  2) Glue Data Catalog connection to analytics-for-bus-schedule ``businfo``
  3) Agent Context mapping both connections + IAM ingestion/data-access roles
  4) aws-context MCP AgentCore Runtime
     (``MCP/aws-context``)

Does NOT delete analytics-for-bus-schedule live pipelines or the legacy
customer-managed OpenSearch Knowledge Base named ``agentic-work``.
"""

from __future__ import annotations

import json
import logging
import os
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError

logger = logging.getLogger(__name__)

ROOT = Path(__file__).resolve().parent
CONFIG_PATH = ROOT / "aws_context_config.json"
APP_CONFIG_PATH = ROOT / "application" / "config.json"
LANGGRAPH_CONFIG_PATH = ROOT / "runtime_agent" / "langgraph" / "config.json"
BUS_CONFIG_PATH = ROOT.parent / "analytics-for-bus-schedule" / "config.json"
AWS_CONTEXT_INSTALLER = (
    ROOT / "MCP" / "aws-context" / "installer.py"
)
AWS_CONTEXT_UNINSTALLER = (
    ROOT / "MCP" / "aws-context" / "uninstaller.py"
)

project_name = "agentic-work"
region = "us-west-2"

# Main Documents user indexed at install time (ACL ALLOW email when ACL is on).
CONTEXT_ACL_USER = "kyopark2014@gmail.com"
# Default OFF for AWS Context demos (no per-user RAG restriction).
# Override: install_aws_context_stack(acl_enabled=…), env CONTEXT_ACL_ENABLED,
# installer --enable-kb-acl / --disable-kb-acl, or access_control.acl_enabled in config.
CONTEXT_ACL_ENABLED_DEFAULT = False

MANAGED_KB_NAME = "agentic-work-managed-kb"
# Previous Managed KB names (renamed in place when found).
MANAGED_KB_NAME_LEGACY_NAMES = ("agentic-work-kb", "agentic-work-context")
AGENT_CONTEXT_NAME = "agentic-work-context"
GLUE_CONNECTION_NAME = "agentic-work-glue-businfo"
KB_CONNECTION_NAME = "agentic-work-managed-kb"
MANAGED_KB_ROLE_NAME = f"role-managed-kb-context-for-{project_name}-{region}"

# Obsidian vault (ob-note) S3 data source under agentic-work-managed-kb.
OB_NOTE_DS_NAME = "ob-note-s3"
OB_NOTE_USER_SEGMENT = "kyopark2014"
OB_NOTE_PREFIX = f"{OB_NOTE_USER_SEGMENT}/vault/"

GLUE_DATABASE = "businfo"
GLUE_TABLE = "businfo"
GLUE_QUERY_TABLE = "businfo_parquet"

DATA_ONTOLOGY_ARN = f"arn:aws:context:{region}::ontology/data"
ENTERPRISE_ONTOLOGY_ARN = f"arn:aws:context:{region}::ontology/enterprise"
BUSINESS_PROCESS_ONTOLOGY_ARN = f"arn:aws:context:{region}::ontology/business-process"

CONTEXT_ROLE_NAMES = [
    f"role-context-glue-ingestion-for-{project_name}",
    f"role-context-glue-access-for-{project_name}",
    f"role-context-kb-ingestion-for-{project_name}",
    f"role-context-kb-access-for-{project_name}",
    MANAGED_KB_ROLE_NAME,
]


def _clients(account_region: str = region) -> Dict[str, Any]:
    sts = boto3.client("sts", region_name=account_region)
    account_id = sts.get_caller_identity()["Account"]
    return {
        "account_id": account_id,
        "s3_bucket": f"storage-for-{project_name}-{account_id}-{account_region}",
        "sts": sts,
        "iam": boto3.client("iam", region_name=account_region),
        "glue": boto3.client("glue", region_name=account_region),
        "athena": boto3.client("athena", region_name=account_region),
        "s3": boto3.client("s3", region_name=account_region),
        "bedrock_agent": boto3.client("bedrock-agent", region_name=account_region),
        "context": boto3.client(
            "context",
            region_name=account_region,
            config=Config(read_timeout=180, retries={"max_attempts": 10}),
        ),
    }


def load_json(path: Path) -> Dict[str, Any]:
    if not path.exists():
        return {}
    with path.open(encoding="utf-8") as f:
        data = json.load(f)
    return data if isinstance(data, dict) else {}


def save_json(path: Path, data: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
        f.write("\n")


def merge_config_keys(path: Path, updates: Dict[str, Any]) -> None:
    cfg = load_json(path)
    cfg.update(updates)
    save_json(path, cfg)


def storage_user_id(user_id: str = CONTEXT_ACL_USER) -> str:
    """S3/path segment for *user_id* (full login id, lowercased)."""
    user = (user_id or CONTEXT_ACL_USER).strip().lower()
    return user or "default"


def docs_prefixes(user_id: str = CONTEXT_ACL_USER) -> List[str]:
    """S3 prefixes that hold Documents markdown for *user_id*.

    Flat layout ``{user}/documents/markdown/`` matches aws-context Documents.
    Legacy projects / session-uploads prefixes are kept for existing objects.
    """
    user = storage_user_id(user_id)
    return [
        f"{user}/documents/markdown/",
        f"{user}/documents/projects/markdown/",
        f"session-uploads/{user}/documents/projects/markdown/",
    ]


def acl_object_key() -> str:
    return "acl/agentic-work-managed-kb-global-acl.json"


def acl_object_key_legacy_keys() -> List[str]:
    return [
        "acl/agentic-work-kb-global-acl.json",
        "acl/agentic-work-context-global-acl.json",
    ]


def data_source_user_token(user_id: str = CONTEXT_ACL_USER) -> str:
    """Login id as a Bedrock data-source name fragment.

    Names must match ``([0-9a-zA-Z][_-]?){1,100}``, so ``@`` and ``.`` cannot
    appear. They are spelled out (``alice@a.com`` → ``alice-at-a-dot-com``) rather
    than dropped, so ``alice@a.com`` and ``alice@b.com`` stay distinct.
    """
    out: List[str] = []
    for ch in storage_user_id(user_id):
        if ch.isascii() and ch.isalnum():
            out.append(ch)
        elif ch in "-_":
            out.append(ch)
        elif ch == "@":
            out.append("-at-")
        elif ch == ".":
            out.append("-dot-")
        else:
            out.append("-%x-" % ord(ch))
    return re.sub(r"-{2,}", "-", "".join(out))


def documents_data_source_name(user_id: str = CONTEXT_ACL_USER) -> str:
    """Per-user Managed KB DS name: ``agentic-work-kyopark2014-at-gmail-dot-com-s3``."""
    name = f"{project_name}-{data_source_user_token(user_id)}-s3"
    name = re.sub(r"[_-]{2,}", "-", name)[:100].rstrip("_-")
    return name


def _parse_bool(value: Any, default: bool = False) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    text = str(value).strip().lower()
    if text in ("1", "true", "yes", "on", "enabled"):
        return True
    if text in ("0", "false", "no", "off", "disabled"):
        return False
    return default


def resolve_acl_enabled(explicit: Optional[bool] = None) -> bool:
    """Whether Managed KB S3 data sources should be created with aclEnabled.

    Priority: explicit arg → env ``CONTEXT_ACL_ENABLED`` →
    ``aws_context_config.json`` / ``application/config.json``
    ``access_control.acl_enabled`` → ``CONTEXT_ACL_ENABLED_DEFAULT``.
    """
    if explicit is not None:
        return bool(explicit)
    env = os.environ.get("CONTEXT_ACL_ENABLED")
    if env is not None and str(env).strip() != "":
        return _parse_bool(env, CONTEXT_ACL_ENABLED_DEFAULT)
    for path in (CONFIG_PATH, APP_CONFIG_PATH):
        cfg = load_json(path)
        if "acl_enabled" in cfg:
            return _parse_bool(cfg.get("acl_enabled"), CONTEXT_ACL_ENABLED_DEFAULT)
        access = cfg.get("access_control")
        if isinstance(access, dict) and "acl_enabled" in access:
            return _parse_bool(access.get("acl_enabled"), CONTEXT_ACL_ENABLED_DEFAULT)
    return CONTEXT_ACL_ENABLED_DEFAULT


def ensure_global_acl_file(s3, bucket: str, user_id: str = CONTEXT_ACL_USER) -> str:
    """Merge *user_id* ALLOW entries into the global ACL JSON (multi-user safe)."""
    acl_name = (user_id or CONTEXT_ACL_USER).strip()
    key = acl_object_key()
    by_prefix: Dict[str, Dict[str, Any]] = {}
    try:
        obj = s3.get_object(Bucket=bucket, Key=key)
        existing = json.loads(obj["Body"].read().decode("utf-8"))
        if isinstance(existing, list):
            for entry in existing:
                if not isinstance(entry, dict):
                    continue
                prefix = entry.get("keyPrefix")
                if prefix:
                    by_prefix[str(prefix)] = entry
    except ClientError as e:
        code = e.response.get("Error", {}).get("Code", "")
        if code not in ("NoSuchKey", "NotFound", "404"):
            logger.debug("ACL read skipped: %s", e)
    except (json.JSONDecodeError, TypeError, UnicodeDecodeError) as e:
        logger.warning("Existing ACL JSON unreadable; rewriting: %s", e)

    for prefix in docs_prefixes(user_id):
        key_prefix = f"s3://{bucket}/{prefix}"
        by_prefix[key_prefix] = {
            "keyPrefix": key_prefix,
            "aclEntries": [
                {
                    "Name": acl_name,
                    "Type": "USER",
                    "Access": "ALLOW",
                }
            ],
        }

    entries = list(by_prefix.values())
    body = json.dumps(entries, ensure_ascii=False, indent=2) + "\n"
    s3.put_object(
        Bucket=bucket,
        Key=key,
        Body=body.encode("utf-8"),
        ContentType="application/json; charset=utf-8",
    )
    # Best-effort cleanup of previous ACL object keys.
    for legacy_key in acl_object_key_legacy_keys():
        if legacy_key == key:
            continue
        try:
            s3.delete_object(Bucket=bucket, Key=legacy_key)
        except ClientError:
            pass
    uri = f"s3://{bucket}/{key}"
    logger.info(
        "  ✓ Global ACL uploaded: %s (ALLOW %s on %s; %d prefixes total)",
        uri,
        acl_name,
        storage_user_id(user_id),
        len(entries),
    )
    return uri


def create_or_update_role(
    iam, role_name: str, trust_policy: Dict[str, Any], description: str
) -> str:
    try:
        resp = iam.create_role(
            RoleName=role_name,
            AssumeRolePolicyDocument=json.dumps(trust_policy),
            Description=description,
            Path="/",
        )
        logger.info("  ✓ Created role: %s", role_name)
        time.sleep(8)
        return resp["Role"]["Arn"]
    except ClientError as e:
        if e.response["Error"]["Code"] != "EntityAlreadyExists":
            raise
        iam.update_assume_role_policy(
            RoleName=role_name,
            PolicyDocument=json.dumps(trust_policy),
        )
        arn = iam.get_role(RoleName=role_name)["Role"]["Arn"]
        logger.info("  ✓ Reusing role: %s", role_name)
        return arn


def put_inline_policy(
    iam, role_name: str, policy_name: str, document: Dict[str, Any]
) -> None:
    iam.put_role_policy(
        RoleName=role_name,
        PolicyName=policy_name,
        PolicyDocument=json.dumps(document),
    )


def ob_note_bucket_name(account_id: str) -> str:
    return f"storage-for-ob-note-{account_id}-{region}"


def create_managed_kb_role(
    iam, account_id: str, bucket: str, extra_buckets: Optional[List[str]] = None
) -> str:
    logger.info("[context] Creating Managed KB service role")
    trust = {
        "Version": "2012-10-17",
        "Statement": [
            {
                "Effect": "Allow",
                "Principal": {"Service": "bedrock.amazonaws.com"},
                "Action": "sts:AssumeRole",
                "Condition": {
                    "StringEquals": {"aws:SourceAccount": account_id},
                    "ArnLike": {
                        "aws:SourceArn": (
                            f"arn:aws:bedrock:{region}:{account_id}:knowledge-base/*"
                        )
                    },
                },
            }
        ],
    }
    role_arn = create_or_update_role(
        iam,
        MANAGED_KB_ROLE_NAME,
        trust,
        "Managed KB role for agentic-work AWS Context documents",
    )
    put_inline_policy(
        iam,
        MANAGED_KB_ROLE_NAME,
        f"bedrock-invoke-for-{project_name}-context",
        {
            "Version": "2012-10-17",
            "Statement": [
                {
                    "Sid": "BedrockInvoke",
                    "Effect": "Allow",
                    "Action": [
                        "bedrock:InvokeModel",
                        "bedrock:InvokeModelWithResponseStream",
                        "bedrock:GetInferenceProfile",
                        "bedrock:GetFoundationModel",
                        "bedrock:Rerank",
                    ],
                    "Resource": "*",
                }
            ],
        },
    )
    buckets = [bucket]
    for b in extra_buckets or []:
        if b and b not in buckets:
            buckets.append(b)
    put_inline_policy(
        iam,
        MANAGED_KB_ROLE_NAME,
        f"kb-s3-for-{project_name}-context",
        {
            "Version": "2012-10-17",
            "Statement": [
                {
                    "Sid": "S3ListBucket",
                    "Effect": "Allow",
                    "Action": ["s3:ListBucket", "s3:GetBucketLocation"],
                    "Resource": [f"arn:aws:s3:::{b}" for b in buckets],
                },
                {
                    "Sid": "S3GetObjects",
                    "Effect": "Allow",
                    "Action": ["s3:GetObject", "s3:GetObjectVersion"],
                    "Resource": [f"arn:aws:s3:::{b}/*" for b in buckets],
                },
            ],
        },
    )
    time.sleep(5)
    return role_arn


def ensure_ob_note_data_source(
    bedrock_agent,
    *,
    kb_id: str,
    account_id: str,
    acl_enabled: bool = False,
) -> str:
    """Ensure ``ob-note-s3`` DS for ``s3://storage-for-ob-note-…/kyopark2014/vault/``."""
    bucket = ob_note_bucket_name(account_id)
    prefixes = [OB_NOTE_PREFIX]
    desired_cfg = _managed_ds_config(
        bucket,
        account_id,
        prefixes,
        acl_enabled=acl_enabled,
        acl_uri="",
    )
    listed = bedrock_agent.list_data_sources(knowledgeBaseId=kb_id, maxResults=100)
    for ds in listed.get("dataSourceSummaries", []):
        name = ds.get("name") or ""
        # Accept previous console name used during experiments.
        if name not in (OB_NOTE_DS_NAME, "data-source-ob-note"):
            continue
        status = (ds.get("status") or "").upper()
        if status in ("DELETING", "DELETE_UNSUCCESSFUL"):
            logger.info("  Waiting for prior ob-note DS %s (%s)…", name, status)
            ds_id = ds["dataSourceId"]
            for _ in range(90):
                ids = {
                    x["dataSourceId"]: x
                    for x in bedrock_agent.list_data_sources(
                        knowledgeBaseId=kb_id, maxResults=100
                    ).get("dataSourceSummaries", [])
                }
                if ds_id not in ids:
                    break
                cur = (ids[ds_id].get("status") or "").upper()
                if cur not in ("DELETING", "DELETE_UNSUCCESSFUL"):
                    break
                time.sleep(10)
            continue
        ds_id = ds["dataSourceId"]
        details = bedrock_agent.get_data_source(
            knowledgeBaseId=kb_id, dataSourceId=ds_id
        )["dataSource"]
        connector = (
            details.get("dataSourceConfiguration", {})
            .get("managedKnowledgeBaseConnectorConfiguration", {})
        )
        params = connector.get("connectorParameters") or {}
        if isinstance(params, str):
            try:
                params = json.loads(params)
            except json.JSONDecodeError:
                params = {}
        connection = params.get("connectionConfiguration") or {}
        filters = params.get("filterConfiguration") or {}
        existing_prefixes = list(filters.get("inclusionPrefixes") or [])
        bucket_ok = connection.get("bucketName") == bucket
        prefixes_ok = sorted(existing_prefixes) == sorted(prefixes)
        has_patterns = bool(filters.get("inclusionPatterns"))
        existing_acl = params.get("aclEnabled") is True
        acl_mode_ok = existing_acl == bool(acl_enabled)
        if bucket_ok and prefixes_ok and not has_patterns and acl_mode_ok:
            if name != OB_NOTE_DS_NAME:
                logger.info("  Renaming data source %s → %s", name, OB_NOTE_DS_NAME)
                try:
                    bedrock_agent.update_data_source(
                        knowledgeBaseId=kb_id,
                        dataSourceId=ds_id,
                        name=OB_NOTE_DS_NAME,
                        description=(
                            f"ob-note vault ({bucket}/{OB_NOTE_PREFIX})"
                        ),
                        dataSourceConfiguration=desired_cfg,
                    )
                except ClientError as e:
                    logger.warning(
                        "  Rename to %s failed (%s); reusing as-is",
                        OB_NOTE_DS_NAME,
                        e.response.get("Error", {}).get("Message", e),
                    )
            logger.info("  Reusing ob-note data source: %s (%s)", OB_NOTE_DS_NAME, ds_id)
            wait_data_source_available(bedrock_agent, kb_id, ds_id)
            return ds_id
        logger.warning(
            "  ob-note DS %s mismatch; deleting for recreate", ds_id
        )
        bedrock_agent.delete_data_source(knowledgeBaseId=kb_id, dataSourceId=ds_id)
        for _ in range(90):
            ids = [
                x["dataSourceId"]
                for x in bedrock_agent.list_data_sources(
                    knowledgeBaseId=kb_id, maxResults=100
                ).get("dataSourceSummaries", [])
            ]
            if ds_id not in ids:
                break
            time.sleep(10)
        break

    logger.info(
        "  Creating ob-note DS %s (bucket=%s prefix=%s acl=%s)",
        OB_NOTE_DS_NAME,
        bucket,
        OB_NOTE_PREFIX,
        acl_enabled,
    )
    resp = bedrock_agent.create_data_source(
        knowledgeBaseId=kb_id,
        name=OB_NOTE_DS_NAME,
        description=f"ob-note vault ({bucket}/{OB_NOTE_PREFIX})",
        dataDeletionPolicy="RETAIN",
        dataSourceConfiguration=desired_cfg,
        vectorIngestionConfiguration={
            "parsingConfiguration": {"parsingStrategy": "SMART_PARSING"},
        },
    )
    ds_id = resp["dataSource"]["dataSourceId"]
    logger.info("  ✓ Data source created: %s (%s)", OB_NOTE_DS_NAME, ds_id)
    wait_data_source_available(bedrock_agent, kb_id, ds_id)
    return ds_id


def wait_kb_active(bedrock_agent, kb_id: str, timeout: int = 600) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        status = bedrock_agent.get_knowledge_base(knowledgeBaseId=kb_id)[
            "knowledgeBase"
        ]["status"]
        if status == "ACTIVE":
            logger.info("  Knowledge Base ACTIVE: %s", kb_id)
            return
        if status == "FAILED":
            raise RuntimeError(f"Knowledge Base {kb_id} FAILED")
        logger.info("  KB status=%s (waiting…)", status)
        time.sleep(10)
    raise TimeoutError(f"KB {kb_id} not ACTIVE within {timeout}s")


def wait_data_source_available(
    bedrock_agent, kb_id: str, ds_id: str, timeout: int = 600
) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        status = bedrock_agent.get_data_source(
            knowledgeBaseId=kb_id, dataSourceId=ds_id
        )["dataSource"]["status"]
        if status in ("AVAILABLE", "ACTIVE"):
            logger.info("  Data source %s: %s", status, ds_id)
            return
        if status in ("FAILED", "DELETE_UNSUCCESSFUL"):
            raise RuntimeError(f"Data source {ds_id} status={status}")
        logger.info("  Data source status=%s (waiting…)", status)
        time.sleep(10)
    raise TimeoutError(f"Data source {ds_id} not available within {timeout}s")


def find_kb_by_name(bedrock_agent, name: str) -> Optional[Dict[str, Any]]:
    token = None
    while True:
        kwargs: Dict[str, Any] = {"maxResults": 100}
        if token:
            kwargs["nextToken"] = token
        resp = bedrock_agent.list_knowledge_bases(**kwargs)
        for item in resp.get("knowledgeBaseSummaries", []):
            if item.get("name") == name:
                return item
        token = resp.get("nextToken")
        if not token:
            return None


def ensure_managed_kb_with_acl(
    bedrock_agent,
    *,
    role_arn: str,
    bucket: str,
    account_id: str,
    acl_uri: str,
    user_id: str = CONTEXT_ACL_USER,
    acl_enabled: bool = CONTEXT_ACL_ENABLED_DEFAULT,
) -> Dict[str, str]:
    """Create/reuse Managed KB + per-user S3 data source (ACL optional).

    Legacy names (``agentic-work-kb``, ``agentic-work-context``) are deleted
    and replaced by a new ``MANAGED_KB_NAME`` KB — not renamed in place.
    """
    logger.info(
        "[context] Ensuring Managed KB %s (user=%s acl_enabled=%s)",
        MANAGED_KB_NAME,
        user_id,
        acl_enabled,
    )
    prefixes = docs_prefixes(user_id)

    # Drop legacy Managed KBs so we recreate under the current name.
    for legacy_name in MANAGED_KB_NAME_LEGACY_NAMES:
        legacy = find_kb_by_name(bedrock_agent, legacy_name)
        if not legacy:
            continue
        legacy_id = legacy["knowledgeBaseId"]
        logger.info(
            "  Deleting legacy Managed KB %s (%s) before creating %s",
            legacy_name,
            legacy_id,
            MANAGED_KB_NAME,
        )
        _delete_knowledge_base(bedrock_agent, legacy_id)

    existing = find_kb_by_name(bedrock_agent, MANAGED_KB_NAME)
    if existing:
        kb_id = existing["knowledgeBaseId"]
        details = bedrock_agent.get_knowledge_base(knowledgeBaseId=kb_id)[
            "knowledgeBase"
        ]
        kb_type = details.get("knowledgeBaseConfiguration", {}).get("type")
        if kb_type == "MANAGED":
            wait_kb_active(bedrock_agent, kb_id)
            ds_id = ensure_acl_s3_data_source(
                bedrock_agent,
                kb_id=kb_id,
                bucket=bucket,
                account_id=account_id,
                acl_uri=acl_uri,
                prefixes=prefixes,
                user_id=user_id,
                acl_enabled=acl_enabled,
            )
            return {
                "knowledge_base_id": kb_id,
                "knowledge_base_arn": details["knowledgeBaseArn"],
                "knowledge_base_name": MANAGED_KB_NAME,
                "data_source_id": ds_id,
            }
        logger.warning("  Existing KB %s is type=%s; recreating as MANAGED", kb_id, kb_type)
        _delete_knowledge_base(bedrock_agent, kb_id)

    resp = bedrock_agent.create_knowledge_base(
        name=MANAGED_KB_NAME,
        description=(
            "Managed KB for agentic-work "
            f"(Documents markdown user={user_id} acl={acl_enabled})"
        ),
        roleArn=role_arn,
        tags={project_name: "true", "kb-type": "managed", "purpose": "aws-context"},
        knowledgeBaseConfiguration={
            "type": "MANAGED",
            "managedKnowledgeBaseConfiguration": {
                "embeddingModelType": "MANAGED",
            },
        },
    )
    kb_id = resp["knowledgeBase"]["knowledgeBaseId"]
    kb_arn = resp["knowledgeBase"]["knowledgeBaseArn"]
    logger.info("  ✓ Created Managed KB: %s", kb_id)
    wait_kb_active(bedrock_agent, kb_id)
    ds_id = ensure_acl_s3_data_source(
        bedrock_agent,
        kb_id=kb_id,
        bucket=bucket,
        account_id=account_id,
        acl_uri=acl_uri,
        prefixes=prefixes,
        user_id=user_id,
        acl_enabled=acl_enabled,
    )
    return {
        "knowledge_base_id": kb_id,
        "knowledge_base_arn": kb_arn,
        "knowledge_base_name": MANAGED_KB_NAME,
        "data_source_id": ds_id,
    }


def _managed_ds_config(
    bucket: str,
    account_id: str,
    prefixes: List[str],
    *,
    acl_enabled: bool = False,
    acl_uri: str = "",
) -> Dict[str, Any]:
    connector: Dict[str, Any] = {
        "type": "S3",
        "version": "1",
        "aclEnabled": bool(acl_enabled),
        "connectionConfiguration": {
            "bucketName": bucket,
            "bucketOwnerAccountId": account_id,
        },
        # Do not set inclusionPatterns here. Managed KB S3 connector
        # treats patterns like ``.*\.md`` as matching nothing (scanned=0)
        # even when objects exist under inclusionPrefixes. Scope with
        # prefixes only; markdown publish paths already end in .md.
        "filterConfiguration": {
            "inclusionPrefixes": prefixes,
        },
    }
    if acl_enabled:
        if not acl_uri:
            raise ValueError("acl_uri required when acl_enabled=True")
        connector["aclConfiguration"] = {
            "globalAccessControlListS3Uri": acl_uri,
        }
    return {
        "type": "MANAGED_KNOWLEDGE_BASE_CONNECTOR",
        "managedKnowledgeBaseConnectorConfiguration": {
            "mediaExtractionConfiguration": {
                "imageExtractionConfiguration": {
                    "imageExtractionStatus": "ENABLED"
                },
                "audioExtractionConfiguration": {
                    "audioExtractionStatus": "ENABLED"
                },
                "videoExtractionConfiguration": {
                    "videoExtractionStatus": "ENABLED"
                },
            },
            "deletionProtectionConfiguration": {
                "deletionProtectionStatus": "DISABLED",
            },
            "connectorParameters": connector,
        },
    }


def ensure_acl_s3_data_source(
    bedrock_agent,
    *,
    kb_id: str,
    bucket: str,
    account_id: str,
    acl_uri: str,
    prefixes: List[str],
    user_id: str = CONTEXT_ACL_USER,
    acl_enabled: bool = CONTEXT_ACL_ENABLED_DEFAULT,
) -> str:
    """Ensure per-user DS ``agentic-work-{user}-s3`` (ACL optional at create time)."""
    ds_name = documents_data_source_name(user_id)
    # Previous shared DS name + legacy KB name variants.
    legacy_ds_names = {
        f"{MANAGED_KB_NAME}-s3-acl",
        *(f"{name}-s3-acl" for name in MANAGED_KB_NAME_LEGACY_NAMES),
    }
    # Before the full-email segment the DS was named after the email local-part
    # (``agentic-work-kyopark2014-s3``). Adopt it so it is renamed/recreated for
    # the new prefixes instead of being left behind next to the new one.
    _login = (user_id or "").strip().lower()
    if "@" in _login:
        legacy_ds_names.add(f"{project_name}-{_login.split('@', 1)[0]}-s3")
    primary_prefix = docs_prefixes(user_id)[0] if prefixes else ""
    desired_cfg = _managed_ds_config(
        bucket,
        account_id,
        prefixes,
        acl_enabled=acl_enabled,
        acl_uri=acl_uri,
    )
    listed = bedrock_agent.list_data_sources(knowledgeBaseId=kb_id, maxResults=100)
    for ds in listed.get("dataSourceSummaries", []):
        name = ds.get("name") or ""
        if name not in (ds_name, *legacy_ds_names):
            continue
        ds_id = ds["dataSourceId"]
        details = bedrock_agent.get_data_source(
            knowledgeBaseId=kb_id, dataSourceId=ds_id
        )["dataSource"]
        connector = (
            details.get("dataSourceConfiguration", {})
            .get("managedKnowledgeBaseConnectorConfiguration", {})
        )
        params = connector.get("connectorParameters") or {}
        if isinstance(params, str):
            try:
                params = json.loads(params)
            except json.JSONDecodeError:
                params = {}
        filters = params.get("filterConfiguration") or {}
        existing_prefixes = list(filters.get("inclusionPrefixes") or [])
        prefixes_ok = sorted(existing_prefixes) == sorted(prefixes)
        prefix_covered = bool(primary_prefix) and primary_prefix in existing_prefixes
        has_patterns = bool(filters.get("inclusionPatterns"))
        existing_acl = params.get("aclEnabled") is True
        acl_mode_ok = existing_acl == bool(acl_enabled)
        acl_uri_ok = True
        if acl_enabled:
            acl_cfg = params.get("aclConfiguration") or {}
            acl_uri_ok = acl_cfg.get("globalAccessControlListS3Uri") == acl_uri
        if (
            acl_mode_ok
            and (prefixes_ok or prefix_covered)
            and not has_patterns
            and acl_uri_ok
        ):
            if details.get("name") != ds_name:
                logger.info("  Renaming data source %s → %s", details.get("name"), ds_name)
                # Do not echo GetDataSource's dataSourceConfiguration back:
                # connectorParameters often arrives as a JSON string and
                # UpdateDataSource rejects it ("Invalid connector parameters format").
                # Also: aclEnabled cannot be flipped via update — recreate instead.
                try:
                    bedrock_agent.update_data_source(
                        knowledgeBaseId=kb_id,
                        dataSourceId=ds_id,
                        name=ds_name,
                        description=(
                            f"S3 source for {user_id} "
                            f"({storage_user_id(user_id)}/documents/markdown, "
                            f"acl={acl_enabled})"
                        ),
                        dataSourceConfiguration=desired_cfg,
                    )
                except ClientError as e:
                    # Name is cosmetic; reuse the matching DS if rename fails.
                    logger.warning(
                        "  Rename to %s failed (%s); reusing %s as-is",
                        ds_name,
                        e.response.get("Error", {}).get("Message", e),
                        details.get("name"),
                    )
            logger.info(
                "  Reusing data source: %s (%s) acl_enabled=%s",
                ds_name if details.get("name") == ds_name else details.get("name"),
                ds_id,
                existing_acl,
            )
            wait_data_source_available(bedrock_agent, kb_id, ds_id)
            return ds_id

        # Recreate target DS, or migrate legacy shared DS for this user's prefixes.
        owns_prefixes = prefixes_ok or prefix_covered
        if name != ds_name and not (name in legacy_ds_names and owns_prefixes):
            continue
        reason = (
            f"acl_enabled {existing_acl}→{acl_enabled}"
            if not acl_mode_ok
            else (
                "prefixes/ACL URI/patterns mismatch"
                if (not owns_prefixes) or has_patterns or not acl_uri_ok
                else "config mismatch"
            )
        )
        logger.warning(
            "  Data source %s needs recreate (%s); deleting", ds_id, reason
        )
        bedrock_agent.delete_data_source(knowledgeBaseId=kb_id, dataSourceId=ds_id)
        for _ in range(90):
            ids = [
                x["dataSourceId"]
                for x in bedrock_agent.list_data_sources(
                    knowledgeBaseId=kb_id, maxResults=100
                ).get("dataSourceSummaries", [])
            ]
            if ds_id not in ids:
                break
            time.sleep(10)
        break

    logger.info(
        "  Creating Managed S3 data source %s (aclEnabled=%s, prefixes=%s)",
        ds_name,
        acl_enabled,
        prefixes,
    )
    resp = bedrock_agent.create_data_source(
        knowledgeBaseId=kb_id,
        name=ds_name,
        description=(
            f"S3 source for {user_id} "
            f"({storage_user_id(user_id)}/documents/markdown, acl={acl_enabled})"
        ),
        dataDeletionPolicy="RETAIN",
        dataSourceConfiguration=desired_cfg,
        vectorIngestionConfiguration={
            "parsingConfiguration": {"parsingStrategy": "SMART_PARSING"},
        },
    )
    ds_id = resp["dataSource"]["dataSourceId"]
    logger.info("  ✓ Data source created: %s (%s)", ds_name, ds_id)
    wait_data_source_available(bedrock_agent, kb_id, ds_id)
    return ds_id


def _delete_knowledge_base(bedrock_agent, kb_id: str) -> None:
    try:
        for ds in bedrock_agent.list_data_sources(
            knowledgeBaseId=kb_id, maxResults=100
        ).get("dataSourceSummaries", []):
            try:
                bedrock_agent.delete_data_source(
                    knowledgeBaseId=kb_id, dataSourceId=ds["dataSourceId"]
                )
            except ClientError:
                pass
        bedrock_agent.delete_knowledge_base(knowledgeBaseId=kb_id)
        for _ in range(40):
            try:
                bedrock_agent.get_knowledge_base(knowledgeBaseId=kb_id)
                time.sleep(5)
            except ClientError as e:
                if e.response["Error"]["Code"] == "ResourceNotFoundException":
                    return
                raise
    except ClientError as e:
        if e.response["Error"]["Code"] != "ResourceNotFoundException":
            raise


def resolve_businfo(glue, account_id: str) -> Dict[str, str]:
    bus_cfg = load_json(BUS_CONFIG_PATH)
    try:
        glue.get_database(Name=GLUE_DATABASE)
    except ClientError as e:
        raise RuntimeError(
            f"Glue database '{GLUE_DATABASE}' not found. "
            "Install analytics-for-bus-schedule first."
        ) from e
    table = glue.get_table(DatabaseName=GLUE_DATABASE, Name=GLUE_TABLE)["Table"]
    location = (table.get("StorageDescriptor") or {}).get("Location", "")
    bucket = bus_cfg.get("bucketName") or f"businfo-{account_id}-{region}"
    if location.startswith("s3://"):
        bucket = location[5:].split("/", 1)[0]
    return {
        "glue_database": GLUE_DATABASE,
        "glue_table": GLUE_TABLE,
        "glue_table_arn": (
            f"arn:aws:glue:{region}:{account_id}:table/{GLUE_DATABASE}/{GLUE_TABLE}"
        ),
        "glue_query_table": GLUE_QUERY_TABLE,
        "glue_query_table_arn": (
            f"arn:aws:glue:{region}:{account_id}:table/{GLUE_DATABASE}/{GLUE_QUERY_TABLE}"
        ),
        "s3_bucket": bucket,
        "s3_location": location or f"s3://{bucket}/businfo/",
        "catalog_arn": f"arn:aws:glue:{region}:{account_id}:catalog",
    }


def _run_athena(athena, sql: str, database: str, output_location: str) -> None:
    qe = athena.start_query_execution(
        QueryString=sql,
        QueryExecutionContext={"Database": database},
        ResultConfiguration={"OutputLocation": output_location},
    )["QueryExecutionId"]
    deadline = time.time() + 180
    while time.time() < deadline:
        status = athena.get_query_execution(QueryExecutionId=qe)["QueryExecution"][
            "Status"
        ]
        state = status["State"]
        if state == "SUCCEEDED":
            return
        if state in ("FAILED", "CANCELLED"):
            raise RuntimeError(
                f"Athena {state}: {status.get('StateChangeReason', status)}"
            )
        time.sleep(1)
    raise TimeoutError(f"Athena query {qe} timed out")


def ensure_businfo_parquet(glue, athena, s3, bus: Dict[str, str], account_id: str) -> Dict[str, str]:
    logger.info("[context] Ensuring Glue query table %s", GLUE_QUERY_TABLE)
    bucket = bus["s3_bucket"]
    ext_location = f"s3://{bucket}/{GLUE_QUERY_TABLE}/"
    athena_out = f"s3://aws-athena-query-results-{account_id}-{region}/"
    try:
        glue.get_table(DatabaseName=GLUE_DATABASE, Name=GLUE_QUERY_TABLE)
        _run_athena(athena, f"DROP TABLE IF EXISTS {GLUE_QUERY_TABLE}", GLUE_DATABASE, athena_out)
        paginator = s3.get_paginator("list_objects_v2")
        for page in paginator.paginate(Bucket=bucket, Prefix=f"{GLUE_QUERY_TABLE}/"):
            objs = [{"Key": o["Key"]} for o in page.get("Contents", [])]
            if objs:
                s3.delete_objects(Bucket=bucket, Delete={"Objects": objs})
    except ClientError as e:
        if e.response["Error"]["Code"] not in ("EntityNotFoundException",):
            raise
    _run_athena(
        athena,
        f"""
        CREATE TABLE {GLUE_QUERY_TABLE}
        WITH (
          format = 'PARQUET',
          external_location = '{ext_location}'
        ) AS
        SELECT timestamp, routeid, remainseatcnt, plateno, predicttime,
               partition_0, partition_1, partition_2, partition_3
        FROM {GLUE_TABLE}
        """.strip(),
        GLUE_DATABASE,
        athena_out,
    )
    logger.info("  ✓ %s @ %s", GLUE_QUERY_TABLE, ext_location)
    return {
        "glue_query_table": GLUE_QUERY_TABLE,
        "glue_query_table_arn": bus["glue_query_table_arn"],
        "glue_query_s3_location": ext_location,
    }


def ensure_catalog_discovery(glue) -> str:
    current = glue.get_catalog_discovery().get("Mode", "OPTED_OUT")
    if current == "OPTED_IN":
        return current
    glue.put_catalog_discovery(Mode="OPTED_IN")
    return glue.get_catalog_discovery().get("Mode", "UNKNOWN")


def create_context_iam_roles(
    iam, account_id: str, kb_arn: str, bus: Dict[str, str]
) -> Dict[str, str]:
    logger.info("[context] Creating Context IAM roles")
    catalog_arn = bus["catalog_arn"]
    bucket = bus["s3_bucket"]
    db = bus["glue_database"]

    glue_ingestion = f"role-context-glue-ingestion-for-{project_name}"
    glue_access = f"role-context-glue-access-for-{project_name}"
    kb_ingestion = f"role-context-kb-ingestion-for-{project_name}"
    kb_access = f"role-context-kb-access-for-{project_name}"

    glue_ingestion_arn = create_or_update_role(
        iam,
        glue_ingestion,
        {
            "Version": "2012-10-17",
            "Statement": [
                {
                    "Sid": "AllowGlueToAssumeRole",
                    "Effect": "Allow",
                    "Principal": {"Service": "glue.amazonaws.com"},
                    "Action": "sts:AssumeRole",
                    "Condition": {
                        "StringEquals": {"aws:SourceAccount": account_id},
                        "ArnLike": {
                            "aws:SourceArn": [catalog_arn, f"{catalog_arn}/*"]
                        },
                    },
                }
            ],
        },
        "AWS Context Glue ingestion for agentic-work",
    )
    put_inline_policy(
        iam,
        glue_ingestion,
        "context-glue-ingestion",
        {
            "Version": "2012-10-17",
            "Statement": [
                {
                    "Sid": "IngestFromGlueDataCatalog",
                    "Effect": "Allow",
                    "Action": "context:IngestAgentContext",
                    "Resource": "*",
                    "Condition": {
                        "ArnLike": {
                            "context:SourceArn": [catalog_arn, f"{catalog_arn}/*"]
                        },
                        "StringEquals": {
                            "aws:ResourceAccount": "${aws:PrincipalAccount}"
                        },
                    },
                },
                {
                    "Sid": "SendGlueMetadata",
                    "Effect": "Allow",
                    "Action": "glue:SendMetadata",
                    "Resource": catalog_arn,
                },
            ],
        },
    )

    glue_access_arn = create_or_update_role(
        iam,
        glue_access,
        {
            "Version": "2012-10-17",
            "Statement": [
                {
                    "Sid": "AllowAWSContextToAssumeRole",
                    "Effect": "Allow",
                    "Principal": {"Service": "context.amazonaws.com"},
                    "Action": ["sts:AssumeRole", "sts:SetContext"],
                    "Condition": {
                        "StringEquals": {"aws:SourceAccount": account_id},
                        "ArnLike": {
                            "aws:SourceArn": f"arn:aws:context:{region}:{account_id}:*"
                        },
                    },
                }
            ],
        },
        "AWS Context Glue data access for agentic-work",
    )
    put_inline_policy(
        iam,
        glue_access,
        "context-glue-data-access",
        {
            "Version": "2012-10-17",
            "Statement": [
                {
                    "Sid": "ReadGlueTable",
                    "Effect": "Allow",
                    "Action": [
                        "glue:GetDatabase",
                        "glue:GetDatabases",
                        "glue:GetTable",
                        "glue:GetTables",
                        "glue:GetPartition",
                        "glue:GetPartitions",
                    ],
                    "Resource": [
                        catalog_arn,
                        f"arn:aws:glue:{region}:{account_id}:database/{db}",
                        f"arn:aws:glue:{region}:{account_id}:table/{db}/*",
                    ],
                },
                {
                    "Sid": "ReadTableData",
                    "Effect": "Allow",
                    "Action": ["s3:ListBucket", "s3:GetObject"],
                    "Resource": [
                        f"arn:aws:s3:::{bucket}",
                        f"arn:aws:s3:::{bucket}/*",
                    ],
                    "Condition": {
                        "StringEquals": {"aws:ResourceAccount": account_id}
                    },
                },
                {
                    "Sid": "GetLakeFormationDataAccess",
                    "Effect": "Allow",
                    "Action": "lakeformation:GetDataAccess",
                    "Resource": "*",
                },
            ],
        },
    )

    kb_ingestion_arn = create_or_update_role(
        iam,
        kb_ingestion,
        {
            "Version": "2012-10-17",
            "Statement": [
                {
                    "Sid": "AllowBedrockToAssumeRole",
                    "Effect": "Allow",
                    "Principal": {"Service": "bedrock.amazonaws.com"},
                    "Action": "sts:AssumeRole",
                    "Condition": {
                        "StringEquals": {"aws:SourceAccount": account_id},
                        "ArnEquals": {"aws:SourceArn": kb_arn},
                    },
                }
            ],
        },
        "AWS Context Managed KB ingestion for agentic-work",
    )
    put_inline_policy(
        iam,
        kb_ingestion,
        "context-kb-ingestion",
        {
            "Version": "2012-10-17",
            "Statement": [
                {
                    "Sid": "IngestFromKnowledgeBase",
                    "Effect": "Allow",
                    "Action": "context:IngestAgentContext",
                    "Resource": "*",
                    "Condition": {"ArnEquals": {"context:SourceArn": kb_arn}},
                },
                {
                    "Sid": "SendKnowledgeBaseEntities",
                    "Effect": "Allow",
                    "Action": "bedrock:SendKnowledgeBaseEntities",
                    "Resource": kb_arn,
                },
            ],
        },
    )

    kb_access_arn = create_or_update_role(
        iam,
        kb_access,
        {
            "Version": "2012-10-17",
            "Statement": [
                {
                    "Sid": "AllowAWSContextToAssumeRole",
                    "Effect": "Allow",
                    "Principal": {"Service": "context.amazonaws.com"},
                    "Action": ["sts:AssumeRole", "sts:SetContext"],
                    "Condition": {
                        "StringEquals": {"aws:SourceAccount": account_id},
                        "ArnLike": {
                            "aws:SourceArn": f"arn:aws:context:{region}:{account_id}:*"
                        },
                    },
                }
            ],
        },
        "AWS Context Managed KB data access for agentic-work",
    )
    put_inline_policy(
        iam,
        kb_access,
        "context-kb-data-access",
        {
            "Version": "2012-10-17",
            "Statement": [
                {
                    "Sid": "ReadKnowledgeBase",
                    "Effect": "Allow",
                    "Action": [
                        "bedrock:Retrieve",
                        "bedrock:GetDocumentContent",
                        "bedrock:GetKnowledgeBase",
                    ],
                    "Resource": kb_arn,
                }
            ],
        },
    )

    return {
        "glue_ingestion_role_name": glue_ingestion,
        "glue_ingestion_role_arn": glue_ingestion_arn,
        "glue_access_role_name": glue_access,
        "glue_access_role_arn": glue_access_arn,
        "kb_ingestion_role_name": kb_ingestion,
        "kb_ingestion_role_arn": kb_ingestion_arn,
        "kb_access_role_name": kb_access,
        "kb_access_role_arn": kb_access_arn,
    }


def find_connection_by_name(context_client, name: str) -> Optional[Dict[str, Any]]:
    token = None
    while True:
        kwargs: Dict[str, Any] = {"maxResults": 50}
        if token:
            kwargs["nextToken"] = token
        resp = context_client.list_connections(**kwargs)
        for item in resp.get("items", []):
            if item.get("name") == name:
                return item
        token = resp.get("nextToken")
        if not token:
            return None


def find_agent_context_by_name(
    context_client, name: str
) -> Optional[Dict[str, Any]]:
    token = None
    while True:
        kwargs: Dict[str, Any] = {"maxResults": 50}
        if token:
            kwargs["nextToken"] = token
        resp = context_client.list_agent_contexts(**kwargs)
        for item in resp.get("items", []):
            if item.get("name") == name:
                return item
        token = resp.get("nextToken")
        if not token:
            return None


def wait_connection_active(context_client, connection_id: str, timeout: int = 300):
    deadline = time.time() + timeout
    while time.time() < deadline:
        conn = context_client.get_connection(connectionId=connection_id)
        status = conn.get("status")
        if status == "ACTIVE":
            return {
                "id": connection_id,
                "arn": conn.get("arn") or conn.get("connectionArn", ""),
            }
        if status in ("FAILED", "DELETED"):
            raise RuntimeError(f"Connection {connection_id} status={status}")
        time.sleep(5)
    raise TimeoutError(f"Connection {connection_id} not ACTIVE")


def wait_agent_context_active(context_client, agent_context_id: str, timeout: int = 600):
    deadline = time.time() + timeout
    while time.time() < deadline:
        ac = context_client.get_agent_context(agentContextId=agent_context_id)
        status = ac.get("status")
        if status == "ACTIVE":
            return {
                "id": agent_context_id,
                "arn": ac.get("arn") or ac.get("agentContextArn", ""),
            }
        if status in ("FAILED", "DELETED"):
            raise RuntimeError(f"Agent Context {agent_context_id} status={status}")
        logger.info("  Agent Context status=%s (waiting…)", status)
        time.sleep(8)
    raise TimeoutError(f"Agent Context {agent_context_id} not ACTIVE")


def create_glue_connection(context_client, roles: Dict[str, str], bus: Dict[str, str]):
    existing = find_connection_by_name(context_client, GLUE_CONNECTION_NAME)
    if existing:
        return wait_connection_active(context_client, existing["id"])
    resp = context_client.create_connection(
        name=GLUE_CONNECTION_NAME,
        dataSource={
            "type": "GLUE_DATA_CATALOG",
            "location": {"arn": bus["catalog_arn"]},
        },
        scope={
            "selectors": [
                {
                    "path": [
                        {"level": "glueService", "id": "GLUE"},
                        {"level": "glueDatabase", "id": bus["glue_database"]},
                    ]
                }
            ]
        },
        accessConfig={"iamRole": {"roleArn": roles["glue_access_role_arn"]}},
        ingestionConfig={"roleArn": roles["glue_ingestion_role_arn"]},
    )
    return wait_connection_active(context_client, resp["id"])


def create_kb_connection(context_client, roles: Dict[str, str], kb: Dict[str, str]):
    existing = find_connection_by_name(context_client, KB_CONNECTION_NAME)
    if existing:
        conn = context_client.get_connection(connectionId=existing["id"])
        location_arn = (
            (conn.get("dataSource") or {}).get("location") or {}
        ).get("arn")
        if location_arn == kb["knowledge_base_arn"]:
            return wait_connection_active(context_client, existing["id"])
        logger.info(
            "  KB connection points to %s; recreating for %s",
            location_arn,
            kb["knowledge_base_arn"],
        )
        # Agent Context holds the connection — remove it before deleting.
        ac = find_agent_context_by_name(context_client, AGENT_CONTEXT_NAME)
        if ac:
            context_client.delete_agent_context(agentContextId=ac["id"])
            wait_gone_agent_context(context_client, ac["id"])
            logger.info("  ✓ Deleted Agent Context (KB ARN change): %s", ac["id"])
        context_client.delete_connection(
            connectionId=existing["id"], deletionMode="DELETE"
        )
        wait_gone_connection(context_client, existing["id"])
        logger.info("  ✓ Deleted stale KB connection: %s", existing["id"])
    resp = context_client.create_connection(
        name=KB_CONNECTION_NAME,
        dataSource={
            "type": "BEDROCK_KNOWLEDGE_BASE",
            "location": {"arn": kb["knowledge_base_arn"]},
        },
        accessConfig={"iamRole": {"roleArn": roles["kb_access_role_arn"]}},
        ingestionConfig={"roleArn": roles["kb_ingestion_role_arn"]},
    )
    return wait_connection_active(context_client, resp["id"])


def create_agent_context(
    context_client, glue_conn: Dict[str, str], kb_conn: Dict[str, str], bus: Dict[str, str]
):
    existing = find_agent_context_by_name(context_client, AGENT_CONTEXT_NAME)
    if existing:
        return wait_agent_context_active(context_client, existing["id"])
    resp = context_client.create_agent_context(
        name=AGENT_CONTEXT_NAME,
        description=(
            "agentic-work Agent Context: Documents markdown (ACL) + businfo Glue"
        ),
        connectionMappings=[
            {
                "connectionId": glue_conn["id"],
                "ontologyMappings": [{"ontologyId": DATA_ONTOLOGY_ARN}],
                "pathSegments": [
                    {"level": "glueDatabase", "id": bus["glue_database"]},
                ],
            },
            {
                "connectionId": kb_conn["id"],
                "ontologyMappings": [
                    {"ontologyId": ENTERPRISE_ONTOLOGY_ARN},
                    {"ontologyId": BUSINESS_PROCESS_ONTOLOGY_ARN},
                ],
            },
        ],
    )
    return wait_agent_context_active(context_client, resp["id"])


def persist_config(cfg: Dict[str, Any]) -> None:
    save_json(CONFIG_PATH, cfg)
    # Mirror keys used by Agent UI / aws-context MCP.
    mirror_keys = {
        k: cfg[k]
        for k in (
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
            "data_source_id",
            "context_knowledge_base_id",
            "context_knowledge_base_arn",
            "context_data_source_id",
            "ob_note_data_source_id",
            "ob_note_data_source_name",
            "ob_note_s3_bucket",
            "ob_note_s3_prefix",
            "ob_docs_url",
            "context_acl_user",
            "context_docs_prefixes",
            "context_acl_s3_uri",
            "acl_enabled",
            "access_control",
            "glue_database",
            "glue_table",
            "glue_table_arn",
            "glue_query_table",
            "glue_query_table_arn",
            "aws_context_mcp_runtime_arn",
            "aws_context_mcp_url",
            "aws_context_mcp_region",
            "aws_context_mcp_role",
            "aws_context_mcp_ecr_repository",
            "aws_context_mcp_image_tag",
        )
        if k in cfg
    }
    for path in (APP_CONFIG_PATH, LANGGRAPH_CONFIG_PATH):
        if path.exists() or path == APP_CONFIG_PATH:
            merge_config_keys(path, mirror_keys)
    logger.info("  ✓ Saved %s (+ application/langgraph config mirrors)", CONFIG_PATH)


def deploy_aws_context_mcp() -> int:
    if not AWS_CONTEXT_INSTALLER.is_file():
        logger.error("Missing %s", AWS_CONTEXT_INSTALLER)
        return 1
    logger.info("[context] Deploying aws-context MCP (%s)", AWS_CONTEXT_INSTALLER)
    result = subprocess.run(
        [sys.executable, str(AWS_CONTEXT_INSTALLER)],
        cwd=str(AWS_CONTEXT_INSTALLER.parent),
        check=False,
    )
    return int(result.returncode)


def uninstall_aws_context_mcp(*, yes: bool = False) -> int:
    if not AWS_CONTEXT_UNINSTALLER.is_file():
        logger.error("Missing %s", AWS_CONTEXT_UNINSTALLER)
        return 1
    cmd = [sys.executable, str(AWS_CONTEXT_UNINSTALLER)]
    if yes:
        cmd.append("--yes")
    result = subprocess.run(
        cmd, cwd=str(AWS_CONTEXT_UNINSTALLER.parent), check=False
    )
    return int(result.returncode)


def install_aws_context_stack(
    *,
    skip_aws_context: bool = False,
    s3_bucket_name: Optional[str] = None,
    acl_enabled: Optional[bool] = None,
) -> Dict[str, Any]:
    """Install Managed KB (+ optional ACL) + Glue + Agent Context (+ optional MCP)."""
    c = _clients()
    account_id = c["account_id"]
    bucket = s3_bucket_name or c["s3_bucket"]
    acl_on = resolve_acl_enabled(acl_enabled)
    logger.info("=" * 60)
    logger.info("agentic-work AWS Context stack")
    logger.info("Account=%s Region=%s Bucket=%s", account_id, region, bucket)
    logger.info("ACL enabled=%s user=%s", acl_on, CONTEXT_ACL_USER)
    logger.info("=" * 60)

    # Ensure bucket exists (full installer creates it; --aws-context-only may not).
    try:
        c["s3"].head_bucket(Bucket=bucket)
    except ClientError as e:
        raise RuntimeError(
            f"S3 bucket {bucket} not found. Run full installer.py first "
            "(or create the storage bucket)."
        ) from e

    acl_uri = ""
    if acl_on:
        acl_uri = ensure_global_acl_file(c["s3"], bucket, CONTEXT_ACL_USER)
    ob_bucket = ob_note_bucket_name(account_id)
    kb_role_arn = create_managed_kb_role(
        c["iam"], account_id, bucket, extra_buckets=[ob_bucket]
    )
    kb = ensure_managed_kb_with_acl(
        c["bedrock_agent"],
        role_arn=kb_role_arn,
        bucket=bucket,
        account_id=account_id,
        acl_uri=acl_uri,
        user_id=CONTEXT_ACL_USER,
        acl_enabled=acl_on,
    )
    ob_note_ds_id = ensure_ob_note_data_source(
        c["bedrock_agent"],
        kb_id=kb["knowledge_base_id"],
        account_id=account_id,
        acl_enabled=False,  # vault DS stays open for Context demos
    )

    bus = resolve_businfo(c["glue"], account_id)
    discovery = ensure_catalog_discovery(c["glue"])
    query_table = ensure_businfo_parquet(
        c["glue"], c["athena"], c["s3"], bus, account_id
    )
    roles = create_context_iam_roles(
        c["iam"], account_id, kb["knowledge_base_arn"], bus
    )
    glue_conn = create_glue_connection(c["context"], roles, bus)
    kb_conn = create_kb_connection(c["context"], roles, kb)
    agent_ctx = create_agent_context(c["context"], glue_conn, kb_conn, bus)

    cfg: Dict[str, Any] = {
        "projectName": project_name,
        "accountId": account_id,
        "region": region,
        "deploymentStatus": "installed",
        "catalogDiscoveryMode": discovery,
        "agent_context_id": agent_ctx["id"],
        "agent_context_arn": agent_ctx["arn"],
        "agent_context_name": AGENT_CONTEXT_NAME,
        "glue_connection_id": glue_conn["id"],
        "glue_connection_arn": glue_conn["arn"],
        "glue_connection_name": GLUE_CONNECTION_NAME,
        "kb_connection_id": kb_conn["id"],
        "kb_connection_arn": kb_conn["arn"],
        "kb_connection_name": KB_CONNECTION_NAME,
        "knowledge_base_id": kb["knowledge_base_id"],
        "knowledge_base_arn": kb["knowledge_base_arn"],
        "knowledge_base_name": kb["knowledge_base_name"],
        "context_knowledge_base_id": kb["knowledge_base_id"],
        "context_knowledge_base_arn": kb["knowledge_base_arn"],
        "context_data_source_id": kb["data_source_id"],
        "data_source_id": kb["data_source_id"],
        "ob_note_data_source_id": ob_note_ds_id,
        "ob_note_data_source_name": OB_NOTE_DS_NAME,
        "ob_note_s3_bucket": ob_bucket,
        "ob_note_s3_prefix": OB_NOTE_PREFIX,
        "ob_docs_url": "https://vault.my-agentic-ai.click",
        "context_acl_user": CONTEXT_ACL_USER,
        "context_docs_prefixes": docs_prefixes(CONTEXT_ACL_USER),
        "context_acl_s3_uri": acl_uri,
        "acl_enabled": acl_on,
        "s3_bucket": bucket,
        "managed_kb_role_arn": kb_role_arn,
        "glue_database": bus["glue_database"],
        "glue_table": bus["glue_table"],
        "glue_table_arn": bus["glue_table_arn"],
        "glue_query_table": query_table["glue_query_table"],
        "glue_query_table_arn": query_table["glue_query_table_arn"],
        "glue_query_s3_location": query_table["glue_query_s3_location"],
        "businfo_s3_bucket": bus["s3_bucket"],
        "businfo_s3_location": bus["s3_location"],
        "catalog_arn": bus["catalog_arn"],
        **roles,
        "ontologies": {
            "glue": DATA_ONTOLOGY_ARN,
            "kb": [ENTERPRISE_ONTOLOGY_ARN, BUSINESS_PROCESS_ONTOLOGY_ARN],
        },
        "access_control": {
            "mode": "managed_kb_s3_acl" if acl_on else "open",
            "acl_enabled": acl_on,
            "acl_user": CONTEXT_ACL_USER,
            "tip_enabled": False,
            "notes": (
                (
                    "S3 global ACL ALLOW only for context_acl_user. "
                    "aws-context MCP uses service credentials (no end-user TIP). "
                    "User-scoped Context retrieval requires Trusted Identity Propagation."
                )
                if acl_on
                else (
                    "Managed KB ACL disabled for AWS Context demo "
                    "(aclEnabled=false on per-user DS). "
                    "Re-enable with installer --enable-kb-acl (recreates DS)."
                )
            ),
        },
    }

    existing = load_json(CONFIG_PATH)
    for key, value in existing.items():
        if key.startswith("aws_context_mcp_") and key not in cfg:
            cfg[key] = value

    persist_config(cfg)

    if not skip_aws_context:
        rc = deploy_aws_context_mcp()
        if rc != 0:
            logger.warning("aws-context MCP deploy returned %s", rc)
        else:
            # Reload MCP keys mirrored by the MCP installer into langgraph config.
            lg = load_json(LANGGRAPH_CONFIG_PATH)
            for key in (
                "aws_context_mcp_runtime_arn",
                "aws_context_mcp_url",
                "aws_context_mcp_region",
                "aws_context_mcp_role",
                "aws_context_mcp_ecr_repository",
                "aws_context_mcp_image_tag",
            ):
                if lg.get(key):
                    cfg[key] = lg[key]
            persist_config(cfg)
    else:
        logger.info("Skipping aws-context MCP deploy")

    logger.info("✓ AWS Context stack installed (agent_context_id=%s)", cfg["agent_context_id"])
    return cfg


def _delete_role(iam, role_name: str) -> bool:
    try:
        iam.get_role(RoleName=role_name)
    except ClientError as e:
        if e.response["Error"]["Code"] == "NoSuchEntity":
            return False
        raise
    for p in iam.list_attached_role_policies(RoleName=role_name).get(
        "AttachedPolicies", []
    ):
        iam.detach_role_policy(RoleName=role_name, PolicyArn=p["PolicyArn"])
    for pname in iam.list_role_policies(RoleName=role_name).get("PolicyNames", []):
        iam.delete_role_policy(RoleName=role_name, PolicyName=pname)
    iam.delete_role(RoleName=role_name)
    logger.info("  ✓ Deleted role: %s", role_name)
    return True


def wait_gone_agent_context(context_client, agent_context_id: str, timeout: int = 300):
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            status = context_client.get_agent_context(
                agentContextId=agent_context_id
            ).get("status")
            if status == "DELETED":
                return
        except ClientError as e:
            if e.response["Error"]["Code"] in (
                "ResourceNotFoundException",
                "NotFoundException",
            ):
                return
            raise
        time.sleep(5)
    raise TimeoutError(f"Agent Context {agent_context_id} still present")


def wait_gone_connection(context_client, connection_id: str, timeout: int = 180):
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            status = context_client.get_connection(connectionId=connection_id).get(
                "status"
            )
            if status == "DELETED":
                return
        except ClientError as e:
            if e.response["Error"]["Code"] in (
                "ResourceNotFoundException",
                "NotFoundException",
            ):
                return
            raise
        time.sleep(5)
    raise TimeoutError(f"Connection {connection_id} still present")


def uninstall_aws_context_stack(
    *,
    yes: bool = False,
    skip_aws_context: bool = False,
    delete_managed_kb: bool = True,
) -> Dict[str, Any]:
    """Remove Agent Context, connections, context IAM, Managed KB, optional MCP."""
    c = _clients()
    cfg = load_json(CONFIG_PATH) or load_json(APP_CONFIG_PATH)

    print("Will delete (agentic-work AWS Context stack):")
    if not skip_aws_context:
        print("  - aws-context MCP AgentCore Runtime / ECR / IAM (agentic-work)")
    print(f"  - Agent Context '{AGENT_CONTEXT_NAME}'")
    print(f"  - Connections '{GLUE_CONNECTION_NAME}', '{KB_CONNECTION_NAME}'")
    print(f"  - Context IAM roles: {', '.join(CONTEXT_ROLE_NAMES)}")
    if delete_managed_kb:
        print(f"  - Managed KB '{MANAGED_KB_NAME}' (+ ACL-aware data source)")
    print(f"  - Glue query table '{GLUE_DATABASE}.{GLUE_QUERY_TABLE}' (Parquet snapshot)")
    print("Will KEEP:")
    print("  - Legacy customer-managed KB named 'agentic-work' (OpenSearch)")
    print("  - analytics-for-bus-schedule live Glue table/S3/pipeline")
    print("  - Documents markdown objects in the storage bucket")

    if not yes:
        answer = input("Proceed with AWS Context uninstall? [y/N] ").strip().lower()
        if answer not in ("y", "yes"):
            print("Aborted.")
            return {"aborted": True}

    summary: Dict[str, Any] = {}

    if not skip_aws_context:
        summary["awsContextMcp"] = uninstall_aws_context_mcp(yes=True)

    # Agent Context
    ac_id = cfg.get("agent_context_id")
    found = find_agent_context_by_name(c["context"], AGENT_CONTEXT_NAME)
    if found:
        ac_id = found["id"]
    if ac_id:
        try:
            c["context"].delete_agent_context(agentContextId=ac_id)
            wait_gone_agent_context(c["context"], ac_id)
            summary["agentContext"] = ac_id
            logger.info("  ✓ Deleted Agent Context: %s", ac_id)
        except ClientError as e:
            if e.response["Error"]["Code"] not in (
                "ResourceNotFoundException",
                "NotFoundException",
            ):
                raise

    # Connections
    deleted_conn = []
    for key, name in (
        ("glue_connection_id", GLUE_CONNECTION_NAME),
        ("kb_connection_id", KB_CONNECTION_NAME),
    ):
        cid = cfg.get(key)
        found = find_connection_by_name(c["context"], name)
        if found:
            cid = found["id"]
        if not cid:
            continue
        try:
            c["context"].delete_connection(connectionId=cid, deletionMode="DELETE")
            wait_gone_connection(c["context"], cid)
            deleted_conn.append(cid)
            logger.info("  ✓ Deleted Connection: %s", cid)
        except ClientError as e:
            if e.response["Error"]["Code"] not in (
                "ResourceNotFoundException",
                "NotFoundException",
            ):
                raise
    summary["connections"] = deleted_conn

    # Managed KB
    if delete_managed_kb:
        kb_id = cfg.get("context_knowledge_base_id") or cfg.get("knowledge_base_id")
        found_kb = find_kb_by_name(c["bedrock_agent"], MANAGED_KB_NAME)
        if found_kb:
            kb_id = found_kb["knowledgeBaseId"]
        if kb_id:
            # Only delete if it is our Managed context KB (never delete legacy agentic-work).
            try:
                details = c["bedrock_agent"].get_knowledge_base(knowledgeBaseId=kb_id)[
                    "knowledgeBase"
                ]
                if details.get("name") == MANAGED_KB_NAME:
                    _delete_knowledge_base(c["bedrock_agent"], kb_id)
                    summary["managedKb"] = kb_id
                    logger.info("  ✓ Deleted Managed KB: %s", kb_id)
            except ClientError as e:
                if e.response["Error"]["Code"] != "ResourceNotFoundException":
                    logger.warning("  Managed KB delete: %s", e)

    # IAM
    deleted_roles = []
    for name in CONTEXT_ROLE_NAMES:
        try:
            if _delete_role(c["iam"], name):
                deleted_roles.append(name)
        except ClientError as e:
            logger.warning("  Could not delete %s: %s", name, e)
    summary["iamRoles"] = deleted_roles

    # Parquet query table (shared name with aws-context project — drop only if we own snapshot)
    try:
        c["glue"].get_table(DatabaseName=GLUE_DATABASE, Name=GLUE_QUERY_TABLE)
        athena_out = f"s3://aws-athena-query-results-{c['account_id']}-{region}/"
        _run_athena(
            c["athena"],
            f"DROP TABLE IF EXISTS {GLUE_QUERY_TABLE}",
            GLUE_DATABASE,
            athena_out,
        )
        summary["queryTable"] = True
        logger.info("  ✓ Dropped %s.%s", GLUE_DATABASE, GLUE_QUERY_TABLE)
    except ClientError as e:
        if e.response["Error"]["Code"] != "EntityNotFoundException":
            logger.warning("  query table: %s", e)

    cfg.update({"deploymentStatus": "uninstalled", "deletionSummary": summary})
    for key in (
        "agent_context_id",
        "agent_context_arn",
        "glue_connection_id",
        "glue_connection_arn",
        "kb_connection_id",
        "kb_connection_arn",
        "context_knowledge_base_id",
        "context_knowledge_base_arn",
        "context_data_source_id",
        "aws_context_mcp_runtime_arn",
        "aws_context_mcp_url",
    ):
        cfg.pop(key, None)
    save_json(CONFIG_PATH, cfg)
    logger.info("✓ AWS Context stack uninstalled")
    return summary


if __name__ == "__main__":
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s - %(levelname)s - %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    import argparse

    parser = argparse.ArgumentParser(description="agentic-work AWS Context stack")
    parser.add_argument("--uninstall", action="store_true")
    parser.add_argument("--yes", "-y", action="store_true")
    parser.add_argument("--skip-aws-context", action="store_true")
    args = parser.parse_args()
    if args.uninstall:
        uninstall_aws_context_stack(
            yes=args.yes, skip_aws_context=args.skip_aws_context
        )
    else:
        install_aws_context_stack(skip_aws_context=args.skip_aws_context)
