"""Static frontend verification tests (T-W1 through T-W5)."""

from __future__ import annotations

import re
from pathlib import Path

from app.main import create_app

ROOT_DIR = Path(__file__).resolve().parent.parent
WEB_DIR = ROOT_DIR / "web"


def _normalize_api_path(raw: str) -> str:
    path = raw.split("?")[0]
    path = re.sub(r"\$\{[^}]+\}", "{param}", path)
    path = re.sub(r"\{[^}]+\}", "{param}", path)
    return path


def test_w1_html_asset_paths_exist() -> None:
    """T-W1: every <script> and <link> src/href in web/index.html exists under web/."""
    html = (WEB_DIR / "index.html").read_text(encoding="utf-8")
    refs = re.findall(r"""<(?:script|link)\b[^>]*\b(?:src|href)=["'](/[^"']+)["']""", html)
    assert len(refs) >= 3
    for ref in refs:
        target = WEB_DIR / ref.lstrip("/")
        assert target.exists(), f"Missing static asset referenced in index.html: {ref}"


def test_w2_every_js_api_path_resolves_in_openapi() -> None:
    """T-W2: every /api/... string in web/js resolves to a route in app.openapi()."""
    app = create_app(web_dir=WEB_DIR)
    openapi_paths = {_normalize_api_path(p) for p in app.openapi()["paths"].keys()}

    js_files = sorted((WEB_DIR / "js").rglob("*.js"))
    found_paths: set[str] = set()
    for js_file in js_files:
        text = js_file.read_text(encoding="utf-8")
        for match in re.findall(r"""["'`]((?:/api/)[A-Za-z0-9_/${}?=&.\-]+)["'`]""", text):
            found_paths.add(_normalize_api_path(match))

    assert len(found_paths) >= 15
    for api_path in sorted(found_paths):
        assert api_path in openapi_paths, f"Unresolved frontend API path: {api_path}"


def test_w3_no_innerhtml_or_eval() -> None:
    """T-W3: no innerHTML usage and no eval() or new Function() in web/js."""
    js_files = sorted((WEB_DIR / "js").rglob("*.js"))
    for js_file in js_files:
        text = js_file.read_text(encoding="utf-8")
        assert "innerHTML" not in text, f"Forbidden innerHTML in {js_file}"
        assert not re.search(r"\beval\s*\(", text), f"Forbidden eval() in {js_file}"
        assert "new Function" not in text, f"Forbidden new Function in {js_file}"


def test_w4_every_page_exports_render() -> None:
    """T-W4: every module in web/js/pages/ exports a render() function."""
    pages = sorted((WEB_DIR / "js" / "pages").glob("*.js"))
    assert len(pages) == 7
    for page in pages:
        text = page.read_text(encoding="utf-8")
        assert re.search(r"export\s+(?:async\s+)?function\s+render\s*\(", text), (
            f"Page module {page.name} does not export render()"
        )


def test_w5_router_has_route_for_every_nav_item() -> None:
    """T-W5: router.js defines a route handler for every data-route nav link in index.html."""
    html = (WEB_DIR / "index.html").read_text(encoding="utf-8")
    nav_routes = set(re.findall(r'data-route="([^"]+)"', html))
    assert len(nav_routes) == 5

    router_js = (WEB_DIR / "js" / "router.js").read_text(encoding="utf-8")
    for route in nav_routes:
        assert re.search(rf"\b{re.escape(route)}\s*:", router_js), (
            f"Missing route '{route}' in web/js/router.js"
        )
