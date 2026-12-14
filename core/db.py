"""SQLite persistence layer with WAL mode, foreign keys, schema versioning, and audit logging."""

from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

from core.config import (
    DEFAULT_ACTOR,
    DEFAULT_ALERT_DEDUPE_MINUTES,
    DEFAULT_ALERT_THRESHOLD,
    DEFAULT_AUTO_SIMULATED_FREEZE,
    DEFAULT_CRITICAL_THRESHOLD,
    MAX_WINDOW_ROWS,
    SCHEMA_VERSION,
)
from core.security import clean_text, json_safe


class DatabaseCorruptError(RuntimeError):
    """Raised when the SQLite database file is unreadable or corrupt."""


def utc_now_iso() -> str:
    """Return current UTC timestamp in ISO-8601 format."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def make_dedupe_key(ts: str, src: str, dst: str, amt: float) -> str:
    """Compute a deterministic SHA-1 deduplication key for a transaction."""
    payload = f"{ts}|{src}|{dst}|{round(float(amt), 2):.2f}"
    return hashlib.sha1(payload.encode("utf-8")).hexdigest()


_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS transactions (
    tx_id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL, src TEXT NOT NULL, dst TEXT NOT NULL,
    amt REAL NOT NULL CHECK(amt > 0), fmt TEXT,
    source TEXT NOT NULL CHECK(source IN ('batch', 'live', 'upload')),
    dedupe_key TEXT NOT NULL UNIQUE, created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_transactions_src ON transactions(src);
CREATE INDEX IF NOT EXISTS idx_transactions_dst ON transactions(dst);
CREATE INDEX IF NOT EXISTS idx_transactions_ts ON transactions(ts);
CREATE TABLE IF NOT EXISTS accounts (
    acc TEXT PRIMARY KEY, risk REAL, band TEXT,
    rule_score INTEGER, features_json TEXT, updated_at TEXT
);
CREATE TABLE IF NOT EXISTS alerts (
    id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT, acc TEXT,
    risk REAL, band TEXT, top_reason TEXT, tx_id INTEGER,
    status TEXT NOT NULL DEFAULT 'new' CHECK(status IN ('new', 'acknowledged', 'dismissed')),
    created_at TEXT
);
CREATE TABLE IF NOT EXISTS cases (
    id INTEGER PRIMARY KEY AUTOINCREMENT, ring_key TEXT, title TEXT,
    status TEXT NOT NULL DEFAULT 'open' CHECK(status IN ('open', 'under_review', 'hold_recommended', 'closed_false_positive', 'closed_confirmed')),
    priority TEXT NOT NULL DEFAULT 'medium' CHECK(priority IN ('low', 'medium', 'high')),
    assignee TEXT, summary TEXT, created_at TEXT, updated_at TEXT
);
CREATE TABLE IF NOT EXISTS case_accounts (
    case_id INTEGER REFERENCES cases(id) ON DELETE CASCADE,
    acc TEXT, PRIMARY KEY(case_id, acc)
);
CREATE TABLE IF NOT EXISTS case_notes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    case_id INTEGER REFERENCES cases(id) ON DELETE CASCADE,
    author TEXT, note TEXT, created_at TEXT
);
CREATE TABLE IF NOT EXISTS audit_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT, actor TEXT,
    action TEXT, entity TEXT, entity_id TEXT, detail_json TEXT
);
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS model_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT, trained_at TEXT,
    source TEXT, metrics_json TEXT, meta_json TEXT
);
CREATE TABLE IF NOT EXISTS datasets (
    id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL,
    dataset_type TEXT NOT NULL CHECK(dataset_type IN ('transaction', 'account_features')),
    account_col TEXT, n_rows INTEGER NOT NULL DEFAULT 0,
    n_accounts INTEGER NOT NULL DEFAULT 0, n_features INTEGER NOT NULL DEFAULT 0,
    numeric_cols_json TEXT, categorical_cols_json TEXT, label_col TEXT,
    ml_status TEXT, ml_summary_json TEXT, feature_stats_json TEXT,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS account_feature_records (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    dataset_id INTEGER NOT NULL REFERENCES datasets(id) ON DELETE CASCADE,
    acc TEXT NOT NULL, features_json TEXT NOT NULL, categorical_json TEXT,
    label INTEGER, risk_score REAL, outlier_score REAL, band TEXT,
    UNIQUE(dataset_id, acc)
);
CREATE INDEX IF NOT EXISTS idx_afr_dataset_acc ON account_feature_records(dataset_id, acc);
CREATE INDEX IF NOT EXISTS idx_afr_dataset_risk ON account_feature_records(dataset_id, risk_score DESC);
CREATE TABLE IF NOT EXISTS account_statuses (
    acc TEXT PRIMARY KEY,
    status TEXT NOT NULL DEFAULT 'Normal' CHECK(status IN ('Normal', 'Flagged', 'Under Investigation', 'Freeze Recommended', 'Freeze Requested', 'Simulated Frozen', 'Confirmed Frozen', 'Frozen', 'Cleared')),
    freeze_reason TEXT,
    recommended_by TEXT,
    approved_by TEXT,
    simulated INTEGER NOT NULL DEFAULT 1,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS freeze_recommendations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    acc TEXT NOT NULL,
    ring_id INTEGER,
    risk_score REAL,
    evidence_json TEXT,
    reason TEXT,
    status TEXT NOT NULL DEFAULT 'recommended' CHECK(status IN ('recommended', 'approved', 'simulated_frozen', 'external_requested', 'rejected')),
    actor TEXT,
    approved_by TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_freeze_acc ON freeze_recommendations(acc);
CREATE TABLE IF NOT EXISTS analysis_sessions (
    id TEXT PRIMARY KEY,
    analysis_type TEXT NOT NULL CHECK(analysis_type IN ('LIVE', 'DATA_ANALYSIS')),
    dataset_name TEXT,
    accounts_checked INTEGER NOT NULL DEFAULT 0,
    suspicious_count INTEGER NOT NULL DEFAULT 0,
    non_suspicious_count INTEGER NOT NULL DEFAULT 0,
    rings_count INTEGER NOT NULL DEFAULT 0,
    total_suspicious_amt REAL NOT NULL DEFAULT 0.0,
    summary_text TEXT,
    payload_json TEXT,
    actor TEXT,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS generated_reports (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    report_code TEXT NOT NULL UNIQUE,
    session_id TEXT,
    analysis_type TEXT NOT NULL CHECK(analysis_type IN ('LIVE', 'DATA_ANALYSIS')),
    ring_id INTEGER,
    actor TEXT,
    accounts_checked INTEGER NOT NULL DEFAULT 0,
    suspicious_count INTEGER NOT NULL DEFAULT 0,
    non_suspicious_count INTEGER NOT NULL DEFAULT 0,
    rings_count INTEGER NOT NULL DEFAULT 0,
    total_suspicious_amt REAL NOT NULL DEFAULT 0.0,
    status TEXT NOT NULL DEFAULT 'finalized',
    dir_path TEXT,
    pdf_path TEXT,
    json_path TEXT,
    csv_path TEXT,
    png_path TEXT,
    summary_text TEXT,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_reports_type_created ON generated_reports(analysis_type, id DESC);
"""


