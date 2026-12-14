"""Core REST API tests (T-A1, T-A2, T-A10, T-A11)."""

from __future__ import annotations

import json
import math
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.main import create_app


@pytest.fixture(scope="module")
def api_client(demo_artifacts: Path, tmp_path_factory: pytest.TempPathFactory):
    tmp_dir = tmp_path_factory.mktemp("api_core")
    app = create_app(artifacts_dir=demo_artifacts, db_path=tmp_dir / "api.db", web_dir=tmp_dir / "no_web")
    with TestClient(app) as client:
        yield client


def _assert_no_nan_inf(obj) -> None:
    if isinstance(obj, float):
        assert not math.isnan(obj) and not math.isinf(obj)
    elif isinstance(obj, dict):
        for v in obj.values():
            _assert_no_nan_inf(v)
    elif isinstance(obj, list):
        for v in obj:
            _assert_no_nan_inf(v)


def test_a1_core_get_endpoints_200_and_a11_no_nan(api_client: TestClient) -> None:
    """T-A1 & T-A11: every core GET returns 200 with documented keys and no NaN/Infinity."""
    rh = api_client.get("/api/health")
    assert rh.status_code == 200
    for key in ("status", "source", "n_accounts", "window_seconds", "torch", "db_ok", "version"):
        assert key in rh.json()

    ro = api_client.get("/api/overview?k=200")
    assert ro.status_code == 200
    for key in ("flagged", "rings", "amount_in_rings", "precision_at_k", "recall_at_k", "source"):
        assert key in ro.json()

    rr = api_client.get("/api/rings?k=200&min_size=3")
    assert rr.status_code == 200
    rings = rr.json()["rings"]
    assert len(rings) > 0
    ring_id = rings[0]["id"]
    acc = rings[0]["accounts"][0]

    rg = api_client.get(f"/api/rings/{ring_id}/graph")
    assert rg.status_code == 200
    elems = rg.json()["elements"]
    assert len(elems["nodes"]) >= 3
    assert all(e["data"]["id"].startswith("e:") for e in elems["edges"])

    ra = api_client.get(f"/api/accounts/{acc}")
    assert ra.status_code == 200
    assert "reasons" in ra.json() and "features" in ra.json()

    rt = api_client.get(f"/api/accounts/{acc}/transactions")
    assert rt.status_code == 200 and len(rt.json()["transactions"]) > 0

    rs = api_client.get(f"/api/search?q={acc[:3]}&limit=5")
    assert rs.status_code == 200 and len(rs.json()["results"]) >= 1

    rm = api_client.get("/api/metrics")
    assert rm.status_code == 200
    assert "ablation" in rm.json() and "pr_vs_k" in rm.json()

    for resp in (rh, ro, rr, rg, ra, rt, rs, rm):
        assert "NaN" not in resp.text and "Infinity" not in resp.text
        _assert_no_nan_inf(json.loads(resp.text))


def test_a2_unknown_account_404(api_client: TestClient) -> None:
    """T-A2: unknown account returns 404 with a clear detail message."""
    r = api_client.get("/api/accounts/DOES_NOT_EXIST_999")
    assert r.status_code == 404
    assert "detail" in r.json() and "DOES_NOT_EXIST_999" in r.json()["detail"]


def test_a10_csv_exports_neutralize_formula_injection(api_client: TestClient) -> None:
    """T-A10: CSV exports neutralize formula cells starting with = + - @."""
    metrics = api_client.get("/api/metrics").json()
    t_end = metrics["test_range"][1]
    # Trigger an alert on an account whose ID starts with '='
    burst = [
        {"ts": t_end, "src": f"INJ_S_{i}", "dst": "=cmd|'/C calc'!A0", "amt": 6500.0, "fmt": "Wire"}
        for i in range(12)
    ] + [
        {"ts": t_end, "src": "=cmd|'/C calc'!A0", "dst": f"INJ_D_{j}", "amt": 6100.0, "fmt": "ACH"}
        for j in range(4)
    ]
    rp = api_client.post("/api/transactions", json=burst)
    assert rp.status_code == 200

    rcsv = api_client.get("/api/export/alerts.csv")
    assert rcsv.status_code == 200
    assert "'=cmd|" in rcsv.text
    assert ",=cmd|" not in rcsv.text
