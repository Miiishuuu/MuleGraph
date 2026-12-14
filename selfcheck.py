"""End-to-end API and WebSocket smoke check against a temporary SQLite database."""

from __future__ import annotations

import io
import sys
import tempfile
from pathlib import Path

import pandas as pd
from fastapi.testclient import TestClient

from app.main import create_app
from core.config import ARTIFACTS_DIR


def main() -> int:
    required = ("meta.json", "xgb.json", "scores.parquet", "edges.parquet")
    missing = [f for f in required if not (ARTIFACTS_DIR / f).exists()]
    if missing:
        print(f"FAIL: Missing artifacts ({', '.join(missing)}). Run 'python train.py' first.", file=sys.stderr)
        return 1

    results: list[tuple[str, bool, str]] = []

    def check(name: str, fn) -> None:
        try:
            detail = fn()
            results.append((name, True, detail or "OK"))
        except Exception as exc:
            results.append((name, False, f"{type(exc).__name__}: {exc}"))

    with tempfile.TemporaryDirectory() as tmp_dir:
        db_path = Path(tmp_dir) / "selfcheck.db"
        app = create_app(artifacts_dir=ARTIFACTS_DIR, db_path=db_path)

        with TestClient(app) as client:
            state: dict = {}

            def t_health():
                r = client.get("/api/health")
                assert r.status_code == 200 and r.json()["db_ok"] is True
                return f"source={r.json()['source']}"

            def t_overview():
                r = client.get("/api/overview?k=200")
                assert r.status_code == 200
                data = r.json()
                assert "rings" in data and "flagged" in data
                return f"rings={data['rings']}, flagged={data['flagged']}"

            def t_rings():
                r = client.get("/api/rings?k=200&min_size=3")
                assert r.status_code == 200
                rings = r.json()["rings"]
                assert len(rings) > 0
                state["ring_id"] = rings[0]["id"]
                state["acc"] = rings[0]["accounts"][0]
                return f"count={len(rings)}"

            def t_ring_graph():
                r = client.get(f"/api/rings/{state['ring_id']}/graph")
                assert r.status_code == 200
                elems = r.json()["elements"]
                assert len(elems["nodes"]) > 0
                return f"nodes={len(elems['nodes'])}, edges={len(elems['edges'])}"

            def t_ring_csv():
                r = client.get(f"/api/rings/{state['ring_id']}/case.csv")
                assert r.status_code == 200 and "ring_key" in r.text
                return f"bytes={len(r.text)}"

            def t_account():
                r = client.get(f"/api/accounts/{state['acc']}")
                assert r.status_code == 200 and "reasons" in r.json()
                r2 = client.get(f"/api/accounts/{state['acc']}/transactions")
                assert r2.status_code == 200
                r404 = client.get("/api/accounts/UNKNOWN_ACC_99999")
                assert r404.status_code == 404
                return f"risk={r.json()['risk']}"

            def t_search_metrics():
                rs = client.get(f"/api/search?q={state['acc'][:3]}&limit=5")
                assert rs.status_code == 200 and len(rs.json()["results"]) >= 1
                rm = client.get("/api/metrics")
                assert rm.status_code == 200 and len(rm.json()["ablation"]) >= 3
                return f"ablation_rows={len(rm.json()['ablation'])}"

            def t_live_ws_and_alerts():
                ov = client.get("/api/metrics").json()
                t_end = pd.Timestamp(ov["test_range"][1])
                burst = [
                    {
                        "ts": (t_end + pd.Timedelta(minutes=i + 1)).strftime("%Y-%m-%dT%H:%M:%SZ"),
                        "src": f"SC_SRC_{i}",
                        "dst": "SC_MULE_HUB",
                        "amt": 6200.0,
                        "fmt": "Wire",
                    }
                    for i in range(12)
                ] + [
                    {
                        "ts": (t_end + pd.Timedelta(minutes=20 + j)).strftime("%Y-%m-%dT%H:%M:%SZ"),
                        "src": "SC_MULE_HUB",
                        "dst": f"SC_COL_{j}",
                        "amt": 5900.0,
                        "fmt": "ACH",
                    }
                    for j in range(4)
                ]
                with client.websocket_connect("/ws/alerts") as ws:
                    rp = client.post("/api/transactions", json=burst)
                    assert rp.status_code == 200
                    assert rp.json()["accepted"] == 16
                    assert len(rp.json()["alerts"]) >= 1
                    msg = ws.receive_json()
                    assert msg["type"] == "alert"
                    state["alert_id"] = msg["alert"]["id"]
                ra = client.get("/api/alerts")
                assert ra.status_code == 200 and len(ra.json()["alerts"]) >= 1
                rp2 = client.patch(f"/api/alerts/{state['alert_id']}", json={"status": "acknowledged"})
                assert rp2.status_code == 200 and rp2.json()["status"] == "acknowledged"
                rcsv = client.get("/api/export/alerts.csv")
                assert rcsv.status_code == 200 and "SC_MULE_HUB" in rcsv.text
                return f"alert_id={state['alert_id']}"

            def t_upload():
                ov = client.get("/api/metrics").json()
                t_end = pd.Timestamp(ov["test_range"][1])
                ts = (t_end + pd.Timedelta(minutes=40)).strftime("%Y-%m-%dT%H:%M:%SZ")
                csv_body = f"\ufeffts,src,dst,amt,fmt\n{ts},UP_A,UP_B,500,Wire\n{ts},UP_B,UP_B,10,Wire\n"
                files = {"file": ("batch.csv", io.BytesIO(csv_body.encode("utf-8")), "text/csv")}
                ru = client.post("/api/transactions/upload", files=files)
                assert ru.status_code == 200
                data = ru.json()
                assert data["accepted"] == 1 and data["rejected"] == 1
                return "accepted=1, rejected=1"

            def t_replay():
                assert client.post("/api/replay/start").status_code == 200
                assert client.post("/api/replay/speed", json={"speed": 20}).status_code == 200
                assert client.post("/api/replay/pause").status_code == 200
                assert client.post("/api/replay/resume").status_code == 200
                assert client.get("/api/replay/status").status_code == 200
                assert client.post("/api/replay/reset").status_code == 200
                return "state=idle"

            def t_cases():
                rc = client.post("/api/cases", json={"ring_id": state["ring_id"], "priority": "high"})
                assert rc.status_code == 200
                cid = rc.json()["id"]
                assert client.get("/api/cases").status_code == 200
                assert client.post(f"/api/cases/{cid}/notes", json={"note": "Verified burst"}).status_code == 200
                assert client.patch(f"/api/cases/{cid}", json={"status": "hold_recommended"}).status_code == 200
                rg = client.get(f"/api/cases/{cid}")
                assert rg.status_code == 200 and len(rg.json()["notes"]) == 1
                return f"case_id={cid}"

            def t_settings_admin():
                assert client.get("/api/settings").status_code == 200
                assert client.put("/api/settings", json={"alert_threshold": 0.72, "alert_dedupe_minutes": 10}).status_code == 200
                assert client.get("/api/audit?limit=20").status_code == 200
                assert client.get("/api/db/stats").status_code == 200
                assert client.post("/api/admin/reset-live", json={"confirm": True}).status_code == 200
                return "reset_ok"

            for label, fn in [
                ("GET /api/health", t_health),
                ("GET /api/overview", t_overview),
                ("GET /api/rings", t_rings),
                ("GET /api/rings/{id}/graph", t_ring_graph),
                ("GET /api/rings/{id}/case.csv", t_ring_csv),
                ("GET /api/accounts/*", t_account),
                ("GET /api/search & /api/metrics", t_search_metrics),
                ("POST /api/transactions + WS + alerts", t_live_ws_and_alerts),
                ("POST /api/transactions/upload", t_upload),
                ("POST/GET /api/replay/*", t_replay),
                ("Cases lifecycle & notes", t_cases),
                ("Settings, audit, stats, reset-live", t_settings_admin),
            ]:
                check(label, fn)

    print(f"{'Check':<42} {'Result':<8} Detail")
    print("-" * 80)
    failed = 0
    for name, ok, detail in results:
        tag = "PASS" if ok else "FAIL"
        if not ok:
            failed += 1
        print(f"{name:<42} {tag:<8} {detail}")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