class Database:
    """Thread-safe SQLite repository for transactions, alerts, cases, settings, and audit logs."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._local = threading.local()
        self._lock = threading.RLock()
        self._conns: list[sqlite3.Connection] = []

    def _open_connection(self) -> sqlite3.Connection:
        try:
            c = sqlite3.connect(str(self.path), timeout=5.0, isolation_level=None, check_same_thread=False)
            c.row_factory = sqlite3.Row
            c.execute("PRAGMA journal_mode=WAL")
            c.execute("PRAGMA synchronous=NORMAL")
            c.execute("PRAGMA temp_store=FILE")
            c.execute("PRAGMA cache_size=-262144")
            c.execute("PRAGMA wal_autocheckpoint=20000")
            c.execute("PRAGMA foreign_keys=ON")
            c.execute("PRAGMA busy_timeout=5000")
            return c
        except sqlite3.DatabaseError as exc:
            raise DatabaseCorruptError(
                f"Corrupt or unreadable SQLite database at {self.path}: {exc}. Delete or pass --recreate-db."
            ) from exc

    def _get_thread_conn(self) -> sqlite3.Connection:
        conn = getattr(self._local, "conn", None)
        if conn is None:
            conn = self._open_connection()
            self._local.conn = conn
            with self._lock:
                self._conns.append(conn)
        return conn

    @contextmanager
    def conn(self) -> Iterator[sqlite3.Connection]:
        """Yield a thread-local SQLite connection wrapped in an atomic transaction."""
        with self._lock:
            c = self._get_thread_conn()
            in_tx = c.in_transaction
            if not in_tx:
                c.execute("BEGIN IMMEDIATE")
            try:
                yield c
            except Exception:
                if not in_tx and c.in_transaction:
                    c.execute("ROLLBACK")
                raise
            else:
                if not in_tx and c.in_transaction:
                    c.execute("COMMIT")

    def close(self) -> None:
        """Close all opened SQLite connections across threads."""
        with self._lock:
            for c in self._conns:
                try:
                    c.close()
                except sqlite3.Error:
                    pass
            self._conns.clear()
            if hasattr(self._local, "conn"):
                delattr(self._local, "conn")

    def init_schema(self) -> None:
        """Create tables, indexes, and default settings, and run schema migrations."""
        try:
            with self.conn() as c:
                self.migrate(c)
        except sqlite3.DatabaseError as exc:
            raise DatabaseCorruptError(
                f"Database schema check failed for {self.path}: {exc}. Delete or pass --recreate-db."
            ) from exc

    def migrate(self, c: sqlite3.Connection) -> None:
        """Apply pending schema migrations based on PRAGMA user_version."""
        version = int(c.execute("PRAGMA user_version").fetchone()[0])
        if version < 1:
            for stmt in _SCHEMA_SQL.strip().split(";"):
                sql = stmt.strip()
                if sql:
                    c.execute(sql)
            c.execute("INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)", ("alert_threshold", str(DEFAULT_ALERT_THRESHOLD)))
            c.execute("INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)", ("critical_threshold", str(DEFAULT_CRITICAL_THRESHOLD)))
            c.execute("INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)", ("auto_simulated_freeze", "1" if DEFAULT_AUTO_SIMULATED_FREEZE else "0"))
            c.execute("INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)", ("alert_dedupe_minutes", str(DEFAULT_ALERT_DEDUPE_MINUTES)))
            c.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
        else:
            if version < 2:
                for stmt in _SCHEMA_SQL.strip().split(";"):
                    sql = stmt.strip()
                    if sql and ("datasets" in sql or "account_feature_records" in sql or "idx_afr_" in sql):
                        c.execute(sql)
            if version < 3:
                for stmt in _SCHEMA_SQL.strip().split(";"):
                    sql = stmt.strip()
                    if sql and ("account_statuses" in sql or "freeze_recommendations" in sql or "idx_freeze_" in sql):
                        c.execute(sql)
            if version < 4:
                # Rebuild account_statuses with expanded CHECK allowing 'Simulated Frozen' and 'Confirmed Frozen'
                has_as = c.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='account_statuses'").fetchone()
                if has_as:
                    c.execute(
                        """CREATE TABLE account_statuses_v4 (
                            acc TEXT PRIMARY KEY,
                            status TEXT NOT NULL DEFAULT 'Normal' CHECK(status IN ('Normal', 'Flagged', 'Under Investigation', 'Freeze Recommended', 'Freeze Requested', 'Simulated Frozen', 'Confirmed Frozen', 'Frozen', 'Cleared')),
                            freeze_reason TEXT,
                            recommended_by TEXT,
                            approved_by TEXT,
                            simulated INTEGER NOT NULL DEFAULT 1,
                            updated_at TEXT NOT NULL
                        )"""
                    )
                    c.execute(
                        """INSERT INTO account_statuses_v4 (acc, status, freeze_reason, recommended_by, approved_by, simulated, updated_at)
                           SELECT acc, CASE WHEN status='Frozen' AND simulated=1 THEN 'Simulated Frozen' ELSE status END,
                                  freeze_reason, recommended_by, approved_by, simulated, updated_at
                           FROM account_statuses"""
                    )
                    c.execute("DROP TABLE account_statuses")
                    c.execute("ALTER TABLE account_statuses_v4 RENAME TO account_statuses")
                for stmt in _SCHEMA_SQL.strip().split(";"):
                    sql = stmt.strip()
                    if sql and ("analysis_sessions" in sql or "generated_reports" in sql or "idx_reports_" in sql):
                        c.execute(sql)
                c.execute("INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)", ("critical_threshold", str(DEFAULT_CRITICAL_THRESHOLD)))
                c.execute("INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)", ("auto_simulated_freeze", "1" if DEFAULT_AUTO_SIMULATED_FREEZE else "0"))
            c.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")

    def user_version(self) -> int:
        with self.conn() as c:
            return int(c.execute("PRAGMA user_version").fetchone()[0])

    def _write_audit(self, c: sqlite3.Connection, actor: str, action: str, entity: str, entity_id: Any, detail: dict[str, Any] | None = None) -> None:
        c.execute(
            "INSERT INTO audit_log (ts, actor, action, entity, entity_id, detail_json) VALUES (?, ?, ?, ?, ?, ?)",
            (utc_now_iso(), clean_text(actor or DEFAULT_ACTOR, 128) or DEFAULT_ACTOR, clean_text(action, 128), clean_text(entity, 128), clean_text(str(entity_id), 128), json.dumps(json_safe(detail or {}))),
        )

    def insert_transactions(self, rows: list[dict[str, Any]], source: str = "live", actor: str = DEFAULT_ACTOR) -> dict[str, Any]:
        """Insert transactions, ignoring duplicates, and return accepted/duplicate counts and rows."""
        now = utc_now_iso()
        accepted_rows: list[dict[str, Any]] = []
        duplicates = 0
        with self.conn() as c:
            for row in rows:
                ts, src, dst = clean_text(row["ts"], 64), clean_text(row["src"], 128), clean_text(row["dst"], 128)
                amt, fmt = float(row["amt"]), clean_text(row.get("fmt") or "Wire", 64)
                cur = c.execute(
                    "INSERT OR IGNORE INTO transactions (ts, src, dst, amt, fmt, source, dedupe_key, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (ts, src, dst, amt, fmt, source, make_dedupe_key(ts, src, dst, amt), now),
                )
                if cur.rowcount == 0:
                    duplicates += 1
                else:
                    accepted_rows.append({"tx_id": int(cur.lastrowid), "ts": ts, "src": src, "dst": dst, "amt": amt, "fmt": fmt, "source": source})
            if accepted_rows:
                self._write_audit(c, actor, "transactions_ingest", "transaction", str(accepted_rows[-1]["tx_id"]), {"count": len(accepted_rows), "duplicates": duplicates, "source": source})
        return {"accepted": len(accepted_rows), "duplicates": duplicates, "rows": accepted_rows}

    def drop_tx_secondary_indexes(self) -> None:
        """Temporarily drop non-unique transaction indexes during >25 MB bulk streaming."""
        with self.conn() as c:
            c.execute("DROP INDEX IF EXISTS idx_transactions_src")
            c.execute("DROP INDEX IF EXISTS idx_transactions_dst")
            c.execute("DROP INDEX IF EXISTS idx_transactions_ts")

    def ensure_tx_secondary_indexes(self) -> None:
        """Recreate secondary indexes on transactions after bulk streaming."""
        with self.conn() as c:
            c.execute("CREATE INDEX IF NOT EXISTS idx_transactions_src ON transactions(src)")
            c.execute("CREATE INDEX IF NOT EXISTS idx_transactions_dst ON transactions(dst)")
            c.execute("CREATE INDEX IF NOT EXISTS idx_transactions_ts ON transactions(ts)")

    def insert_transactions_tuples(
        self,
        tuples: list[tuple[str, str, str, float, str, str, str, str]],
        source: str = "upload",
        actor: str = DEFAULT_ACTOR,
    ) -> tuple[int, int]:
        """Bulk insert pre-validated transaction tuples with executemany inside one transaction."""
        if not tuples:
            return 0, 0
        tuples.sort(key=lambda r: r[6])
        with self.conn() as c:
            before = c.total_changes
            c.executemany(
                "INSERT OR IGNORE INTO transactions (ts, src, dst, amt, fmt, source, dedupe_key, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                tuples,
            )
            accepted = int(c.total_changes - before)
            duplicates = len(tuples) - accepted
            if accepted > 0:
                self._write_audit(c, actor, "transactions_bulk_ingest", "transaction", source, {"accepted": accepted, "duplicates": duplicates, "source": source})
            return accepted, duplicates

    def list_live_transactions(self, limit: int = MAX_WINDOW_ROWS) -> list[dict[str, Any]]:
        with self.conn() as c:
            rows = c.execute(
                "SELECT tx_id, ts, src, dst, amt, fmt, source, created_at FROM (SELECT tx_id, ts, src, dst, amt, fmt, source, created_at FROM transactions WHERE source IN ('live', 'upload') ORDER BY ts DESC, tx_id DESC LIMIT ?) ORDER BY ts ASC, tx_id ASC",
                (int(limit),),
            ).fetchall()
            return [dict(r) for r in rows]

    def upsert_accounts(self, accounts: list[dict[str, Any]], actor: str = DEFAULT_ACTOR) -> None:
        if not accounts:
            return
        now = utc_now_iso()
        with self.conn() as c:
            for item in accounts:
                c.execute(
                    """INSERT INTO accounts (acc, risk, band, rule_score, features_json, updated_at) VALUES (?, ?, ?, ?, ?, ?)
                       ON CONFLICT(acc) DO UPDATE SET risk=excluded.risk, band=excluded.band, rule_score=excluded.rule_score, features_json=excluded.features_json, updated_at=excluded.updated_at""",
                    (clean_text(item["acc"], 128), float(item["risk"]), clean_text(item["band"], 32), int(item["rule_score"]), json.dumps(json_safe(item.get("features", {}))), now),
                )
            self._write_audit(c, actor, "accounts_rescore", "account", clean_text(accounts[0]["acc"], 128), {"count": len(accounts)})

    def get_account(self, acc: str) -> dict[str, Any] | None:
        with self.conn() as c:
            row = c.execute("SELECT acc, risk, band, rule_score, features_json, updated_at FROM accounts WHERE acc = ?", (clean_text(acc, 128),)).fetchone()
            if row is None:
                return None
            out = dict(row)
            out["features"] = json.loads(out.pop("features_json") or "{}")
            return out

    def list_live_accounts(self) -> list[dict[str, Any]]:
        with self.conn() as c:
            rows = c.execute("SELECT acc, risk, band, rule_score, features_json, updated_at FROM accounts").fetchall()
            return [{**{k: r[k] for k in ("acc", "risk", "band", "rule_score", "updated_at")}, "features": json.loads(r["features_json"] or "{}")} for r in rows]

    def create_alert(self, ts: str, acc: str, risk: float, band: str, top_reason: str, tx_id: int | None, actor: str = "engine") -> dict[str, Any]:
        now = utc_now_iso()
        clean_acc, clean_reason = clean_text(acc, 128), clean_text(top_reason, 2000)
        with self.conn() as c:
            cur = c.execute(
                "INSERT INTO alerts (ts, acc, risk, band, top_reason, tx_id, status, created_at) VALUES (?, ?, ?, ?, ?, ?, 'new', ?)",
                (clean_text(ts, 64), clean_acc, float(risk), clean_text(band, 32), clean_reason, tx_id, now),
            )
            aid = int(cur.lastrowid)
            self._write_audit(c, actor, "alert_create", "alert", str(aid), {"acc": clean_acc, "risk": float(risk), "band": band})
            return {"id": aid, "ts": ts, "acc": clean_acc, "risk": float(risk), "band": band, "top_reason": clean_reason, "tx_id": tx_id, "status": "new", "created_at": now}

    def list_alerts(self, since_id: int = 0, status: str | None = None, limit: int = 1000) -> list[dict[str, Any]]:
        with self.conn() as c:
            clauses, params = ["id > ?"], [int(since_id)]
            if status:
                clauses.append("status = ?")
                params.append(clean_text(status, 32))
            params.append(int(limit))
            rows = c.execute(f"SELECT id, ts, acc, risk, band, top_reason, tx_id, status, created_at FROM alerts WHERE {' AND '.join(clauses)} ORDER BY id DESC LIMIT ?", params).fetchall()
            return [dict(r) for r in rows]

    def update_alert_status(self, alert_id: int, status: str, actor: str = DEFAULT_ACTOR) -> dict[str, Any] | None:
        clean_status = clean_text(status, 32)
        with self.conn() as c:
            if c.execute("UPDATE alerts SET status = ? WHERE id = ?", (clean_status, int(alert_id))).rowcount == 0:
                return None
            self._write_audit(c, actor, "alert_status", "alert", str(alert_id), {"status": clean_status})
            row = c.execute("SELECT id, ts, acc, risk, band, top_reason, tx_id, status, created_at FROM alerts WHERE id = ?", (int(alert_id),)).fetchone()
            return dict(row) if row else None

    def create_case(self, title: str, accounts: list[str], ring_key: str | None = None, priority: str = "medium", summary: str = "", assignee: str = "", actor: str = DEFAULT_ACTOR) -> dict[str, Any]:
        now = utc_now_iso()
        clean_title = clean_text(title, 300) or "Untitled Case"
        clean_ring = clean_text(ring_key, 128) if ring_key else None
        unique_accs = sorted({clean_text(a, 128) for a in accounts if clean_text(a, 128)})
        with self.conn() as c:
            cur = c.execute(
                "INSERT INTO cases (ring_key, title, status, priority, assignee, summary, created_at, updated_at) VALUES (?, ?, 'open', ?, ?, ?, ?, ?)",
                (clean_ring, clean_title, clean_text(priority, 32) or "medium", clean_text(assignee, 128), clean_text(summary, 2000), now, now),
            )
            cid = int(cur.lastrowid)
            for acc in unique_accs:
                c.execute("INSERT OR IGNORE INTO case_accounts (case_id, acc) VALUES (?, ?)", (cid, acc))
            self._write_audit(c, actor, "case_create", "case", str(cid), {"title": clean_title, "ring_key": clean_ring, "accounts_count": len(unique_accs)})
            return self.get_case(cid)  # type: ignore[return-value]

    def list_cases(self, status: str | None = None) -> list[dict[str, Any]]:
        with self.conn() as c:
            rows = (
                c.execute("SELECT * FROM cases WHERE status = ? ORDER BY id DESC", (clean_text(status, 64),)).fetchall()
                if status
                else c.execute("SELECT * FROM cases ORDER BY id DESC").fetchall()
            )
            out = []
            for r in rows:
                d = dict(r)
                d["accounts"] = [a["acc"] for a in c.execute("SELECT acc FROM case_accounts WHERE case_id = ? ORDER BY acc", (d["id"],)).fetchall()]
                out.append(d)
            return out

    def get_case(self, case_id: int) -> dict[str, Any] | None:
        with self.conn() as c:
            row = c.execute("SELECT * FROM cases WHERE id = ?", (int(case_id),)).fetchone()
            if row is None:
                return None
            out = dict(row)
            out["accounts"] = [a["acc"] for a in c.execute("SELECT acc FROM case_accounts WHERE case_id = ? ORDER BY acc", (int(case_id),)).fetchall()]
            out["notes"] = [dict(n) for n in c.execute("SELECT id, case_id, author, note, created_at FROM case_notes WHERE case_id = ? ORDER BY id ASC", (int(case_id),)).fetchall()]
            audits = c.execute("SELECT id, ts, actor, action, entity, entity_id, detail_json FROM audit_log WHERE entity = 'case' AND entity_id = ? ORDER BY id ASC", (str(case_id),)).fetchall()
            out["audit"] = [{**dict(a), "detail": json.loads(a["detail_json"] or "{}")} for a in audits]
            return out

    def update_case(self, case_id: int, status: str | None = None, priority: str | None = None, assignee: str | None = None, actor: str = DEFAULT_ACTOR) -> dict[str, Any] | None:
        updates, params, changes = [], [], {}
        for col, val, limit in (("status", status, 64), ("priority", priority, 32), ("assignee", assignee, 128)):
            if val is not None:
                cval = clean_text(val, limit)
                updates.append(f"{col} = ?")
                params.append(cval)
                changes[col] = cval
        if not updates:
            return self.get_case(case_id)
        updates.append("updated_at = ?")
        params.extend([utc_now_iso(), int(case_id)])
        with self.conn() as c:
            if c.execute(f"UPDATE cases SET {', '.join(updates)} WHERE id = ?", params).rowcount == 0:
                return None
            self._write_audit(c, actor, "case_update", "case", str(case_id), changes)
            return self.get_case(case_id)

    def add_case_note(self, case_id: int, note: str, actor: str = DEFAULT_ACTOR) -> dict[str, Any] | None:
        now = utc_now_iso()
        clean_note, clean_author = clean_text(note, 2000), clean_text(actor or DEFAULT_ACTOR, 128) or DEFAULT_ACTOR
        with self.conn() as c:
            if c.execute("SELECT 1 FROM cases WHERE id = ?", (int(case_id),)).fetchone() is None:
                return None
            cur = c.execute("INSERT INTO case_notes (case_id, author, note, created_at) VALUES (?, ?, ?, ?)", (int(case_id), clean_author, clean_note, now))
            c.execute("UPDATE cases SET updated_at = ? WHERE id = ?", (now, int(case_id)))
            nid = int(cur.lastrowid)
            self._write_audit(c, clean_author, "case_note", "case", str(case_id), {"note_id": nid})
            return {"id": nid, "case_id": int(case_id), "author": clean_author, "note": clean_note, "created_at": now}

    def delete_case(self, case_id: int, actor: str = DEFAULT_ACTOR) -> bool:
        with self.conn() as c:
            if c.execute("DELETE FROM cases WHERE id = ?", (int(case_id),)).rowcount == 0:
                return False
            self._write_audit(c, actor, "case_delete", "case", str(case_id), {})
            return True

    def get_settings(self) -> dict[str, Any]:
        with self.conn() as c:
            raw = {r["key"]: r["value"] for r in c.execute("SELECT key, value FROM settings").fetchall()}
            return {
                "alert_threshold": float(raw.get("alert_threshold", DEFAULT_ALERT_THRESHOLD)),
                "critical_threshold": float(raw.get("critical_threshold", DEFAULT_CRITICAL_THRESHOLD)),
                "auto_simulated_freeze": raw.get("auto_simulated_freeze", "0") in ("1", "true", "True"),
                "alert_dedupe_minutes": int(float(raw.get("alert_dedupe_minutes", DEFAULT_ALERT_DEDUPE_MINUTES))),
            }

    def update_settings(
        self,
        alert_threshold: float,
        alert_dedupe_minutes: int,
        actor: str = DEFAULT_ACTOR,
        critical_threshold: float | None = None,
        auto_simulated_freeze: bool | None = None,
    ) -> dict[str, Any]:
        with self.conn() as c:
            prev_rows = c.execute(
                "SELECT key, value FROM settings WHERE key IN ('alert_threshold', 'critical_threshold', 'auto_simulated_freeze', 'alert_dedupe_minutes')"
            ).fetchall()
            prev = {r["key"]: r["value"] for r in prev_rows}
            c.execute("INSERT INTO settings (key, value) VALUES ('alert_threshold', ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (str(float(alert_threshold)),))
            c.execute("INSERT INTO settings (key, value) VALUES ('alert_dedupe_minutes', ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (str(int(alert_dedupe_minutes)),))
            if critical_threshold is not None:
                c.execute("INSERT INTO settings (key, value) VALUES ('critical_threshold', ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (str(float(critical_threshold)),))
            if auto_simulated_freeze is not None:
                c.execute("INSERT INTO settings (key, value) VALUES ('auto_simulated_freeze', ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", ("1" if auto_simulated_freeze else "0",))
            crit_val = float(critical_threshold) if critical_threshold is not None else float(prev.get("critical_threshold", DEFAULT_CRITICAL_THRESHOLD))
            self._write_audit(
                c,
                actor,
                "settings_update",
                "settings",
                "global",
                {
                    "alert_threshold": float(alert_threshold),
                    "critical_threshold": crit_val,
                    "alert_dedupe_minutes": int(alert_dedupe_minutes),
                    "prev_status": f"threshold={prev.get('alert_threshold', 'default')}, crit={prev.get('critical_threshold', 'default')}",
                    "new_status": f"threshold={float(alert_threshold):.2f}, crit={crit_val:.2f}",
                    "result": "updated",
                },
            )
        return self.get_settings()

    def list_audit(self, limit: int = 100) -> list[dict[str, Any]]:
        with self.conn() as c:
            rows = c.execute("SELECT id, ts, actor, action, entity, entity_id, detail_json FROM audit_log ORDER BY id DESC LIMIT ?", (int(limit),)).fetchall()
            return [{**dict(r), "detail": json.loads(r["detail_json"] or "{}")} for r in rows]

    def record_model_run(self, source: str, metrics: dict[str, Any], meta: dict[str, Any], actor: str = "trainer") -> int:
        now = utc_now_iso()
        with self.conn() as c:
            cur = c.execute("INSERT INTO model_runs (trained_at, source, metrics_json, meta_json) VALUES (?, ?, ?, ?)", (clean_text(meta.get("trained_at", now), 64), clean_text(source, 64), json.dumps(json_safe(metrics)), json.dumps(json_safe(meta))))
            rid = int(cur.lastrowid)
            self._write_audit(c, actor, "model_run", "model_run", str(rid), {"source": source})
            return rid

    def reset_live_data(self, actor: str = DEFAULT_ACTOR) -> dict[str, int]:
        with self.conn() as c:
            tx_del = c.execute("DELETE FROM transactions WHERE source IN ('live', 'upload')").rowcount
            acc_del = c.execute("DELETE FROM accounts").rowcount
            alt_del = c.execute("DELETE FROM alerts").rowcount
            afr_del = c.execute("DELETE FROM account_feature_records").rowcount
            ds_del = c.execute("DELETE FROM datasets").rowcount
            self._write_audit(c, actor, "reset_live_data", "system", "live", {"deleted_tx": tx_del, "deleted_accounts": acc_del, "deleted_alerts": alt_del, "deleted_datasets": ds_del, "deleted_afr": afr_del})
            return {"deleted_tx": tx_del, "deleted_accounts": acc_del, "deleted_alerts": alt_del, "deleted_datasets": ds_del}

    def create_dataset(
        self,
        name: str,
        dataset_type: str,
        account_col: str | None,
        numeric_cols: list[str],
        categorical_cols: list[str],
        label_col: str | None,
        ml_status: str,
        actor: str = DEFAULT_ACTOR,
    ) -> int:
        now = utc_now_iso()
        with self.conn() as c:
            cur = c.execute(
                """INSERT INTO datasets (name, dataset_type, account_col, n_rows, n_accounts, n_features, numeric_cols_json, categorical_cols_json, label_col, ml_status, ml_summary_json, feature_stats_json, created_at)
                   VALUES (?, ?, ?, 0, 0, ?, ?, ?, ?, ?, '{}', '{}', ?)""",
                (clean_text(name, 200), clean_text(dataset_type, 32), clean_text(account_col, 128) if account_col else None, len(numeric_cols) + len(categorical_cols), json.dumps(numeric_cols), json.dumps(categorical_cols), clean_text(label_col, 128) if label_col else None, clean_text(ml_status, 128), now),
            )
            did = int(cur.lastrowid)
            self._write_audit(c, actor, "dataset_create", "dataset", str(did), {"name": name, "dataset_type": dataset_type})
            return did

    def finalize_dataset(
        self,
        dataset_id: int,
        n_rows: int,
        n_accounts: int,
        ml_status: str,
        ml_summary: dict[str, Any],
        feature_stats: dict[str, Any],
        actor: str = DEFAULT_ACTOR,
    ) -> None:
        with self.conn() as c:
            c.execute(
                "UPDATE datasets SET n_rows=?, n_accounts=?, ml_status=?, ml_summary_json=?, feature_stats_json=? WHERE id=?",
                (int(n_rows), int(n_accounts), clean_text(ml_status, 128), json.dumps(json_safe(ml_summary)), json.dumps(json_safe(feature_stats)), int(dataset_id)),
            )
            self._write_audit(c, actor, "dataset_finalize", "dataset", str(dataset_id), {"n_rows": int(n_rows), "n_accounts": int(n_accounts), "ml_status": ml_status})

    def drop_afr_secondary_indexes(self) -> None:
        with self.conn() as c:
            c.execute("DROP INDEX IF EXISTS idx_afr_dataset_risk")

    def ensure_afr_secondary_indexes(self) -> None:
        with self.conn() as c:
            c.execute("CREATE INDEX IF NOT EXISTS idx_afr_dataset_risk ON account_feature_records(dataset_id, risk_score DESC)")

    def insert_account_feature_tuples(self, tuples: list[tuple[int, str, str, str, int | None, float | None, float | None, str | None]]) -> tuple[int, int]:
        if not tuples:
            return 0, 0
        tuples.sort(key=lambda r: r[1])
        with self.conn() as c:
            before = c.total_changes
            c.executemany(
                "INSERT OR IGNORE INTO account_feature_records (dataset_id, acc, features_json, categorical_json, label, risk_score, outlier_score, band) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                tuples,
            )
            accepted = int(c.total_changes - before)
            return accepted, len(tuples) - accepted

    def update_account_feature_scores(self, dataset_id: int, updates: list[tuple[float | None, float | None, str | None, int, str]]) -> None:
        if not updates:
            return
        with self.conn() as c:
            c.executemany(
                "UPDATE account_feature_records SET risk_score=?, outlier_score=?, band=? WHERE dataset_id=? AND acc=?",
                updates,
            )

    def iter_account_feature_batches(self, dataset_id: int, batch_size: int = 50_000) -> Iterator[list[dict[str, Any]]]:
        last_id = 0
        while True:
            with self.conn() as c:
                rows = c.execute(
                    "SELECT id, acc, features_json, categorical_json, label FROM account_feature_records WHERE dataset_id=? AND id>? ORDER BY id ASC LIMIT ?",
                    (int(dataset_id), int(last_id), int(batch_size)),
                ).fetchall()
            if not rows:
                break
            last_id = int(rows[-1]["id"])
            yield [dict(r) for r in rows]

    def list_datasets(self) -> list[dict[str, Any]]:
        with self.conn() as c:
            rows = c.execute("SELECT * FROM datasets ORDER BY id DESC").fetchall()
            out = []
            for r in rows:
                d = dict(r)
                d["numeric_cols"] = json.loads(d.pop("numeric_cols_json") or "[]")
                d["categorical_cols"] = json.loads(d.pop("categorical_cols_json") or "[]")
                d["ml_summary"] = json.loads(d.pop("ml_summary_json") or "{}")
                d["feature_stats"] = json.loads(d.pop("feature_stats_json") or "{}")
                out.append(d)
            return out

    def get_dataset(self, dataset_id: int, search: str = "", limit: int = 100, offset: int = 0) -> dict[str, Any] | None:
        with self.conn() as c:
            row = c.execute("SELECT * FROM datasets WHERE id=?", (int(dataset_id),)).fetchone()
            if row is None:
                return None
            d = dict(row)
            d["numeric_cols"] = json.loads(d.pop("numeric_cols_json") or "[]")
            d["categorical_cols"] = json.loads(d.pop("categorical_cols_json") or "[]")
            d["ml_summary"] = json.loads(d.pop("ml_summary_json") or "{}")
            d["feature_stats"] = json.loads(d.pop("feature_stats_json") or "{}")
            clauses = ["dataset_id = ?"]
            params: list[Any] = [int(dataset_id)]
            if search.strip():
                clauses.append("acc LIKE ?")
                params.append(f"%{clean_text(search, 64)}%")
            params.extend([int(limit), int(offset)])
            recs = c.execute(
                f"SELECT acc, features_json, categorical_json, label, risk_score, outlier_score, band FROM account_feature_records WHERE {' AND '.join(clauses)} ORDER BY COALESCE(risk_score, outlier_score, 0) DESC, id ASC LIMIT ? OFFSET ?",
                params,
            ).fetchall()
            d["records"] = [
                {
                    "acc": r["acc"],
                    "features": json.loads(r["features_json"] or "{}"),
                    "categorical": json.loads(r["categorical_json"] or "{}"),
                    "label": r["label"],
                    "risk_score": r["risk_score"],
                    "outlier_score": r["outlier_score"],
                    "band": r["band"],
                }
                for r in recs
            ]
            return d

    def get_account_status(self, acc: str) -> dict[str, Any]:
        with self.conn() as c:
            row = c.execute("SELECT * FROM account_statuses WHERE acc = ?", (clean_text(acc, 128),)).fetchone()
            if row is None:
                return {"acc": acc, "status": "Normal", "freeze_reason": "", "recommended_by": "", "approved_by": "", "simulated": True, "updated_at": ""}
            d = dict(row)
            d["simulated"] = bool(d.get("simulated", 1))
            return d

    def list_account_statuses(self) -> dict[str, dict[str, Any]]:
        with self.conn() as c:
            rows = c.execute("SELECT * FROM account_statuses").fetchall()
            return {r["acc"]: {**dict(r), "simulated": bool(r["simulated"])} for r in rows}

    def set_account_status(
        self,
        acc: str,
        status: str,
        freeze_reason: str = "",
        actor: str = DEFAULT_ACTOR,
        approved_by: str = "",
        simulated: bool = True,
        action_name: str = "account_status_update",
    ) -> dict[str, Any]:
        now = utc_now_iso()
        c_acc = clean_text(acc, 128)
        c_status = clean_text(status, 64)
        c_reason = clean_text(freeze_reason, 1000)
        c_actor = clean_text(actor or DEFAULT_ACTOR, 128) or DEFAULT_ACTOR
        c_app = clean_text(approved_by, 128)
        with self.conn() as c:
            prev_row = c.execute("SELECT status FROM account_statuses WHERE acc = ?", (c_acc,)).fetchone()
            prev_status = prev_row["status"] if prev_row else "Normal"
            c.execute(
                """INSERT INTO account_statuses (acc, status, freeze_reason, recommended_by, approved_by, simulated, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(acc) DO UPDATE SET status=excluded.status, freeze_reason=excluded.freeze_reason,
                     recommended_by=COALESCE(NULLIF(excluded.recommended_by,''), account_statuses.recommended_by),
                     approved_by=COALESCE(NULLIF(excluded.approved_by,''), account_statuses.approved_by),
                     simulated=excluded.simulated, updated_at=excluded.updated_at""",
                (c_acc, c_status, c_reason, c_actor, c_app, 1 if simulated else 0, now),
            )
            self._write_audit(c, c_actor, action_name, "account", c_acc, {"prev_status": prev_status, "new_status": c_status, "reason": c_reason, "simulated": simulated, "result": "recorded"})
        return self.get_account_status(c_acc)

    def create_freeze_recommendation(
        self,
        acc: str,
        ring_id: int | None,
        risk_score: float,
        evidence: dict[str, Any],
        reason: str,
        actor: str = DEFAULT_ACTOR,
    ) -> dict[str, Any]:
        now = utc_now_iso()
        c_acc = clean_text(acc, 128)
        c_reason = clean_text(reason, 1000)
        c_actor = clean_text(actor or DEFAULT_ACTOR, 128) or DEFAULT_ACTOR
        with self.conn() as c:
            prev_row = c.execute("SELECT status FROM account_statuses WHERE acc = ?", (c_acc,)).fetchone()
            prev_status = prev_row["status"] if prev_row else "Flagged"
            cur = c.execute(
                """INSERT INTO freeze_recommendations (acc, ring_id, risk_score, evidence_json, reason, status, actor, approved_by, created_at, updated_at)
                   VALUES (?, ?, ?, ?, ?, 'recommended', ?, '', ?, ?)""",
                (c_acc, ring_id, float(risk_score), json.dumps(json_safe(evidence)), c_reason, c_actor, now, now),
            )
            rid = int(cur.lastrowid)
            c.execute(
                """INSERT INTO account_statuses (acc, status, freeze_reason, recommended_by, approved_by, simulated, updated_at)
                   VALUES (?, 'Freeze Recommended', ?, ?, '', 1, ?)
                   ON CONFLICT(acc) DO UPDATE SET status='Freeze Recommended', freeze_reason=excluded.freeze_reason, recommended_by=excluded.recommended_by, simulated=1, updated_at=excluded.updated_at""",
                (c_acc, c_reason, c_actor, now),
            )
            self._write_audit(c, c_actor, "freeze_recommend", "account", c_acc, {"recommendation_id": rid, "ring_id": ring_id, "prev_status": prev_status, "new_status": "Freeze Recommended", "reason": c_reason, "simulated": True, "result": "pending_approval"})
            row = c.execute("SELECT * FROM freeze_recommendations WHERE id = ?", (rid,)).fetchone()
            return {**dict(row), "evidence": json.loads(row["evidence_json"] or "{}"), "model_risk": row["risk_score"], "rationale": row["reason"], "requested_by": row["actor"]}

    def list_freeze_recommendations(self, status: str | None = None, acc: str | None = None, limit: int = 100) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if status:
            clauses.append("status = ?")
            params.append(clean_text(status, 64))
        if acc:
            clauses.append("acc = ?")
            params.append(clean_text(acc, 128))
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = f"SELECT * FROM freeze_recommendations {where} ORDER BY id DESC LIMIT ?"
        params.append(int(limit))
        with self.conn() as c:
            rows = c.execute(sql, tuple(params)).fetchall()
            return [{**dict(r), "evidence": json.loads(r["evidence_json"] or "{}"), "model_risk": r["risk_score"], "rationale": r["reason"], "requested_by": r["actor"]} for r in rows]

    def update_freeze_recommendation(self, rec_id: int, action_status: str, actor: str = DEFAULT_ACTOR) -> dict[str, Any] | None:
        now = utc_now_iso()
        c_actor = clean_text(actor or DEFAULT_ACTOR, 128) or DEFAULT_ACTOR
        c_stat = clean_text(action_status, 64)
        acc_status_map = {
            "approved": "Freeze Requested",
            "simulated_frozen": "Simulated Frozen",
            "external_requested": "Freeze Requested",
            "rejected": "Under Investigation",
        }
        audit_action_map = {
            "approved": "freeze_approve",
            "simulated_frozen": "freeze_simulate",
        }
        next_acc_status = acc_status_map.get(c_stat, "Freeze Recommended")
        audit_action = audit_action_map.get(c_stat, f"freeze_{c_stat}")
        with self.conn() as c:
            row = c.execute("SELECT * FROM freeze_recommendations WHERE id = ?", (int(rec_id),)).fetchone()
            if row is None:
                return None
            acc = row["acc"]
            prev_row = c.execute("SELECT status FROM account_statuses WHERE acc = ?", (acc,)).fetchone()
            prev_status = prev_row["status"] if prev_row else "Freeze Recommended"
            c.execute(
                "UPDATE freeze_recommendations SET status=?, approved_by=?, updated_at=? WHERE id=?",
                (c_stat, c_actor, now, int(rec_id)),
            )
            c.execute(
                """INSERT INTO account_statuses (acc, status, freeze_reason, recommended_by, approved_by, simulated, updated_at)
                   VALUES (?, ?, ?, ?, ?, 1, ?)
                   ON CONFLICT(acc) DO UPDATE SET status=excluded.status, approved_by=excluded.approved_by, simulated=1, updated_at=excluded.updated_at""",
                (acc, next_acc_status, row["reason"] or "", row["actor"] or c_actor, c_actor, now),
            )
            self._write_audit(c, c_actor, audit_action, "account", acc, {"recommendation_id": int(rec_id), "prev_status": prev_status, "new_status": next_acc_status, "simulated": True, "result": c_stat})
            updated = c.execute("SELECT * FROM freeze_recommendations WHERE id = ?", (int(rec_id),)).fetchone()
            return {**dict(updated), "evidence": json.loads(updated["evidence_json"] or "{}"), "model_risk": updated["risk_score"], "rationale": updated["reason"], "requested_by": updated["actor"]}

    def log_report_export(self, entity: str, entity_id: str, fmt: str, actor: str = DEFAULT_ACTOR) -> None:
        with self.conn() as c:
            self._write_audit(c, actor, "report_downloaded", entity, str(entity_id), {"format": fmt, "prev_status": "stored", "new_status": f"downloaded_{fmt}", "result": "downloaded"})

    def log_activity(
        self,
        action: str,
        entity: str,
        entity_id: str,
        actor: str = DEFAULT_ACTOR,
        prev_status: str = "",
        new_status: str = "",
        result: str = "completed",
        extra: dict[str, Any] | None = None,
    ) -> None:
        detail = {"prev_status": prev_status, "new_status": new_status, "result": result, **(extra or {})}
        with self.conn() as c:
            self._write_audit(c, actor, action, entity, str(entity_id), detail)

    def save_analysis_session(self, session_data: dict[str, Any], actor: str = DEFAULT_ACTOR) -> dict[str, Any]:
        now = utc_now_iso()
        sid = clean_text(str(session_data.get("id") or session_data["session_id"]), 64)
        atype = clean_text(str(session_data.get("analysis_type", "DATA_ANALYSIS")), 32)
        with self.conn() as c:
            c.execute(
                """INSERT INTO analysis_sessions (id, analysis_type, dataset_name, accounts_checked, suspicious_count, non_suspicious_count, rings_count, total_suspicious_amt, summary_text, payload_json, actor, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(id) DO UPDATE SET accounts_checked=excluded.accounts_checked, suspicious_count=excluded.suspicious_count,
                     non_suspicious_count=excluded.non_suspicious_count, rings_count=excluded.rings_count,
                     total_suspicious_amt=excluded.total_suspicious_amt, summary_text=excluded.summary_text, payload_json=excluded.payload_json""",
                (
                    sid,
                    atype,
                    clean_text(str(session_data.get("dataset_name", "")), 200),
                    int(session_data.get("accounts_checked", 0)),
                    int(session_data.get("suspicious_count", 0)),
                    int(session_data.get("non_suspicious_count", 0)),
                    int(session_data.get("rings_count", 0)),
                    float(session_data.get("total_suspicious_amt", 0.0)),
                    str(session_data.get("summary_text", "")),
                    json.dumps(json_safe(session_data)),
                    clean_text(actor or DEFAULT_ACTOR, 128) or DEFAULT_ACTOR,
                    now,
                ),
            )
            self._write_audit(c, actor, "dataset_analysis_completed" if atype == "DATA_ANALYSIS" else "live_analysis_snapshot", "analysis_session", sid, {"accounts_checked": int(session_data.get("accounts_checked", 0)), "suspicious": int(session_data.get("suspicious_count", 0)), "rings": int(session_data.get("rings_count", 0)), "prev_status": "processing", "new_status": "completed", "result": "ok"})
        return self.get_analysis_session(sid) or session_data

    def get_analysis_session(self, session_id: str) -> dict[str, Any] | None:
        with self.conn() as c:
            row = c.execute("SELECT * FROM analysis_sessions WHERE id = ?", (clean_text(session_id, 64),)).fetchone()
            if row is None:
                return None
            out = dict(row)
            payload = json.loads(out.pop("payload_json") or "{}")
            return {**payload, **out}

    def list_analysis_sessions(self, analysis_type: str | None = None, limit: int = 30) -> list[dict[str, Any]]:
        with self.conn() as c:
            if analysis_type:
                rows = c.execute("SELECT id, analysis_type, dataset_name, accounts_checked, suspicious_count, non_suspicious_count, rings_count, total_suspicious_amt, actor, created_at FROM analysis_sessions WHERE analysis_type = ? ORDER BY created_at DESC LIMIT ?", (clean_text(analysis_type, 32), int(limit))).fetchall()
            else:
                rows = c.execute("SELECT id, analysis_type, dataset_name, accounts_checked, suspicious_count, non_suspicious_count, rings_count, total_suspicious_amt, actor, created_at FROM analysis_sessions ORDER BY created_at DESC LIMIT ?", (int(limit),)).fetchall()
            return [dict(r) for r in rows]

    def next_report_seq(self) -> int:
        with self.conn() as c:
            row = c.execute("SELECT COALESCE(MAX(id), 0) AS m FROM generated_reports").fetchone()
            return int(row["m"]) + 1

    def create_generated_report(self, meta: dict[str, Any], actor: str = DEFAULT_ACTOR) -> dict[str, Any]:
        now = utc_now_iso()
        c_actor = clean_text(actor or DEFAULT_ACTOR, 128) or DEFAULT_ACTOR
        with self.conn() as c:
            cur = c.execute(
                """INSERT INTO generated_reports (report_code, session_id, analysis_type, ring_id, actor, accounts_checked, suspicious_count, non_suspicious_count, rings_count, total_suspicious_amt, status, dir_path, pdf_path, json_path, csv_path, png_path, summary_text, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    clean_text(str(meta["report_code"]), 64),
                    clean_text(str(meta.get("session_id") or ""), 64),
                    clean_text(str(meta["analysis_type"]), 32),
                    int(meta["ring_id"]) if meta.get("ring_id") else None,
                    c_actor,
                    int(meta.get("accounts_checked", 0)),
                    int(meta.get("suspicious_count", 0)),
                    int(meta.get("non_suspicious_count", 0)),
                    int(meta.get("rings_count", 0)),
                    float(meta.get("total_suspicious_amt", 0.0)),
                    clean_text(str(meta.get("status", "finalized")), 64),
                    str(meta.get("dir_path", "")),
                    str(meta.get("pdf_path", "")),
                    str(meta.get("json_path", "")),
                    str(meta.get("csv_path", "")),
                    str(meta.get("png_path", "")),
                    str(meta.get("summary_text", "")),
                    now,
                ),
            )
            rid = int(cur.lastrowid)
            self._write_audit(c, c_actor, "report_generated", "report", str(meta["report_code"]), {"analysis_type": meta["analysis_type"], "suspicious_count": int(meta.get("suspicious_count", 0)), "rings_count": int(meta.get("rings_count", 0)), "prev_status": "none", "new_status": "finalized", "result": "persisted"})
            row = c.execute("SELECT * FROM generated_reports WHERE id = ?", (rid,)).fetchone()
            return dict(row)

    def list_generated_reports(self, analysis_type: str | None = None, search: str = "", limit: int = 100) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if analysis_type:
            clauses.append("analysis_type = ?")
            params.append(clean_text(analysis_type, 32))
        if search:
            q = f"%{clean_text(search, 64)}%"
            clauses.append("(report_code LIKE ? OR actor LIKE ? OR summary_text LIKE ?)")
            params.extend([q, q, q])
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = f"SELECT * FROM generated_reports {where} ORDER BY id DESC LIMIT ?"
        params.append(int(limit))
        with self.conn() as c:
            rows = c.execute(sql, tuple(params)).fetchall()
            return [dict(r) for r in rows]

    def get_generated_report(self, report_ref: str | int) -> dict[str, Any] | None:
        with self.conn() as c:
            if str(report_ref).isdigit():
                row = c.execute("SELECT * FROM generated_reports WHERE id = ?", (int(report_ref),)).fetchone()
            else:
                row = c.execute("SELECT * FROM generated_reports WHERE report_code = ?", (clean_text(str(report_ref), 64),)).fetchone()
            return dict(row) if row else None

    def stats(self) -> dict[str, Any]:
        with self.conn() as c:
            uv = int(c.execute("PRAGMA user_version").fetchone()[0])
            tables = ["transactions", "accounts", "alerts", "cases", "case_notes", "audit_log", "model_runs", "datasets", "account_feature_records", "account_statuses", "freeze_recommendations", "analysis_sessions", "generated_reports"]
            counts = {t: int(c.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]) for t in tables}
            live_tx = int(c.execute("SELECT COUNT(*) FROM transactions WHERE source IN ('live', 'upload')").fetchone()[0])
        return {"path": str(self.path), "size_bytes": self.path.stat().st_size if self.path.exists() else 0, "user_version": uv, "live_transactions": live_tx, "counts": counts}
