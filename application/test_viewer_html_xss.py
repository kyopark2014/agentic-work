from application.viewer_html import build_markdown_viewer_page, markdown_to_safe_html

ATTACKS = [
    "<script>alert(1)</script>",
    '<img src=x onerror="alert(1)">',
    '<a href="javascript:alert(1)">x</a>',
    "<iframe src=//evil></iframe>",
    '<svg onload=alert(1)>',
    '<div style="x" onclick="alert(1)">y</div>',
    "[x](javascript:alert(1))",
]


def test_attacks_are_neutralized():
    for a in ATTACKS:
        out = markdown_to_safe_html(a).lower()
        for bad in ("<script", "onerror", "onload", "onclick", "javascript:", "<iframe", "<svg"):
            assert bad not in out, (a, out)


def test_normal_markdown_survives():
    out = markdown_to_safe_html("# Title\n\n| a | b |\n|---|---|\n| 1 | 2 |\n\n```py\nx=1\n```\n\n[ok](https://example.com)")
    assert '<h1 id="title">' in out and "<table>" in out and "<pre>" in out
    assert 'href="https://example.com"' in out


def test_page_is_wrapped():
    page = build_markdown_viewer_page("a.md", "<script>x</script>")
    low = page.lower()
    assert "<script>x" not in low
    assert 'src="/share-viewer.js"' in page
    assert low.count("<script") == 1


def test_gfm_lists_and_mermaid_source_survive():
    html = markdown_to_safe_html("- parent\n  - child\n    - grandchild\n\n```mermaid\nflowchart LR\n  A --> B\n```\n")
    compact = html.replace("\n", "")
    assert "<li>child<ul>" in compact and "grandchild" in compact
    assert 'class="language-mermaid"' in html
    assert "<br" not in html
