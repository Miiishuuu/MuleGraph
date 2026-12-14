"""Cases, settings, and admin API tests (T-A8, T-A9, T-A12)."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.main import create_app


@pytest.fixture
def cases_client(demo_artifacts: Path, tmp_path: Path):
    app = create_app(artifacts_dir=demo_artifacts, db_path=tmp_path / "cases.db", web_dir=tmp_path / "no_web")
    with TestClient(app) as client:
        yield client


def test_a8_case_lifecycle_and_audit(cases_client: TestClient) -> None:
    """T-A8: create case -> add note -> change status -> close, verifying audit entries."""
    rings = cases_client.get("/api/rings").json()["rings"]
    ring_id = rings[0]["id"]

    rc = cases_client.post(
        "/api/cases",
        json={"ring_id": ring_id, "priority": "high"},
        headers={"X-Actor": "lead_investigator"},
    )
    assert rc.status_code == 200
    case_id = rc.json()["id"]

    rn = cases_client.post(
        f"/api/cases/{case_id}/notes",
        json={"note": "Confirmed rapid pass-through cluster"},
        headers={"X-Actor": "lead_investigator"},
    )
    assert rn.status_code == 200

    ru1 = cases_client.patch(
        f"/api/cases/{case_id}",
        json={"status": "hold_recommended", "assignee": "qa_team"},
    )
    assert ru1.status_code == 200
    assert ru1.json()["status"] == "hold_recommended"

    ru2 = cases_client.patch(f"/api/cases/{case_id}", json={"status": "closed_confirmed"})
    assert ru2.status_code == 200

    detail = cases_client.get(f"/api/cases/{case_id}").json()
    assert detail["status"] == "closed_confirmed"
    assert len(detail["notes"]) == 1
    actions = [a["action"] for a in detail["audit"]]
    assert actions == ["case_create", "case_note", "case_update", "case_update"]


def test_a9_settings_range_validation(cases_client: TestClient) -> None:
    """T-A9: PUT /api/settings validates alert_threshold (0.5-0.99) and dedupe (1-120)."""
    r_bad1 = cases_client.put("/api/settings", json={"alert_threshold": 0.2, "alert_dedupe_minutes": 15})
    r_bad2 = cases_client.put("/api/settings", json={"alert_threshold": 0.7, "alert_dedupe_minutes": 500})
    assert r_bad1.status_code == 422
    assert r_bad2.status_code == 422

    r_ok = cases_client.put("/api/settings", json={"alert_threshold": 0.85, "alert_dedupe_minutes": 30})
    assert r_ok.status_code == 200
    assert r_ok.json()["alert_threshold"] == 0.85
    assert r_ok.json()["alert_dedupe_minutes"] == 30


def test_a12_reset_live_requires_confirm_true(cases_client: TestClient) -> None:
    """T-A12: POST /api/admin/reset-live rejects confirm:false and succeeds on confirm:true."""
    r_no = cases_client.post("/api/admin/reset-live", json={"confirm": False})
    assert r_no.status_code == 400

    r_yes = cases_client.post("/api/admin/reset-live", json={"confirm": True})
    assert r_yes.status_code == 200
    assert r_yes.json()["status"] == "ok"
