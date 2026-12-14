"""Live transaction, CSV upload, WebSocket, and alert API tests (T-A3 through T-A7)."""

from __future__ import annotations

import io
from pathlib import Path

import pandas as pd
import pytest
from fastapi.testclient import TestClient

from app.main import create_app


@pytest.fixture
def live_client(demo_artifacts: Path, tmp_path: Path):
    app = create_app(artifacts_dir=demo_artifacts, db_path=tmp_path / "live.db", web_dir=tmp_path / "no_web")
    with TestClient(app) as client:
        yield client


def test_a3_invalid_transaction_422(live_client: TestClient) -> None:
    """T-A3: negative amount, self-transfer, and bad timestamp return 422."""
    r1 = live_client.post("/api/transactions", json={"ts": "2022-09-10T10:00:00Z", "src": "A", "dst": "B", "amt": -5})
    r2 = live_client.post("/api/transactions", json={"ts": "2022-09-10T10:00:00Z", "src": "A", "dst": "A", "amt": 50})
    r3 = live_client.post("/api/transactions", json={"ts": "not-a-date", "src": "A", "dst": "B", "amt": 50})
    assert r1.status_code == 422
    assert r2.status_code == 422
    assert r3.status_code == 422


def test_a4_batch_over_5000_returns_413(live_client: TestClient) -> None:
    """T-A4: batch exceeding 5000 transactions returns 413."""
    payload = [
        {"ts": "2022-09-10T10:00:00Z", "src": f"S_{i}", "dst": f"D_{i}", "amt": 10.0}
        for i in range(5001)
    ]
    r = live_client.post("/api/transactions", json=payload)
    assert r.status_code == 413


def test_a5_csv_upload_good_bom_and_bad_rows(live_client: TestClient) -> None:
    """T-A5: CSV upload handles good rows, UTF-8 BOM, and reports rejected rows with reasons."""
    t_end = live_client.get("/api/metrics").json()["test_range"][1]
    good = f"ts,src,dst,amt,fmt\n{t_end},G_SRC,G_DST,100,Wire\n"
    r_good = live_client.post(
        "/api/transactions/upload",
        files={"file": ("good.csv", io.BytesIO(good.encode("utf-8")), "text/csv")},
    )
    assert r_good.status_code == 200
    assert r_good.json()["accepted"] == 1
    assert r_good.json()["rejected"] == 0

    bom_and_bad = (
        f"\ufeffts,src,dst,amt,fmt\n"
        f"{t_end},BOM_S,BOM_D,200,ACH\n"
        f"bad-ts,X,Y,10,Wire\n"
        f"{t_end},SELF,SELF,10,Wire\n"
        f"{t_end},NEG_S,NEG_D,-9,Wire\n"
    )
    r_bom = live_client.post(
        "/api/transactions/upload",
        files={"file": ("bom.csv", io.BytesIO(bom_and_bad.encode("utf-8")), "text/csv")},
    )
    assert r_bom.status_code == 200
    data = r_bom.json()
    assert data["accepted"] == 1
    assert data["rejected"] == 3
    assert len(data["errors"]) == 3


def test_a6_and_a7_websocket_alert_and_patch_status(live_client: TestClient) -> None:
    """T-A6 & T-A7: WebSocket receives alert after POSTed burst, and PATCH alert status persists."""
    t_end = pd.Timestamp(live_client.get("/api/metrics").json()["test_range"][1])
    burst = [
        {
            "ts": (t_end + pd.Timedelta(minutes=i + 1)).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "src": f"WS_S_{i}",
            "dst": "WS_HUB",
            "amt": 6500.0,
            "fmt": "Wire",
        }
        for i in range(12)
    ] + [
        {
            "ts": (t_end + pd.Timedelta(minutes=16 + j)).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "src": "WS_HUB",
            "dst": f"WS_C_{j}",
            "amt": 6100.0,
            "fmt": "ACH",
        }
        for j in range(4)
    ]

    with live_client.websocket_connect("/ws/alerts") as ws:
        rp = live_client.post("/api/transactions", json=burst)
        assert rp.status_code == 200
        assert len(rp.json()["alerts"]) >= 1
        msg = ws.receive_json()
        assert msg["type"] == "alert"
        alert_id = msg["alert"]["id"]

    rp2 = live_client.patch(f"/api/alerts/{alert_id}", json={"status": "acknowledged"})
    assert rp2.status_code == 200
    assert rp2.json()["status"] == "acknowledged"

    listed = live_client.get("/api/alerts?status=acknowledged").json()["alerts"]
    assert any(a["id"] == alert_id for a in listed)
