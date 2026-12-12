"""Host-injected storage / settings callbacks for Knowledge Wiki."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Protocol


class StorageBackend(Protocol):
    """Callbacks the host application must provide."""

    def user_segment(self, user_id: str | None) -> str:
        """Stable path segment for the user (e.g. email local-part)."""

    def session_root(self, user_id: str | None) -> Path:
        """Per-user session storage root (parent of ``knowledge-wiki/``)."""

    def s3_bucket(self) -> str | None:
        ...

    def bedrock_region(self) -> str:
        ...

    def sharing_url(self) -> str | None:
        ...

    def content_type(self, file_name: str) -> str | None:
        ...

    def read_settings(self, user_id: str | None) -> dict[str, Any]:
        """Raw settings.json dict (may include unknown keys)."""

    def write_settings(self, user_id: str | None, data: dict[str, Any]) -> None:
        """Overwrite settings.json with *data*."""

    def s3_put(
        self,
        *,
        key: str,
        body: bytes,
        content_type: str | None = None,
        inline_pdf: bool = False,
    ) -> dict[str, Any] | None:
        """Upload bytes; return ``{s3_key, url?}`` or None on failure/skip."""

    def s3_delete(self, key: str) -> None:
        ...

    def markdown_viewer_html(self, md_text: str, title: str) -> str:
        """Optional host HTML viewer; fallback used if not overridden."""


@dataclass
class CallableBackend:
    """Concrete backend built from callables (typical host adapter)."""

    user_segment_fn: Callable[[str | None], str]
    session_root_fn: Callable[[str | None], Path]
    s3_bucket_fn: Callable[[], str | None]
    bedrock_region_fn: Callable[[], str]
    sharing_url_fn: Callable[[], str | None]
    content_type_fn: Callable[[str], str | None]
    read_settings_fn: Callable[[str | None], dict[str, Any]]
    write_settings_fn: Callable[[str | None, dict[str, Any]], None]
    s3_put_fn: Callable[..., dict[str, Any] | None]
    s3_delete_fn: Callable[[str], None]
    markdown_viewer_html_fn: Callable[[str, str], str] | None = None

    def user_segment(self, user_id: str | None) -> str:
        return self.user_segment_fn(user_id)

    def session_root(self, user_id: str | None) -> Path:
        return self.session_root_fn(user_id)

    def s3_bucket(self) -> str | None:
        return self.s3_bucket_fn()

    def bedrock_region(self) -> str:
        return self.bedrock_region_fn()

    def sharing_url(self) -> str | None:
        return self.sharing_url_fn()

    def content_type(self, file_name: str) -> str | None:
        return self.content_type_fn(file_name)

    def read_settings(self, user_id: str | None) -> dict[str, Any]:
        return self.read_settings_fn(user_id)

    def write_settings(self, user_id: str | None, data: dict[str, Any]) -> None:
        self.write_settings_fn(user_id, data)

    def s3_put(
        self,
        *,
        key: str,
        body: bytes,
        content_type: str | None = None,
        inline_pdf: bool = False,
    ) -> dict[str, Any] | None:
        return self.s3_put_fn(
            key=key,
            body=body,
            content_type=content_type,
            inline_pdf=inline_pdf,
        )

    def s3_delete(self, key: str) -> None:
        self.s3_delete_fn(key)

    def markdown_viewer_html(self, md_text: str, title: str) -> str:
        if self.markdown_viewer_html_fn is not None:
            return self.markdown_viewer_html_fn(md_text, title)
        from knowledge_wiki.viewer import simple_markdown_viewer_html

        return simple_markdown_viewer_html(md_text, title)


_backend: StorageBackend | None = None


def configure(backend: StorageBackend) -> None:
    """Register the host backend (call once at app startup)."""
    global _backend
    _backend = backend


def get_backend() -> StorageBackend:
    if _backend is None:
        raise RuntimeError(
            "Knowledge Wiki backend not configured. "
            "Call knowledge_wiki.configure(...) from the host application."
        )
    return _backend
