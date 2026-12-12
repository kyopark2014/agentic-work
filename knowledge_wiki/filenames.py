"""Filename sanitization for Knowledge Wiki uploads."""

from __future__ import annotations

import os
import re
import unicodedata
from urllib.parse import quote

_UNSAFE_FILENAME_RE = re.compile(r"[^\w.\- ()\[\]{}+#,&%=~@+]", re.UNICODE)
_MULTI_SEP_RE = re.compile(r"[_.\-]{2,}")


def nfc(value: str) -> str:
    return unicodedata.normalize("NFC", value or "")


def decode_upload_filename(filename: str | None) -> str:
    """Recover UTF-8 filenames mangled by multipart latin-1 decoding."""
    raw = (filename or "").strip()
    if not raw:
        return ""
    try:
        fixed = raw.encode("latin-1").decode("utf-8")
    except (UnicodeDecodeError, UnicodeEncodeError):
        return nfc(raw)
    if fixed != raw and (
        any("\uac00" <= c <= "\ud7a3" for c in fixed)
        or sum(1 for c in fixed if ord(c) > 127) >= sum(1 for c in raw if ord(c) > 127)
    ):
        return nfc(fixed)
    return nfc(raw)


def sanitize_filename(filename: str, *, default: str = "upload.bin") -> str:
    """Keep Unicode letters (Hangul) and common punctuation; NFC-normalize."""
    name = nfc(os.path.basename(filename or "").strip())
    name = name.replace("/", "_").replace("\\", "_").replace("\0", "")
    if not name:
        return default
    stem, ext = os.path.splitext(name)
    ext = ext.lower() if ext else ""
    stem = _UNSAFE_FILENAME_RE.sub("_", stem).strip(" ._-\t")
    stem = _MULTI_SEP_RE.sub("_", stem)
    stem = re.sub(r"\s+", " ", stem).strip()
    if not stem:
        stem = "upload"
    return f"{stem}{ext}" if ext else stem


def content_disposition(file_name: str, *, disposition: str = "attachment") -> str:
    """RFC 5987 Content-Disposition so Hangul names survive downloads."""
    raw = (file_name or "download").replace('"', "").replace("\r", "").replace("\n", "")
    ascii_name = raw.encode("ascii", "ignore").decode("ascii").strip(" .") or "download"
    ascii_name = re.sub(r"\s+", "_", ascii_name)
    ascii_name = re.sub(r"[^0-9A-Za-z._-]+", "_", ascii_name)
    ascii_name = re.sub(r"_+", "_", ascii_name).strip("._") or "download"
    _, ext = os.path.splitext(raw)
    if ext and not ascii_name.lower().endswith(ext.lower()):
        ascii_name = f"{ascii_name}{ext}"
    return (
        f'{disposition}; filename="{ascii_name}"; '
        f"filename*=UTF-8''{quote(raw)}"
    )
