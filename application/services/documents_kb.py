"""Per-user Documents Knowledge Base data source under agentic-work-managed-kb.

Creates ``{project}-{user}-s3`` (e.g. ``agentic-work-kyopark2014-s3``) when missing,
scoped to S3 prefix ``{user}/documents/markdown/`` (plus legacy prefixes), then
starts ingestion sync. ACL (``aclEnabled``) follows installer/config
``access_control.acl_enabled`` (default ON so the shared KB stays per-user).
"""

from __future__ import annotations

import json
import logging
import time
import traceback
from typing import Any

import boto3

from application import utils

logger = logging.getLogger("documents_kb")

_MARKDOWN_SUBDIR = "markdown"
_DEFAULT_CONTEXT_PROJECT = "agentic-work"
_LEGACY_SHARED_DS_SUFFIX = "-s3-acl"


def context_project_name() -> str:
    """Project name for Documents DS naming (``agentic-work-{user}-s3``)."""
    explicit = (utils.config.get("documents_project_name") or "").strip()
    if explicit:
        return explicit
    name = (utils.config.get("projectName") or "").strip()
    if name:
        return name
    return _DEFAULT_CONTEXT_PROJECT


def documents_markdown_prefix(user_id: str | None) -> str:
    segment = utils.sanitize_user_path_segment(user_id) or "default"
    return f"{segment}/documents/{_MARKDOWN_SUBDIR}/"


def documents_data_source_name(user_id: str | None) -> str:
    """Must match ``aws_context_stack.documents_data_source_name`` so the app finds
    the data source the installer created."""
    try:
        import aws_context_stack as stack

        return stack.documents_data_source_name(user_id or stack.CONTEXT_ACL_USER)
    except ImportError:
        segment = utils.sanitize_user_path_segment(user_id) or "default"
        raw = f"{context_project_name()}-{segment}-s3"
        return utils.sanitize_data_source_name(raw)


def documents_inclusion_prefixes(user_id: str | None) -> list[str]:
    """S3 prefixes for this user's Documents DS (flat + legacy)."""
    try:
        import aws_context_stack as stack

        return list(stack.docs_prefixes(user_id or stack.CONTEXT_ACL_USER))
    except ImportError:
        segment = utils.sanitize_user_path_segment(user_id) or "default"
        return [
            f"{segment}/documents/{_MARKDOWN_SUBDIR}/",
            f"{segment}/documents/projects/markdown/",
            f"session-uploads/{segment}/documents/projects/markdown/",
        ]


def is_acl_enabled() -> bool:
    """Read ACL flag from aws_context_stack / application config (default True).

    Fails closed: per-user Documents DS live in one shared Managed KB, so
    without aclEnabled=true Bedrock Retrieve would return every user's
    documents to every allow-listed caller. Operators must opt out explicitly.
    """
    try:
        import aws_context_stack as stack

        return bool(stack.resolve_acl_enabled())
    except ImportError:
        access = utils.config.get("access_control")
        if isinstance(access, dict) and "acl_enabled" in access:
            return bool(access.get("acl_enabled"))
        if "acl_enabled" in utils.config:
            return bool(utils.config.get("acl_enabled"))
        return True


def _refresh_acl_prefixes(user_id: str | None) -> str | None:
    """Merge this user's markdown prefixes into the global ACL JSON. Return ACL URI."""
    try:
        import aws_context_stack as stack
    except ImportError:
        logger.debug("aws_context_stack not importable; skip ACL refresh")
        return (utils.config.get("context_acl_s3_uri") or "").strip() or None

    bucket = (
        utils.s3_bucket
        or utils.config.get("s3_bucket")
        or utils.ensure_s3_bucket()
        or ""
    ).strip()
    if not bucket:
        return None
    try:
        s3 = boto3.client(
            "s3",
            region_name=utils.bedrock_region or utils.region or "us-west-2",
        )
        email = (user_id or "").strip() or getattr(
            stack, "CONTEXT_ACL_USER", "kyopark2014@gmail.com"
        )
        uri = stack.ensure_global_acl_file(s3, bucket, email)
        logger.info(
            "Refreshed Documents ACL for %s (prefix=%s)",
            email,
            documents_markdown_prefix(user_id),
        )
        if uri:
            utils.config["context_acl_s3_uri"] = uri
        return uri
    except Exception:
        logger.warning(
            "Documents ACL refresh failed: %s", traceback.format_exc()
        )
        return (utils.config.get("context_acl_s3_uri") or "").strip() or None


