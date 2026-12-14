"""Database and security tests (T-DB1 through T-DB6)."""

from __future__ import annotations

import threading
from pathlib import Path

from core.config import SCHEMA_VERSION
from core.db import Database
from core.security import clean_text, csv_safe


def test_db1_schema_and_user_version(tmp_db: Database) -> None:
    """T-DB1: schema creates all tables and sets PRAGMA user_version == SCHEMA_VERSION."""
    assert tmp_db.user_version() == SCHEMA_VERSION
    with tmp_db.conn() as c:
        tables = {
            r["name"]
            for r in c.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        }
    expected = {
        "transactions",
        "accounts",
        "alerts",
        "cases",
        "case_accounts",
        "case_notes",
        "audit_log",
        "settings",
        "model_runs",
        "datasets",
        "account_feature_records",
    }
    assert expected.issubset(tables)


def test_db2_duplicate_transaction_ignored_and_counted(tmp_db: Database) -> None:
    """T-DB2: duplicate transaction is ignored and counted."""
    row = {
        "ts": "2022-09-08T10:00:00Z",
        "src": "B1_A1",
        "dst": "B1_A2",
        "amt": 250.5,
        "fmt": "Wire",
    }
    res1 = tmp_db.insert_transactions([row], source="live")
    res2 = tmp_db.insert_transactions([row], source="live")
    assert res1["accepted"] == 1
    assert res1["duplicates"] == 0
    assert res2["accepted"] == 0
    assert res2["duplicates"] == 1
    assert tmp_db.stats()["counts"]["transactions"] == 1


def test_db3_foreign_keys_cascade_on_case_delete(tmp_db: Database) -> None:
    """T-DB3: foreign keys cascade on case delete."""
    case = tmp_db.create_case(
        title="Ring #1 Investigation",
        accounts=["A1", "A2", "A3"],
        ring_key="ring-key-1",
    )
    tmp_db.add_case_note(case["id"], "Initial triage note", actor="alice")
    assert tmp_db.stats()["counts"]["case_notes"] == 1

    assert tmp_db.delete_case(case["id"], actor="alice") is True
    with tmp_db.conn() as c:
        acc_cnt = c.execute("SELECT COUNT(*) FROM case_accounts").fetchone()[0]
        note_cnt = c.execute("SELECT COUNT(*) FROM case_notes").fetchone()[0]
    assert acc_cnt == 0
    assert note_cnt == 0


def test_db4_every_mutation_writes_audit_row(tmp_db: Database) -> None:
    """T-DB4: every mutation writes an audit_log row."""
    tmp_db.insert_transactions(
        [{"ts": "2022-09-08T10:00:00Z", "src": "S1", "dst": "D1", "amt": 100.0}],
        source="live",
        actor="tester",
    )
    alert = tmp_db.create_alert("2022-09-08T10:00:00Z", "D1", 0.9, "High", "Fan-in", 1)
    tmp_db.update_alert_status(alert["id"], "acknowledged", actor="tester")
    case = tmp_db.create_case("Case A", ["D1"], actor="tester")
    tmp_db.add_case_note(case["id"], "Note 1", actor="tester")
    tmp_db.update_case(case["id"], status="under_review", actor="tester")
    tmp_db.update_settings(0.75, 20, actor="tester")
    tmp_db.reset_live_data(actor="tester")

    actions = [a["action"] for a in tmp_db.list_audit(limit=50)]
    for expected in [
        "transactions_ingest",
        "alert_create",
        "alert_status",
        "case_create",
        "case_note",
        "case_update",
        "settings_update",
        "reset_live_data",
    ]:
        assert expected in actions


def test_db5_concurrent_inserts_no_lock_errors(tmp_path: Path) -> None:
    """T-DB5: 8 threads x 50 inserts end with exactly 400 rows and no lock errors."""
    db = Database(tmp_path / "concurrent.db")
    db.init_schema()
    errors: list[Exception] = []

    def worker(tid: int) -> None:
        try:
            for i in range(50):
                db.insert_transactions(
                    [
                        {
                            "ts": f"2022-09-08T10:{tid:02d}:{i:02d}Z",
                            "src": f"S_{tid}_{i}",
                            "dst": f"D_{tid}_{i}",
                            "amt": 10.0 + i,
                        }
                    ],
                    source="live",
                    actor=f"worker-{tid}",
                )
        except Exception as exc:  # pragma: no cover - captured for assertion
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(t,)) for t in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    try:
        assert not errors
        assert db.stats()["counts"]["transactions"] == 400
    finally:
        db.close()


def test_db6_sql_injection_strings_stored_literally(tmp_db: Database) -> None:
    """T-DB6: SQL-injection strings in text fields are stored literally and harmless."""
    sqli = "'; DROP TABLE cases; --"
    case = tmp_db.create_case(title=sqli, accounts=["A1"], summary=sqli, actor=sqli)
    note = tmp_db.add_case_note(case["id"], note=sqli, actor=sqli)
    fetched = tmp_db.get_case(case["id"])
    assert fetched is not None
    assert fetched["title"] == sqli
    assert fetched["summary"] == sqli
    assert note is not None
    assert note["note"] == sqli
    assert csv_safe("=cmd|' /C calc'!A0") == "'=cmd|' /C calc'!A0"
    assert clean_text("hi\x00there\x07") == "hithere"
