"""Per-user Documents Knowledge Base sync under agentic-work-managed-kb.

Uses the existing ACL-enabled Managed KB (from ``aws_context_stack``) and
starts ingestion after Documents publish to ``{user}/documents/markdown/``.
Also refreshes global ACL prefixes so the flat Documents layout is covered.
"""

from __future__ import annotations

import logging
import traceback
from typing import Any

from application import utils

logger = logging.getLogger("documents_kb")

_MARKDOWN_SUBDIR = "markdown"
_DEFAULT_CONTEXT_PROJECT = "agentic-work"


def context_project_name() -> str:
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


def _refresh_acl_prefixes(user_id: str | None) -> None:
    """Ensure ACL JSON includes the flat ``{user}/documents/markdown/`` prefix."""
    try:
        import aws_context_stack as stack
    except ImportError:
        logger.debug("aws_context_stack not importable; skip ACL refresh")
        return

    bucket = (utils.s3_bucket or utils.config.get("s3_bucket") or "").strip()
    if not bucket:
        return
    try:
        s3 = utils.boto3_client("s3") if hasattr(utils, "boto3_client") else None
        if s3 is None:
            import boto3

            s3 = boto3.client(
                "s3",
                region_name=utils.bedrock_region or utils.region or "us-west-2",
            )
        email = (user_id or "").strip() or getattr(
            stack, "CONTEXT_ACL_USER", "kyopark2014@gmail.com"
        )
        stack.ensure_global_acl_file(s3, bucket, email)
        logger.info(
            "Refreshed Documents ACL for %s (prefix=%s)",
            email,
            documents_markdown_prefix(user_id),
        )
    except Exception:
        logger.warning(
            "Documents ACL refresh failed: %s", traceback.format_exc()
        )


def resolve_documents_knowledge_base_id() -> str | None:
    """Return existing agentic-work Managed KB id (do not create a new KB)."""
    kb_id = (
        utils.knowledge_base_id
        or utils.config.get("knowledge_base_id")
        or utils.config.get("context_knowledge_base_id")
        or ""
    ).strip()
    return kb_id or None


def sync_documents_data_source(user_id: str) -> dict[str, Any] | None:
    """Refresh ACL for flat Documents prefix and start KB ingestion."""
    kb_id = resolve_documents_knowledge_base_id()
    ds_id = (
        utils.data_source_id
        or utils.config.get("data_source_id")
        or utils.config.get("context_data_source_id")
        or ""
    ).strip()
    if not kb_id or not ds_id:
        logger.error(
            "Documents KB sync skipped: knowledge_base_id/data_source_id missing"
        )
        return None

    prefix = documents_markdown_prefix(user_id)
    _refresh_acl_prefixes(user_id)

    try:
        active = utils.get_active_ingestion_job()
        if active:
            logger.info(
                "Documents KB sync already running: %s status=%s",
                active.get("ingestion_job_id"),
                active.get("status"),
            )
            return {
                "knowledge_base_id": kb_id,
                "data_source_id": ds_id,
                "data_source_name": context_project_name(),
                "prefix": prefix,
                "created": False,
                "ingestion_job_id": active.get("ingestion_job_id"),
                "status": active.get("status"),
                "skipped_active": True,
            }

        result = utils.sync_data_source()
        if not result:
            return {
                "knowledge_base_id": kb_id,
                "data_source_id": ds_id,
                "prefix": prefix,
                "created": False,
                "skipped_active": False,
            }
        logger.info(
            "Documents KB sync started: ds=%s job=%s status=%s prefix=%s",
            ds_id,
            result.get("ingestion_job_id"),
            result.get("status"),
            prefix,
        )
        return {
            "knowledge_base_id": kb_id,
            "data_source_id": ds_id,
            "data_source_name": context_project_name(),
            "prefix": prefix,
            "created": False,
            "ingestion_job_id": result.get("ingestion_job_id"),
            "status": result.get("status"),
            "skipped_active": False,
        }
    except Exception:
        logger.error(
            "Failed to sync Documents data source: %s", traceback.format_exc()
        )
        return None