def resolve_documents_knowledge_base_id() -> str | None:
    """Return existing agentic-work Managed KB id (do not create a new KB)."""
    kb_id = (
        utils.knowledge_base_id
        or utils.config.get("knowledge_base_id")
        or utils.config.get("context_knowledge_base_id")
        or ""
    ).strip()
    return kb_id or None


def _bedrock_agent():
    return boto3.client(
        service_name="bedrock-agent",
        region_name=utils.bedrock_region or utils.region,
    )


def _parse_connector_params(connector: dict[str, Any]) -> dict[str, Any]:
    params = connector.get("connectorParameters") or {}
    if isinstance(params, str):
        try:
            params = json.loads(params)
        except json.JSONDecodeError:
            params = {}
    return params if isinstance(params, dict) else {}


def _managed_ds_configuration(
    *,
    bucket: str,
    account_id: str,
    prefixes: list[str],
    acl_enabled: bool = False,
    acl_uri: str = "",
) -> dict[str, Any]:
    connector: dict[str, Any] = {
        "type": "S3",
        "version": "1",
        "aclEnabled": bool(acl_enabled),
        "connectionConfiguration": {
            "bucketName": bucket,
            "bucketOwnerAccountId": account_id,
        },
        # Prefixes only — inclusionPatterns on .md can yield scanned=0.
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


def _wait_data_source_available(
    client,
    knowledge_base_id: str,
    data_source_id: str,
    *,
    timeout_sec: int = 300,
) -> None:
    deadline = time.time() + timeout_sec
    while time.time() < deadline:
        details = client.get_data_source(
            knowledgeBaseId=knowledge_base_id,
            dataSourceId=data_source_id,
        )
        status = (details.get("dataSource") or {}).get("status") or ""
        if status in ("AVAILABLE", "ACTIVE"):
            return
        if status in ("FAILED", "DELETE_UNSUCCESSFUL"):
            raise RuntimeError(
                f"Data source {data_source_id} entered status: {status}"
            )
        time.sleep(5)
    raise TimeoutError(f"Timed out waiting for data source {data_source_id}")


def _legacy_shared_ds_names() -> set[str]:
    names = {
        f"{context_project_name()}-managed-kb{_LEGACY_SHARED_DS_SUFFIX}",
        f"{context_project_name()}-kb{_LEGACY_SHARED_DS_SUFFIX}",
        f"{context_project_name()}-context{_LEGACY_SHARED_DS_SUFFIX}",
    }
    try:
        import aws_context_stack as stack

        names.add(f"{stack.MANAGED_KB_NAME}{_LEGACY_SHARED_DS_SUFFIX}")
        for legacy in getattr(stack, "MANAGED_KB_NAME_LEGACY_NAMES", ()):
            names.add(f"{legacy}{_LEGACY_SHARED_DS_SUFFIX}")
    except ImportError:
        pass
    return names


def ensure_documents_data_source(user_id: str) -> dict[str, Any]:
    """Ensure ``{project}-{user}-s3`` exists for this user's Documents prefixes.

    Returns ``{knowledge_base_id, data_source_id, data_source_name, prefix, ...}``.
    """
    kb_id = resolve_documents_knowledge_base_id()
    if not kb_id:
        raise RuntimeError(
            "Knowledge Base id not configured (agentic-work-managed-kb)"
        )
    bucket = utils.ensure_s3_bucket()
    if not bucket:
        raise RuntimeError("s3_bucket is not configured")
    account_id = str(utils.accountId or utils.config.get("accountId") or "").strip()
    if not account_id:
        account_id = boto3.client("sts").get_caller_identity()["Account"]

    prefixes = documents_inclusion_prefixes(user_id)
    primary_prefix = documents_markdown_prefix(user_id)
    ds_name = documents_data_source_name(user_id)
    acl_on = is_acl_enabled()
    if not acl_on:
        raise RuntimeError(
            "per-user Documents data sources require aclEnabled=true; "
            "refusing to ingest into the shared Managed KB without ACL"
        )
    acl_uri = _refresh_acl_prefixes(user_id) or ""
    if not acl_uri:
        raise RuntimeError(
            "context_acl_s3_uri missing; run aws_context_stack install "
            "with --enable-kb-acl first"
        )

    desired_cfg = _managed_ds_configuration(
        bucket=bucket,
        account_id=account_id,
        prefixes=prefixes,
        acl_enabled=acl_on,
        acl_uri=acl_uri,
    )

    client = _bedrock_agent()
    kb_details = client.get_knowledge_base(knowledgeBaseId=kb_id)["knowledgeBase"]
    kb_status = (kb_details.get("status") or "").upper()
    if kb_status not in {"ACTIVE", "AVAILABLE"}:
        raise RuntimeError(
            f"Knowledge Base {kb_id} is {kb_status}; cannot manage Documents data source"
        )

    legacy_names = _legacy_shared_ds_names()
    listed = client.list_data_sources(knowledgeBaseId=kb_id, maxResults=100)
    for summary in listed.get("dataSourceSummaries") or []:
        name = summary.get("name") or ""
        if name != ds_name and name not in legacy_names:
            continue
        ds_id = summary["dataSourceId"]
        details = client.get_data_source(
            knowledgeBaseId=kb_id, dataSourceId=ds_id
        )["dataSource"]
        connector = (
            details.get("dataSourceConfiguration", {})
            .get("managedKnowledgeBaseConnectorConfiguration", {})
        )
        params = _parse_connector_params(connector)
        connection = params.get("connectionConfiguration") or {}
        filters = params.get("filterConfiguration") or {}
        existing_prefixes = list(filters.get("inclusionPrefixes") or [])
        bucket_ok = connection.get("bucketName") == bucket
        prefixes_ok = sorted(existing_prefixes) == sorted(prefixes)
        prefix_covered = primary_prefix in existing_prefixes
        has_patterns = bool(filters.get("inclusionPatterns"))
        existing_acl = params.get("aclEnabled") is True
        acl_mode_ok = existing_acl == bool(acl_on)
        acl_uri_ok = True
        if acl_on:
            acl_cfg = params.get("aclConfiguration") or {}
            acl_uri_ok = acl_cfg.get("globalAccessControlListS3Uri") == acl_uri

        if (
            bucket_ok
            and (prefixes_ok or prefix_covered)
            and not has_patterns
            and acl_mode_ok
            and acl_uri_ok
        ):
            if name != ds_name:
                logger.info(
                    "Renaming Documents data source %s → %s", name, ds_name
                )
                try:
                    client.update_data_source(
                        knowledgeBaseId=kb_id,
                        dataSourceId=ds_id,
                        name=ds_name,
                        description=(
                            f"Documents markdown for "
                            f"{utils.sanitize_user_path_segment(user_id)} "
                            f"(prefix={primary_prefix}, acl={acl_on})"
                        ),
                        dataSourceConfiguration=desired_cfg,
                    )
                except Exception as e:
                    logger.warning(
                        "Rename to %s failed (%s); reusing %s as-is",
                        ds_name,
                        e,
                        name,
                    )
                    ds_name = name
            logger.info(
                "Reusing Documents data source %s (%s) acl=%s prefixes=%s",
                ds_name,
                ds_id,
                existing_acl,
                existing_prefixes,
            )
            return {
                "knowledge_base_id": kb_id,
                "data_source_id": ds_id,
                "data_source_name": ds_name,
                "prefix": primary_prefix,
                "prefixes": existing_prefixes,
                "acl_enabled": existing_acl,
                "created": False,
            }

        owns_prefixes = prefixes_ok or prefix_covered
        if name != ds_name and not (name in legacy_names and owns_prefixes):
            continue

        logger.warning(
            "Documents data source %s mismatch (acl %s→%s / bucket/prefix); recreating",
            ds_id,
            existing_acl,
            acl_on,
        )
        client.delete_data_source(knowledgeBaseId=kb_id, dataSourceId=ds_id)
        for _ in range(60):
            ids = [
                x["dataSourceId"]
                for x in client.list_data_sources(
                    knowledgeBaseId=kb_id, maxResults=100
                ).get("dataSourceSummaries", [])
            ]
            if ds_id not in ids:
                break
            time.sleep(5)
        break

    logger.info(
        "Creating Documents data source %s (aclEnabled=%s, prefixes=%s)",
        ds_name,
        acl_on,
        prefixes,
    )
    response = client.create_data_source(
        knowledgeBaseId=kb_id,
        name=ds_name,
        description=(
            f"Documents markdown for {utils.sanitize_user_path_segment(user_id)} "
            f"(prefix={primary_prefix}, acl={acl_on})"
        ),
        dataDeletionPolicy="RETAIN",
        dataSourceConfiguration=desired_cfg,
        vectorIngestionConfiguration={
            "parsingConfiguration": {"parsingStrategy": "SMART_PARSING"},
        },
    )
    ds_id = response["dataSource"]["dataSourceId"]
    _wait_data_source_available(client, kb_id, ds_id)
    logger.info("Documents data source created: %s → %s", ds_name, ds_id)
    return {
        "knowledge_base_id": kb_id,
        "data_source_id": ds_id,
        "data_source_name": ds_name,
        "prefix": primary_prefix,
        "prefixes": prefixes,
        "acl_enabled": acl_on,
        "created": True,
    }


def sync_documents_data_source(user_id: str) -> dict[str, Any] | None:
    """Ensure per-user DS exists and start a Knowledge Base ingestion job."""
    try:
        info = ensure_documents_data_source(user_id)
    except Exception:
        logger.error(
            "Failed to ensure Documents data source for %s: %s",
            user_id,
            traceback.format_exc(),
        )
        return None

    kb_id = info["knowledge_base_id"]
    ds_id = info["data_source_id"]

    # Keep app config pointed at the DS we just synced (default / last user).
    utils.config["data_source_id"] = ds_id
    utils.config["context_data_source_id"] = ds_id
    utils.data_source_id = ds_id

    try:
        client = _bedrock_agent()
        try:
            for status in ("STARTING", "IN_PROGRESS"):
                jobs = client.list_ingestion_jobs(
                    knowledgeBaseId=kb_id,
                    dataSourceId=ds_id,
                    maxResults=1,
                    filters=[
                        {
                            "attribute": "STATUS",
                            "operator": "EQ",
                            "values": [status],
                        }
                    ],
                    sortBy={
                        "attribute": "STARTED_AT",
                        "order": "DESCENDING",
                    },
                )
                active = jobs.get("ingestionJobSummaries") or []
                if not active:
                    continue
                job = active[0]
                logger.info(
                    "Documents KB sync already running: %s status=%s",
                    job.get("ingestionJobId"),
                    job.get("status"),
                )
                return {
                    **info,
                    "ingestion_job_id": job.get("ingestionJobId"),
                    "status": job.get("status"),
                    "skipped_active": True,
                }
        except Exception:
            logger.debug(
                "list_ingestion_jobs filter failed; starting new job",
                exc_info=True,
            )

        response = client.start_ingestion_job(
            knowledgeBaseId=kb_id,
            dataSourceId=ds_id,
        )
        job = response.get("ingestionJob") or {}
        logger.info(
            "Documents KB sync started: ds=%s name=%s job=%s status=%s",
            ds_id,
            info.get("data_source_name"),
            job.get("ingestionJobId"),
            job.get("status"),
        )
        return {
            **info,
            "ingestion_job_id": job.get("ingestionJobId"),
            "status": job.get("status"),
            "skipped_active": False,
        }
    except Exception:
        logger.error(
            "Failed to sync Documents data source %s: %s",
            ds_id,
            traceback.format_exc(),
        )
        return None
