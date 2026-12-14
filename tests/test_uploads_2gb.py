"""Tests for 2 GB chunked/resumable uploads, streaming ingestion, and upload security."""

from __future__ import annotations

import hashlib
import io
import shutil
import time
from pathlib import Path

import pandas as pd
import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from core.config import MAX_UPLOAD_BYTES


@pytest.fixture
def upload_client(demo_artifacts: Path, tmp_path: Path):
    app = create_app(
        artifacts_dir=demo_artifacts,
        db_path=tmp_path / "uploads.db",
        web_dir=tmp_path / "no_web",
    )
    with TestClient(app) as client:
        yield client, tmp_path


def test_upload_rejects_binary_and_traversal_and_oversize(upload_client) -> None:
    """Verify magic-byte rejection, extension check, path traversal safety, and >2 GB 413."""
    client, _ = upload_client

    # Binary zip/xlsx signature disguised as .csv
    r_bin = client.post(
        "/api/transactions/upload",
        files={"file": ("evil.csv", io.BytesIO(b"PK\x03\x04\x00\x00fake"), "text/csv")},
    )
    assert r_bin.status_code == 422

    # Disallowed extension
    r_ext = client.post(
        "/api/transactions/upload",
        files={"file": ("payload.exe", io.BytesIO(b"ts,src,dst,amt\n"), "text/plain")},
    )
    assert r_ext.status_code == 422

    # > 2 GB session init rejected with 413
    r_big = client.post(
        "/api/uploads/init",
        json={"filename": "../../big.csv", "total_size": MAX_UPLOAD_BYTES + 1},
    )
    assert r_big.status_code == 413

    # Invalid upload_id path traversal rejected (404 from router on encoded slashes, 422 from _UPLOAD_ID_RE)
    r_trav1 = client.get("/api/uploads/..%2F..%2Fetc%2Fpasswd")
    assert r_trav1.status_code in (404, 422)
    r_trav2 = client.get("/api/uploads/.._bad_id")
    assert r_trav2.status_code == 422


def test_upload_disk_space_check_507(upload_client, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify 507 Insufficient Storage when disk free space is below required threshold."""
    client, _ = upload_client
    monkeypatch.setattr(shutil, "disk_usage", lambda _: shutil._ntuple_diskusage(1000, 990, 10))
    r = client.post("/api/uploads/init", json={"filename": "ok.csv", "total_size": 1024})
    assert r.status_code == 507


def test_chunked_resumable_upload_and_dedupe(upload_client) -> None:
    """Verify multi-chunk upload, interrupted resume, SHA-256 verification, processing, and dedupe."""
    client, tmp_path = upload_client
    t_end = pd.Timestamp(client.get("/api/metrics").json()["test_range"][1])

    # Build a 6,500-row CSV (~320 KB) exceeding MAX_BATCH_SIZE=5000 to verify streaming path
    lines = ["ts,src,dst,amt,fmt\n"]
    for i in range(6500):
        ts = (t_end + pd.Timedelta(seconds=i + 1)).strftime("%Y-%m-%dT%H:%M:%SZ")
        lines.append(f"{ts},CHK_S_{i % 200},CHK_D_{i % 150},{100.0 + (i % 50):.2f},Wire\n")
    raw_bytes = "".join(lines).encode("utf-8")
    digest = hashlib.sha256(raw_bytes).hexdigest()

    chunk_size = 100 * 1024  # 100 KB chunks -> 4 chunks
    init_resp = client.post(
        "/api/uploads/init",
        json={"filename": "stream_6500.csv", "total_size": len(raw_bytes), "chunk_size": chunk_size, "sha256": digest},
    )
    assert init_resp.status_code == 200
    uid = init_resp.json()["upload_id"]
    total_chunks = init_resp.json()["total_chunks"]
    assert total_chunks >= 3

    # Simulate interrupted upload: upload only chunk 0 and 1, then check resume state
    for idx in range(2):
        part = raw_bytes[idx * chunk_size : (idx + 1) * chunk_size]
        rc = client.put(f"/api/uploads/{uid}/chunk?index={idx}", content=part)
        assert rc.status_code == 200

    st_mid = client.get(f"/api/uploads/{uid}").json()
    assert st_mid["received_chunks"] == [0, 1]

    # Resume remaining chunks
    for idx in range(2, total_chunks):
        part = raw_bytes[idx * chunk_size : (idx + 1) * chunk_size]
        rc = client.put(f"/api/uploads/{uid}/chunk?index={idx}", content=part)
        assert rc.status_code == 200

    comp = client.post(f"/api/uploads/{uid}/complete")
    assert comp.status_code == 200

    # Poll until processing completes
    final = None
    for _ in range(60):
        st = client.get(f"/api/uploads/{uid}").json()
        if st["status"] in ("completed", "failed", "cancelled"):
            final = st
            break
        time.sleep(0.1)

    assert final is not None and final["status"] == "completed"
    assert final["accepted"] == 6500
    assert final["duplicates"] == 0
    assert not (tmp_path / "uploads_tmp" / f"{uid}.part").exists()

    # Re-upload directly via /api/transactions/upload -> all 6500 ignored as duplicates
    r_dup = client.post(
        "/api/transactions/upload",
        files={"file": ("stream_6500.csv", io.BytesIO(raw_bytes), "text/csv")},
    )
    assert r_dup.status_code == 200
    assert r_dup.json()["accepted"] == 0
    assert r_dup.json()["duplicates"] == 6500


def test_cancel_upload_cleans_temp_files(upload_client) -> None:
    """Verify DELETE /api/uploads/{id} removes temp files immediately."""
    client, tmp_path = upload_client
    init_resp = client.post(
        "/api/uploads/init",
        json={"filename": "cancel_me.csv", "total_size": 1024, "chunk_size": 65536},
    )
    uid = init_resp.json()["upload_id"]
    client.put(f"/api/uploads/{uid}/chunk?index=0", content=b"ts,src,dst,amt\n2022-09-10T00:00:00Z,A,B,10\n")
    assert (tmp_path / "uploads_tmp" / f"{uid}.part").exists()

    del_resp = client.delete(f"/api/uploads/{uid}")
    assert del_resp.status_code == 200
    assert del_resp.json()["status"] == "cancelled"
    assert not (tmp_path / "uploads_tmp" / f"{uid}.part").exists()
    assert not (tmp_path / "uploads_tmp" / f"{uid}.meta.json").exists()
