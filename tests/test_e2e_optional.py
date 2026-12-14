"""Optional Playwright browser E2E tests (T-E2E1 through T-E2E4); skipped if playwright is missing."""

from __future__ import annotations

import socket
import threading
import time
from pathlib import Path

import pytest
import uvicorn

playwright = pytest.importorskip("playwright.sync_api")

from app.main import create_app


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


@pytest.fixture(scope="module")
def live_server_url(demo_artifacts: Path, tmp_path_factory: pytest.TempPathFactory):
    tmp_dir = tmp_path_factory.mktemp("e2e")
    port = _free_port()
    app = create_app(artifacts_dir=demo_artifacts, db_path=tmp_dir / "e2e.db")
    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    for _ in range(50):
        if server.started:
            break
        time.sleep(0.1)
    yield f"http://127.0.0.1:{port}"
    server.should_exit = True
    thread.join(timeout=5)


def test_e2e_1_to_4_ui_flows(live_server_url: str) -> None:
    """T-E2E1..4: all 8 pages load cleanly, K slider updates KPI, graph renders nodes, case creates."""
    with playwright.sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 1280, "height": 800})
        errors: list[str] = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)

        for route in ["overview", "ring", "account", "live", "cases", "results", "how", "settings"]:
            page.goto(f"{live_server_url}/#/{route}", wait_until="networkidle")
            page.wait_for_timeout(300)

        # T-E2E2: K slider changes KPI
        page.goto(f"{live_server_url}/#/overview?k=200", wait_until="networkidle")
        kpi_before = page.locator(".kpi-value").first.inner_text()
        page.locator("#global-k-slider").fill("50")
        page.locator("#global-k-slider").dispatch_event("change")
        page.wait_for_timeout(400)
        kpi_after = page.locator(".kpi-value").first.inner_text()
        assert kpi_before != kpi_after

        # T-E2E3 & T-E2E4: Ring graph renders and creating case navigates to Cases
        page.goto(f"{live_server_url}/#/ring/1", wait_until="networkidle")
        page.wait_for_timeout(500)
        assert page.locator(".cy-canvas canvas").count() >= 1
        page.get_by_role("button", name="Create Case (Hold: SIMULATED)").click()
        page.wait_for_url("**/cases/**")
        assert page.locator("text=Case #").count() >= 1
        assert not errors
        browser.close()
