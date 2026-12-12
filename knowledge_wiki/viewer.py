"""Minimal markdown HTML viewer (host may override via backend)."""

from __future__ import annotations

import html


def simple_markdown_viewer_html(md_text: str, title: str) -> str:
    safe_title = html.escape(title or "Markdown")
    # Preserve as preformatted text; hosts should inject a richer viewer.
    body = html.escape(md_text or "")
    return f"""<!DOCTYPE html>
<html lang="ko">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>{safe_title}</title>
  <style>
    body {{
      margin: 0;
      font-family: ui-sans-serif, system-ui, -apple-system, sans-serif;
      background: #0f1115;
      color: #e8eaed;
    }}
    header {{
      padding: 12px 20px;
      border-bottom: 1px solid #2a2f3a;
      font-weight: 600;
    }}
    pre {{
      margin: 0;
      padding: 20px;
      white-space: pre-wrap;
      word-break: break-word;
      font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
      font-size: 13px;
      line-height: 1.5;
    }}
  </style>
</head>
<body>
  <header>{safe_title}</header>
  <pre>{body}</pre>
</body>
</html>
"""
