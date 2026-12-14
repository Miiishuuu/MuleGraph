"""Tests for enterprise intelligence, hop time machine, PDF reports, alias CSV, freeze workflow, and AI assistant."""

from __future__ import annotations

import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.main import create_app


@pytest.fixture(scope="module")
def api_client(demo_artifacts: Path, tmp_path_factory: pytest.TempPathFactory):
    tmp_dir = tmp_path_factory.mktemp("enterprise_api")
    app = create_app(artifacts_dir=demo_artifacts, db_path=tmp_dir / "enterprise.db", web_dir=tmp_dir / "no_web")
    with TestClient(app) as client:
        yield client


def test_enterprise_ring_report_hops_and_pdf(api_client) -> None:
    rings_res = api_client.get("/api/rings?k=200&min_size=3").json()
    rings = rings_res["rings"]
    assert len(rings) >= 1
    rid = rings[0]["id"]

    rep = api_client.get(f"/api/rings/{rid}/report?k=200&min_size=3")
    assert rep.status_code == 200
    data = rep.json()
    assert data["ring_code"] == f"MR-{rid:03d}"
    assert len(data["account_breakdown"]) == data["ring"]["size"]
    assert data["hop_count"] >= 1
    assert isinstance(data["hops"], list)
    assert data["hops"][0]["hop"] == 1
    assert data["hops"][-1]["cumulative_amount"] > 0

    pdf_resp = api_client.get(f"/api/rings/{rid}/report.pdf?k=200&min_size=3")
    assert pdf_resp.status_code == 200
    assert pdf_resp.headers["content-type"].startswith("application/pdf")
    assert pdf_resp.content.startswith(b"%PDF-1.4")
    assert b"%%EOF" in pdf_resp.content[-64:]

    json_resp = api_client.get(f"/api/rings/{rid}/report.json?k=200&min_size=3")
    assert json_resp.status_code == 200


def test_account_deep_profile_and_freeze_workflow(api_client) -> None:
    search = api_client.get("/api/search?q=&limit=1").json()["results"]
    assert search
    acc = search[0]["acc"]

    deep = api_client.get(f"/api/accounts/{acc}/deep")
    assert deep.status_code == 200
    body = deep.json()
    assert body["acc"] == acc
    assert "degree_centrality" in body["behaviour"]
    assert "betweenness_centrality" in body["behaviour"]
    assert "pagerank" in body["behaviour"]
    assert "do not establish" in body["behaviour"]["centrality_disclaimer"].lower()

    rec = api_client.post(f"/api/accounts/{acc}/freeze-recommend", json={"rationale": "Test cycle suspicion"}, headers={"X-Actor": "qa_lead"})
    assert rec.status_code == 200
    assert rec.json()["status"] == "recommended"

    app = api_client.post(f"/api/accounts/{acc}/freeze-approve", json={"rationale": "Supervisor signoff"}, headers={"X-Actor": "supervisor"})
    assert app.status_code == 200
    assert app.json()["status"] == "approved"

    sim = api_client.post(f"/api/accounts/{acc}/freeze-simulate", json={"rationale": "Simulated hold"}, headers={"X-Actor": "supervisor"})
    assert sim.status_code == 200
    assert sim.json()["status"] == "simulated_frozen"

    st = api_client.get(f"/api/accounts/{acc}/status").json()
    assert st["detection_status"] == "Simulated Frozen"
    assert st["status_record"]["simulated"] is True

    clr = api_client.post(f"/api/accounts/{acc}/clear", json={"rationale": "False positive review"})
    assert clr.status_code == 200
    assert clr.json()["status"] == "Cleared"

    audit = api_client.get("/api/audit?limit=30").json()["audit"]
    actions = [a["action"] for a in audit]
    assert "freeze_recommend" in actions
    assert "freeze_simulate" in actions
    assert "account_clear" in actions


