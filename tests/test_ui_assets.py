"""Structural smoke tests for the modular browser UI asset graph."""

from __future__ import annotations

import re
from pathlib import Path

STATIC = Path(__file__).parents[1] / "src" / "noscape_ui" / "static"
JS_ROOT = STATIC / "assets" / "js"
IMPORT_RE = re.compile(r"""(?:from\s*|import\s*\()(["'])(.+?)\1""")
ID_LOOKUP_RE = re.compile(r"""\$\(["']([a-zA-Z0-9_-]+)["']\)""")
HTML_ID_RE = re.compile(r"""\bid=["']([a-zA-Z0-9_-]+)["']""")


def test_all_local_javascript_imports_resolve():
    for source in JS_ROOT.rglob("*.js"):
        content = source.read_text(encoding="utf-8")
        for _quote, specifier in IMPORT_RE.findall(content):
            if specifier.startswith("./") or specifier.startswith("../"):
                target = (source.parent / specifier).resolve()
            elif specifier.startswith("/assets/"):
                target = (STATIC / specifier.removeprefix("/")).resolve()
            else:
                continue
            exists = target.is_dir() if specifier.endswith("/") else target.is_file()
            assert exists, f"{source.relative_to(STATIC)} imports missing {specifier}"


def test_all_router_page_assets_exist():
    router = (JS_ROOT / "router.js").read_text(encoding="utf-8")
    pages = re.findall(r'page:\s*"([a-z]+)"', router)
    assert pages
    for page in set(pages):
        assert (STATIC / "assets" / "pages" / f"{page}.html").is_file()
        assert (STATIC / "assets" / "css" / f"{page}.css").is_file()
        assert (JS_ROOT / "pages" / f"{page}.js").is_file()


def test_static_dom_lookups_have_a_matching_html_id():
    html_files = [STATIC / "index.html", * (STATIC / "assets" / "pages").glob("*.html")]
    html = "\\n".join(path.read_text(encoding="utf-8") for path in html_files)
    declared_ids = set(HTML_ID_RE.findall(html))
    # The router creates this stylesheet link dynamically.
    declared_ids.add("page-css")
    for source in JS_ROOT.rglob("*.js"):
        content = source.read_text(encoding="utf-8")
        for element_id in ID_LOOKUP_RE.findall(content):
            assert element_id in declared_ids, (
                f"{source.relative_to(STATIC)} looks up missing DOM id {element_id}"
            )
