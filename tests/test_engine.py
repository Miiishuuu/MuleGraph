"""Live engine and restart persistence tests (T-E1 through T-E5, T-DB7)."""

from __future__ import annotations

import time
from pathlib import Path

import pandas as pd
import pytest

from core.engine import Engine


@pytest.fixture(scope="module")
def trained_artifacts(demo_artifacts: Path) -> Path:
    return demo_artifacts


def test_e1_burst_raises_one_alert_and_dedupes(trained_artifacts: Path, tmp_path: Path) -> None:
    """T-E1: burst of 12 senders raises one alert; second burst within dedupe window is suppressed."""
    eng = Engine(artifacts_dir=trained_artifacts, db_path=tmp_path / "e1.db")
    eng.load()
    try:
        t_end = pd.Timestamp(eng.meta["test_range"][1])
        burst1 = [
            {
                "ts": (t_end + pd.Timedelta(minutes=i + 1)).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "src": f"LIVE_SRC_{i}",
                "dst": "LIVE_MULE_HUB",
                "amt": 6500.0,
                "fmt": "Wire",
            }
            for i in range(12)
        ]
        # Also add rapid pass-throughs out of LIVE_MULE_HUB so risk decisively crosses threshold
        for j in range(4):
            burst1.append(
                {
                    "ts": (t_end + pd.Timedelta(minutes=15 + j)).strftime("%Y-%m-%dT%H:%M:%SZ"),
                    "src": "LIVE_MULE_HUB",
                    "dst": f"LIVE_COL_{j}",
                    "amt": 6100.0,
                    "fmt": "ACH",
                }
            )
        res1 = eng.ingest(burst1, source="live")
        assert res1["accepted"] == 16
        hub_alerts = [a for a in res1["alerts"] if a["acc"] == "LIVE_MULE_HUB"]
        assert len(hub_alerts) == 1

        # Second burst 2 minutes later for same account -> suppressed (no duplicate alert)
        burst2 = [
            {
                "ts": (t_end + pd.Timedelta(minutes=20 + i)).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "src": f"LIVE_SRC2_{i}",
                "dst": "LIVE_MULE_HUB",
                "amt": 6400.0,
                "fmt": "Wire",
            }
            for i in range(4)
        ]
        res2 = eng.ingest(burst2, source="live")
        assert [a for a in res2["alerts"] if a["acc"] == "LIVE_MULE_HUB"] == []
    finally:
        eng.close()


def test_e2_late_event_stored_and_skipped_old(trained_artifacts: Path, tmp_path: Path) -> None:
    """T-E2: late event older than window start is stored in DB and counted as skipped_old."""
    eng = Engine(artifacts_dir=trained_artifacts, db_path=tmp_path / "e2.db")
    eng.load()
    try:
        t_start = pd.Timestamp(eng.meta["test_range"][0])
        old_ts = (t_start - pd.Timedelta(days=5)).strftime("%Y-%m-%dT%H:%M:%SZ")
        res = eng.ingest(
            [{"ts": old_ts, "src": "OLD_S", "dst": "OLD_D", "amt": 500.0}],
            source="live",
        )
        assert res["accepted"] == 1
        assert res["skipped_old"] == 1
        assert res["alerts"] == []
        assert eng.db.stats()["live_transactions"] == 1
    finally:
        eng.close()


def test_e3_and_e4_replay_states_and_no_db_write(trained_artifacts: Path, tmp_path: Path) -> None:
    """T-E3 & T-E4: replay start/pause/resume/reset works and never writes to SQLite."""
    eng = Engine(artifacts_dir=trained_artifacts, db_path=tmp_path / "e3.db")
    eng.load()
    try:
        st_start = eng.start_replay()
        assert st_start["state"] == "running"
        time.sleep(0.15)
        st_pause = eng.pause_replay()
        assert st_pause["state"] in ("paused", "completed")
        if st_pause["state"] == "paused":
            st_res = eng.resume_replay()
            assert st_res["state"] == "running"
        st_reset = eng.reset_replay()
        assert st_reset["state"] == "idle"
        assert eng.db.stats()["counts"]["transactions"] == 0
        assert eng.db.stats()["counts"]["alerts"] == 0
    finally:
        eng.close()


def test_e5_500_tx_batch_scores_under_3s(trained_artifacts: Path, tmp_path: Path) -> None:
    """T-E5: scoring a 500-transaction batch completes well under 3 seconds."""
    eng = Engine(artifacts_dir=trained_artifacts, db_path=tmp_path / "e5.db")
    eng.load()
    try:
        t_end = pd.Timestamp(eng.meta["test_range"][1])
        batch = [
            {
                "ts": (t_end + pd.Timedelta(seconds=i * 10)).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "src": f"FAST_S_{i % 50}",
                "dst": f"FAST_D_{(i * 7) % 40}",
                "amt": 200.0 + (i % 100),
                "fmt": "ACH",
            }
            for i in range(500)
        ]
        t0 = time.perf_counter()
        res = eng.ingest(batch, source="live")
        elapsed = time.perf_counter() - t0
        assert res["accepted"] == 500
        assert elapsed < 3.0
    finally:
        eng.close()


def test_db7_restart_sees_earlier_live_transactions(trained_artifacts: Path, tmp_path: Path) -> None:
    """T-DB7: creating a new Engine on the same DB preserves live transactions and rescored accounts."""
    db_file = tmp_path / "restart.db"
    eng1 = Engine(artifacts_dir=trained_artifacts, db_path=db_file)
    eng1.load()
    t_end = pd.Timestamp(eng1.meta["test_range"][1])
    eng1.ingest(
        [
            {
                "ts": (t_end + pd.Timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "src": "PERSIST_SRC",
                "dst": "PERSIST_DST",
                "amt": 1234.56,
            }
        ],
        source="live",
    )
    eng1.close()

    eng2 = Engine(artifacts_dir=trained_artifacts, db_path=db_file)
    eng2.load()
    try:
        acc_info = eng2.account("PERSIST_SRC")
        assert acc_info is not None
        txs = eng2.account_tx("PERSIST_SRC")
        assert txs is not None and len(txs) >= 1
        assert any(t["dst"] == "PERSIST_DST" for t in txs)
    finally:
        eng2.close()
