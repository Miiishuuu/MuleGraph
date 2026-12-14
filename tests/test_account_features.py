"""Tests for dual-format CSV detection, column preview, account-level feature ingestion, and separate ML."""

from __future__ import annotations

import io
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.main import create_app


@pytest.fixture
def dual_client(demo_artifacts: Path, tmp_path: Path):
    app = create_app(
        artifacts_dir=demo_artifacts,
        db_path=tmp_path / "dual.db",
        web_dir=tmp_path / "no_web",
    )
    with TestClient(app) as client:
        yield client, tmp_path


def test_preview_detects_transaction_account_and_unsupported(dual_client) -> None:
    """Preview endpoint detects transaction CSV, account-feature CSV, and unsupported schemas."""
    client, _ = dual_client

    # 1. Transaction-level CSV
    tx_csv = b"ts,src,dst,amt,fmt\n2022-09-10T10:00:00Z,A1,A2,500.0,Wire\n"
    r_tx = client.post("/api/uploads/preview", files={"file": ("tx.csv", io.BytesIO(tx_csv), "text/csv")})
    assert r_tx.status_code == 200
    assert r_tx.json()["dataset_type"] == "transaction"
    assert r_tx.json()["ml_compatibility"]["compatible_with_existing_model"] is True

    # 2. Account-level feature CSV (PAIa11-1, PAIa11-2, SW)
    acc_csv = (
        b"account,PAIa11-1,PAIa11-2,PAIa12,PAIa13,SW\n"
        b"ACC_001,12.5,0.42,100,3.1,US_EAST\n"
        b"ACC_002,99.1,1.88,250,8.4,EU_WEST\n"
    )
    r_acc = client.post("/api/uploads/preview", files={"file": ("acct.csv", io.BytesIO(acc_csv), "text/csv")})
    assert r_acc.status_code == 200
    d_acc = r_acc.json()
    assert d_acc["dataset_type"] == "account_features"
    assert d_acc["account_col"] == "account"
    assert d_acc["numeric_columns"] == ["PAIa11-1", "PAIa11-2", "PAIa12", "PAIa13"]
    assert d_acc["categorical_columns"] == ["SW"]
    assert d_acc["ml_compatibility"]["compatible_with_existing_model"] is False
    assert d_acc["ml_compatibility"]["mode"] == "unsupervised_outlier_only"
    assert len(d_acc["sample_rows"]) == 2

    # 3. Unsupported CSV
    bad_csv = b"foo,bar,baz\n1,2,3\n"
    r_bad = client.post("/api/uploads/preview", files={"file": ("bad.csv", io.BytesIO(bad_csv), "text/csv")})
    assert r_bad.status_code == 200
    assert r_bad.json()["dataset_type"] == "unsupported"
    assert len(r_bad.json()["validation_errors"]) >= 1


def test_account_features_unlabeled_preserves_names_values_and_no_fake_risk(dual_client) -> None:
    """Unlabeled account-level CSV stores exact features in SQLite and computes outlier scores only."""
    client, _ = dual_client
    csv_body = (
        "\ufeffaccount,PAIa11-1,PAIa11-2,PAIa12,SW\n"
        "AC_1,10.5,0.2,100,NORTH\n"
        "AC_2,11.0,0.3,110,NORTH\n"
        "AC_3,950.0,9.8,9900,SOUTH\n"
        "AC_3,950.0,9.8,9900,SOUTH\n"  # duplicate account
        ",5.0,0.1,50,EAST\n"           # missing account id -> rejected
        "AC_4,bad_num,0.4,120,WEST\n"   # malformed numeric -> coerced with diagnostic
    )
    ru = client.post(
        "/api/transactions/upload",
        files={"file": ("pai_features.csv", io.BytesIO(csv_body.encode("utf-8")), "text/csv")},
    )
    assert ru.status_code == 200
    data = ru.json()
    assert data["dataset_type"] == "account_features"
    assert data["n_accounts"] == 4
    assert data["n_features"] == 4
    assert data["duplicates"] == 1
    assert data["rejected"] == 1
    assert data["ml_status"] == "unsupervised_outlier_only"
    assert len(data["errors"]) >= 2

    ds_list = client.get("/api/datasets").json()["datasets"]
    assert len(ds_list) == 1
    did = ds_list[0]["id"]

    detail = client.get(f"/api/datasets/{did}").json()
    assert detail["numeric_cols"] == ["PAIa11-1", "PAIa11-2", "PAIa12"]
    assert detail["categorical_cols"] == ["SW"]
    rec_map = {r["acc"]: r for r in detail["records"]}
    assert rec_map["AC_1"]["features"]["PAIa11-1"] == 10.5
    assert rec_map["AC_1"]["categorical"]["SW"] == "NORTH"
    # Never invent supervised risk scores when no compatible model/labels exist
    assert rec_map["AC_1"]["risk_score"] is None
    assert rec_map["AC_1"]["outlier_score"] is not None


def test_account_features_labeled_trains_separate_xgb_chunked(dual_client) -> None:
    """Labeled account-level CSV streams in chunks and trains a separate XGBoost classifier."""
    client, _ = dual_client
    lines = ["account,PAIa11-1,PAIa11-2,SW,label\n"]
    for i in range(120):
        is_pos = 1 if i % 6 == 0 else 0
        v1 = 500.0 + i if is_pos else 10.0 + (i % 15)
        v2 = 8.5 if is_pos else 0.4
        sw = "HIGH_RISK_REG" if is_pos else "STD_REG"
        lines.append(f"LAB_{i:04d},{v1:.2f},{v2:.2f},{sw},{is_pos}\n")
    raw = "".join(lines).encode("utf-8")

    init = client.post(
        "/api/uploads/init",
        json={"filename": "labeled_accounts.csv", "total_size": len(raw), "chunk_size": 65536},
    )
    assert init.status_code == 200
    uid = init.json()["upload_id"]
    assert client.put(f"/api/uploads/{uid}/chunk?index=0", content=raw).status_code == 200
    assert client.post(f"/api/uploads/{uid}/complete").status_code == 200

    final = None
    for _ in range(60):
        st = client.get(f"/api/uploads/{uid}").json()
        if st["status"] in ("completed", "failed"):
            final = st
            break
        time.sleep(0.1)

    assert final is not None and final["status"] == "completed"
    assert final["dataset_type"] == "account_features"
    assert final["ml_status"] == "separate_account_xgb"
    assert final["accepted"] == 120

    ds = client.get("/api/datasets").json()["datasets"][0]
    assert "eval_metrics" in ds["ml_summary"]
    assert ds["ml_summary"]["eval_metrics"]["PR-AUC"] >= 0.8
    detail = client.get(f"/api/datasets/{ds['id']}").json()
    assert detail["records"][0]["risk_score"] is not None