def test_aliased_semicolon_csv_preview_and_stages(api_client) -> None:
    csv_text = (
        "transaction_date;debit_account;credit_account;transfer_amount;tx_type\n"
        "2022-09-10T10:00:00Z;ALIAS_SRC_1;ALIAS_DST_1;$1,250.50;WIRE\n"
        "2022-09-10T10:05:00Z;ALIAS_DST_1;ALIAS_DST_2;$1,190.00;ACH\n"
    ).encode("utf-8")

    prev = api_client.post("/api/uploads/preview", files={"file": ("bank_aliases.csv", csv_text, "text/csv")})
    assert prev.status_code == 200
    pdata = prev.json()
    assert pdata["dataset_type"] == "transaction"
    assert pdata["delimiter"] == ";"
    assert pdata["detected_mapping"]["src"] == "debit_account"
    assert pdata["detected_mapping"]["dst"] == "credit_account"

    init = api_client.post("/api/uploads/init", json={"filename": "bank_aliases.csv", "total_size": len(csv_text), "chunk_size": 65536}).json()
    uid = init["upload_id"]
    put = api_client.put(f"/api/uploads/{uid}/chunk?index=0", content=csv_text)
    assert put.status_code == 200

    comp = api_client.post(f"/api/uploads/{uid}/complete", json={"column_mapping": pdata["detected_mapping"]})
    assert comp.status_code == 200
    for _ in range(40):
        st = api_client.get(f"/api/uploads/{uid}").json()
        if st["status"] in ("completed", "failed"):
            break
        time.sleep(0.08)
    assert st["status"] == "completed"
    assert st["accepted"] == 2
    assert len(st["stages"]) == 10
    assert all(s["status"] == "completed" for s in st["stages"])
    assert st["accounts_checked"] >= 3
    sess = api_client.get(f"/api/analyses/session/{uid}").json()
    assert "ai_summary" in sess
    assert all(a["risk"] >= sess["threshold"] for a in sess["suspicious_accounts"])


def test_grounded_assistant_and_live_feed(api_client) -> None:
    rings = api_client.get("/api/rings?k=200&min_size=3").json()["rings"]
    rid = rings[0]["id"]
    res = api_client.post("/api/assistant/query", json={"query": f"Explain why MR-{rid:03d} has a high risk score", "ring_id": rid})
    assert res.status_code == 200
    body = res.json()
    assert body["grounded"] is True
    assert body["llm_connected"] is False
    assert f"MR-{rid:03d}" in body["answer"]

    miss = api_client.post("/api/assistant/query", json={"query": "Explain why NONEXISTENT_999999 was flagged", "acc": "NONEXISTENT_999999"})
    assert miss.status_code == 200
    assert "not found" in miss.json()["answer"].lower()

    feed = api_client.get("/api/live/feed?limit=15")
    assert feed.status_code == 200
    assert len(feed.json()["items"]) >= 1

    stop_r = api_client.post("/api/replay/stop")
    assert stop_r.status_code == 200


def test_permanent_report_repository_live_analysis_and_restart_survival(demo_artifacts: Path, tmp_path: Path) -> None:
    db_file = tmp_path / "persist_reports.db"
    app1 = create_app(artifacts_dir=demo_artifacts, db_path=db_file, web_dir=tmp_path / "no_web")
    with TestClient(app1) as c1:
        live_res = c1.get("/api/analyses/live").json()
        assert live_res["accounts_checked"] >= live_res["suspicious_count"]
        assert live_res["non_suspicious_count"] == live_res["accounts_checked"] - live_res["suspicious_count"]
        assert all(a["risk"] >= live_res["threshold"] for a in live_res["suspicious_accounts"])
        assert "Fan-in means" in live_res["ai_summary"] or "Multiple hops means" in live_res["ai_summary"]

        gen = c1.post("/api/reports/generate", json={"analysis_type": "LIVE"}, headers={"X-Actor": "senior_qa"}).json()
        rcode = gen["report_code"]
        assert rcode == "REPORT_001"
        assert Path(gen["pdf_path"]).exists()
        assert Path(gen["json_path"]).exists()
        assert Path(gen["csv_path"]).exists()
        assert Path(gen["png_path"]).exists()

        png_resp = c1.get(f"/api/reports/{rcode}/graph.png")
        assert png_resp.status_code == 200
        assert png_resp.content.startswith(b"\x89PNG\r\n\x1a\n")

        pdf_resp = c1.get(f"/api/reports/{rcode}/pdf")
        assert pdf_resp.status_code == 200
        assert pdf_resp.content.startswith(b"%PDF-1.4")
        assert b"/Subtype /Image" in pdf_resp.content

        csv_resp = c1.get(f"/api/reports/{rcode}/csv")
        assert csv_resp.status_code == 200
        assert "SUSPICIOUS_ACCOUNT" in csv_resp.text

    # Re-instantiate fresh FastAPI app against same DB/reports dir to verify restart persistence
    app2 = create_app(artifacts_dir=demo_artifacts, db_path=db_file, web_dir=tmp_path / "no_web")
    with TestClient(app2) as c2:
        listed = c2.get("/api/reports?analysis_type=LIVE").json()["reports"]
        assert any(r["report_code"] == rcode for r in listed)
        reopened = c2.get(f"/api/reports/{rcode}").json()
        assert reopened["report_code"] == rcode
        assert reopened["investigator_id"] == "senior_qa"
        aud = c2.get("/api/audit?limit=30").json()["audit"]
        acts = [a["action"] for a in aud]
        assert "report_generated" in acts
        assert "report_downloaded" in acts
