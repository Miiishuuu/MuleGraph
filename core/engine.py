"""Thread-safe in-memory scoring engine, ring cache, alert deduplicator, and replay controller."""

from __future__ import annotations

import json
import threading
import time
from collections import deque
from pathlib import Path
from typing import Any, Callable

import numpy as np
import pandas as pd
import xgboost as xgb

from core.config import (
    ARTIFACTS_DIR, DB_PATH, DEFAULT_ACTOR, DEFAULT_K, DEFAULT_MIN_RING_SIZE,
    FEATURE_NAMES, MAX_ALERTS_MEMORY, MAX_BATCH_SIZE, MAX_WINDOW_ROWS, RISK_MEDIUM_THRESHOLD, risk_band,
)
from core.data import normalize_ts_series
from core.db import Database, make_dedupe_key, utc_now_iso
from core.explain import explain_account
from core.features import compute_features
from core.rings import build_rings
from core.rules import detect_motifs
from core.security import clean_text, json_safe


class BatchTooLargeError(ValueError):
    """Raised when an ingested batch exceeds MAX_BATCH_SIZE."""


class Engine:
    """Stateful detection engine managing sliding window, live scoring, rings, alerts, and replay."""

    def __init__(self, artifacts_dir: str | Path = ARTIFACTS_DIR, db_path: str | Path = DB_PATH) -> None:
        self.artifacts_dir = Path(artifacts_dir)
        self.db_path = Path(db_path)
        self.db = Database(self.db_path)
        self._lock = threading.RLock()
        self.meta: dict[str, Any] = {}
        self.window_seconds: int = 86400
        self._xgb: xgb.XGBClassifier | None = None
        self._booster: xgb.Booster | None = None
        self._batch_scores: pd.DataFrame = pd.DataFrame()
        self._base_edges: pd.DataFrame = pd.DataFrame()
        self._window_df: pd.DataFrame = pd.DataFrame()
        self._live_accounts: dict[str, dict[str, Any]] = {}
        self._last_alert_ts: dict[str, pd.Timestamp] = {}
        self._alerts: deque[dict[str, Any]] = deque(maxlen=MAX_ALERTS_MEMORY)
        self._batch_rule_hits: dict[str, list[dict[str, Any]]] = {}
        self._version = 0
        self._merged_cache: tuple[int, pd.DataFrame] | None = None
        self._rings_cache: dict[tuple[int, int, int], list[dict[str, Any]]] = {}
        self._batch_risk_map: dict[str, float] = {}
        self._overview_cache: dict[tuple[int, int, float], dict[str, Any]] = {}
        self._ring_report_cache: dict[tuple[int, int, int, int, float], dict[str, Any]] = {}
        self._account_deep_cache: dict[tuple[int, str, float], dict[str, Any]] = {}
        self._live_analysis_cache: tuple[tuple[int, float, float, bool], dict[str, Any]] | None = None
        self._on_alert: Callable[[dict[str, Any]], None] | None = None
        self._on_tx: Callable[[list[dict[str, Any]]], None] | None = None
        self._replay_lock = threading.Lock()
        self._replay_thread: threading.Thread | None = None
        self._replay_stop = threading.Event()
        self._replay_pause = threading.Event()
        self._replay_pause.set()
        self._replay_state, self._replay_speed, self._replay_idx, self._replay_total, self._replay_alerts = "idle", 10, 0, 0, 0
        self._replay_mem_alert_id, self._replay_mem_tx_id = -1, -1

    def set_alert_callback(self, callback: Callable[[dict[str, Any]], None] | None) -> None:
        self._on_alert = callback

    def set_tx_callback(self, callback: Callable[[list[dict[str, Any]]], None] | None) -> None:
        self._on_tx = callback

    def load(self) -> None:
        """Load trained artifacts, initialize SQLite schema, and warm-start the sliding window."""
        for req in ("meta.json", "xgb.json", "scores.parquet", "edges.parquet"):
            if not (self.artifacts_dir / req).exists():
                raise FileNotFoundError(f"Missing artifact {self.artifacts_dir / req}. Run 'python train.py' or 'python run.py' first.")
        with self._lock:
            self.meta = json.loads((self.artifacts_dir / "meta.json").read_text(encoding="utf-8"))
            self.window_seconds = max(int(self.meta.get("window_seconds", 86400)), 3600)
            model = xgb.XGBClassifier()
            model.load_model(str(self.artifacts_dir / "xgb.json"))
            self._xgb, self._booster = model, model.get_booster()
            scores_df = pd.read_parquet(self.artifacts_dir / "scores.parquet")
            scores_df["acc"] = scores_df["acc"].astype(str)
            self._batch_scores = scores_df.set_index("acc")
            self._batch_risk_map = dict(zip(self._batch_scores.index.astype(str), self._batch_scores["risk"].astype(float)))
            edges_df = pd.read_parquet(self.artifacts_dir / "edges.parquet")
            edges_df["ts"] = normalize_ts_series(edges_df["ts"])
            edges_df["src"], edges_df["dst"] = edges_df["src"].astype(str), edges_df["dst"].astype(str)
            edges_df["amt"], edges_df["fmt"], edges_df["source"] = edges_df["amt"].astype(np.float64), edges_df["fmt"].fillna("Wire").astype(str), "batch"
            self._base_edges = edges_df.sort_values("ts", kind="mergesort").reset_index(drop=True)
            self.db.init_schema()
            self._warm_start_from_db()

    def _warm_start_from_db(self) -> None:
        live_rows = self.db.list_live_transactions()
        cols = ["tx_id", "ts", "src", "dst", "amt", "fmt", "label", "source"]
        if live_rows:
            live_df = pd.DataFrame(live_rows)
            live_df["ts"] = normalize_ts_series(live_df["ts"])
            live_df["src"], live_df["dst"] = live_df["src"].astype(str), live_df["dst"].astype(str)
            live_df["amt"], live_df["fmt"], live_df["label"] = live_df["amt"].astype(np.float64), live_df["fmt"].fillna("Wire").astype(str), 0
            combined = pd.concat([self._base_edges[cols], live_df[cols]], ignore_index=True)
        else:
            combined = self._base_edges[cols].copy()
        combined = combined.sort_values("ts", kind="mergesort").reset_index(drop=True)
        if not combined.empty:
            w_start = combined["ts"].max() - pd.Timedelta(seconds=self.window_seconds)
            combined = combined.loc[combined["ts"] >= w_start].reset_index(drop=True)
        self._window_df = combined
        self._live_accounts = {r["acc"]: r for r in self.db.list_live_accounts()}
        self._alerts.clear()
        self._last_alert_ts.clear()
        for al in reversed(self.db.list_alerts(limit=MAX_ALERTS_MEMORY)):
            self._alerts.append(al)
            ts_val = pd.to_datetime(al.get("ts"), utc=True, errors="coerce")
            if pd.notna(ts_val):
                self._last_alert_ts[al["acc"]] = ts_val
        if not self._base_edges.empty and not self._batch_rule_hits:
            self._batch_rule_hits = detect_motifs(self._base_edges, candidates=set(self._batch_scores.head(300).index.astype(str)))
        self._invalidate_read_caches()

    def _invalidate_read_caches(self) -> None:
        with self._lock:
            self._version += 1
            self._merged_cache = None
            self._rings_cache.clear()
            self._overview_cache.clear()
            self._ring_report_cache.clear()
            self._account_deep_cache.clear()
            self._live_analysis_cache = None

    def invalidate_read_caches(self) -> None:
        self._invalidate_read_caches()

    def close(self) -> None:
        self._stop_replay_thread()
        self.db.close()

    def _get_merged_scores(self) -> pd.DataFrame:
        with self._lock:
            if self._merged_cache is not None and self._merged_cache[0] == self._version:
                return self._merged_cache[1]
            df = self._batch_scores.copy()
            if self._live_accounts:
                recs = []
                for acc, item in self._live_accounts.items():
                    feats = item.get("features", {})
                    rec = {col: float(feats.get(col, 0.0)) for col in FEATURE_NAMES}
                    rec.update({"acc": acc, "risk_xgb": float(item["risk"]), "risk_sage": np.nan, "risk": float(item["risk"]), "y": float(df.loc[acc, "y"]) if acc in df.index and "y" in df.columns else np.nan})
                    recs.append(rec)
                live_df = pd.DataFrame(recs).set_index("acc")
                ex = live_df.index.intersection(df.index)
                if len(ex) > 0:
                    df.loc[ex, FEATURE_NAMES + ["risk_xgb", "risk"]] = live_df.loc[ex, FEATURE_NAMES + ["risk_xgb", "risk"]]
                nw = live_df.index.difference(df.index)
                if len(nw) > 0:
                    df = pd.concat([df, live_df.loc[nw]], axis=0)
            self._merged_cache = (self._version, df)
            return df

    def _apply_active_df_and_score(
        self,
        active_df: pd.DataFrame,
        w_start: pd.Timestamp,
        persist: bool,
        actor: str,
        max_score_accounts: int | None = None,
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        """Slide window (bounded to MAX_WINDOW_ROWS), rescore touched accounts, and emit alerts."""
        new_alerts: list[dict[str, Any]] = []
        callbacks: list[dict[str, Any]] = []
        if active_df.empty:
            return new_alerts, callbacks

        if len(active_df) >= MAX_WINDOW_ROWS:
            merged_w = active_df.tail(MAX_WINDOW_ROWS).copy()
        elif self._window_df.empty:
            merged_w = active_df.copy()
        else:
            keep_old = max(0, MAX_WINDOW_ROWS - len(active_df))
            base = self._window_df.tail(keep_old) if len(self._window_df) > keep_old else self._window_df
            merged_w = pd.concat([base, active_df], ignore_index=True)
        merged_w = merged_w.loc[merged_w["ts"] >= w_start]
        if not merged_w["ts"].is_monotonic_increasing:
            merged_w = merged_w.sort_values("ts", kind="mergesort")
        self._window_df = merged_w.reset_index(drop=True)

        if max_score_accounts is not None:
            vc = pd.concat([active_df["src"], active_df["dst"]], ignore_index=True).value_counts()
            touched = sorted(vc.head(int(max_score_accounts)).index.astype(str))
        else:
            touched = sorted(set(active_df["src"].astype(str)).union(set(active_df["dst"].astype(str))))
        if not touched:
            return new_alerts, callbacks

        touched_set = set(touched)
        sub_df = self._window_df.loc[self._window_df["src"].isin(touched_set) | self._window_df["dst"].isin(touched_set)]
        feats = compute_features(sub_df)
        for acc in touched:
            if acc not in feats.index:
                feats.loc[acc] = 0.0
        feats_t = feats.loc[touched, FEATURE_NAMES].astype(np.float32)
        probs = self._xgb.predict_proba(feats_t)[:, 1]  # type: ignore[union-attr]
        hits_map = detect_motifs(sub_df, candidates=touched_set)
        settings = self.db.get_settings()
        threshold = float(settings["alert_threshold"])
        critical_threshold = float(settings.get("critical_threshold", 0.90))
        auto_sim_freeze = bool(settings.get("auto_simulated_freeze", False))
        dedupe_td = pd.Timedelta(minutes=int(settings["alert_dedupe_minutes"]))

        latest_tx: dict[str, tuple[pd.Timestamp, int]] = {}
        tx_sub = active_df.loc[active_df["src"].isin(touched_set) | active_df["dst"].isin(touched_set)]
        for row in tx_sub.itertuples(index=False):
            t_ts, t_id = pd.Timestamp(row.ts), int(row.tx_id)
            for ep in (str(row.src), str(row.dst)):
                if ep in touched_set and (ep not in latest_tx or t_ts >= latest_tx[ep][0]):
                    latest_tx[ep] = (t_ts, t_id)

        upserts: list[dict[str, Any]] = []
        for idx, acc in enumerate(touched):
            prev_risk, new_risk = self._current_risk(acc), float(probs[idx])
            band = risk_band(new_risk)
            fdict = {col: float(feats_t.iloc[idx][col]) for col in FEATURE_NAMES}
            rec = {"acc": acc, "risk": new_risk, "band": band, "rule_score": int(round(fdict["rule_score"])), "features": fdict}
            self._live_accounts[acc] = rec
            upserts.append(rec)
            if acc in hits_map:
                self._batch_rule_hits[acc] = hits_map[acc]
            if new_risk >= threshold and prev_risk < threshold and acc in latest_tx:
                ev_ts, ev_tx_id = latest_tx[acc]
                last_al = self._last_alert_ts.get(acc)
                if last_al is None or abs(ev_ts - last_al) >= dedupe_td:
                    top_reason = str(hits_map[acc][0]["detail"]) if hits_map.get(acc) else "Flagged by XGBoost model on live transaction pattern"
                    hits_for_acc = hits_map.get(acc, [])
                    rule_names = {str(h.get("rule", "")) for h in hits_for_acc}
                    if "R5_cycle" in rule_names:
                        det_type = "Suspicious Transaction Cycle"
                    elif "R1_fan_in" in rule_names and "R2_fan_out" in rule_names:
                        det_type = "High-Risk Bridge Account"
                    elif "R1_fan_in" in rule_names:
                        det_type = "Suspicious Fan-In Pattern"
                    elif "R2_fan_out" in rule_names:
                        det_type = "Suspicious Fan-Out Pattern"
                    elif "R3_pass_through" in rule_names:
                        det_type = "Rapid Pass-Through Activity"
                    else:
                        det_type = "Potential Mule Account Detected"
                    prio = "CRITICAL" if new_risk >= critical_threshold else ("HIGH" if new_risk >= 0.8 else ("MEDIUM" if new_risk >= 0.5 else "LOW"))
                    acc_sub = sub_df.loc[(sub_df["src"] == acc) | (sub_df["dst"] == acc)]
                    amt_involved = float(acc_sub["amt"].sum()) if not acc_sub.empty else 0.0
                    linked_cnt = int(round(fdict.get("n_senders", 0.0) + fdict.get("n_receivers", 0.0)))
                    ts_str = ev_ts.strftime("%Y-%m-%dT%H:%M:%SZ")
                    freeze_stat = "Flagged"
                    if persist:
                        alert_obj = self.db.create_alert(ts_str, acc, new_risk, band, top_reason, ev_tx_id)
                        self.db.log_activity("account_detected", "account", acc, actor=actor, prev_status="Normal", new_status="Flagged", result=prio, extra={"risk": round(new_risk, 4), "tx_id": ev_tx_id})
                        if new_risk >= critical_threshold:
                            existing_rec = self.db.list_freeze_recommendations(acc=acc, limit=1)
                            if not existing_rec:
                                rec_row = self.db.create_freeze_recommendation(
                                    acc=acc,
                                    ring_id=None,
                                    risk_score=new_risk,
                                    evidence={"top_reason": top_reason, "tx_id": ev_tx_id},
                                    reason=f"Urgent review required: risk {new_risk*100:.1f}% crossed critical threshold {critical_threshold*100:.0f}%",
                                    actor=actor,
                                )
                                freeze_stat = "Freeze Recommended"
                                if auto_sim_freeze:
                                    self.db.update_freeze_recommendation(rec_row["id"], action_status="simulated_frozen", actor=actor)
                                    freeze_stat = "Simulated Frozen"
                            else:
                                freeze_stat = existing_rec[0]["status"]
                    else:
                        alert_obj = {"id": self._replay_mem_alert_id, "ts": ts_str, "acc": acc, "risk": new_risk, "band": band, "top_reason": top_reason, "tx_id": ev_tx_id, "status": "new", "created_at": ts_str}
                        self._replay_mem_alert_id -= 1
                        self._replay_alerts += 1
                    alert_obj["priority"] = prio
                    alert_obj["urgent_review"] = bool(new_risk >= critical_threshold)
                    alert_obj["freeze_status"] = freeze_stat
                    alert_obj["detection_type"] = det_type
                    alert_obj["linked_accounts"] = linked_cnt
                    alert_obj["amount_involved"] = round(amt_involved, 2)
                    self._last_alert_ts[acc] = ev_ts
                    self._alerts.append(alert_obj)
                    new_alerts.append(alert_obj)
                    callbacks.append(alert_obj)
        if persist and upserts:
            self.db.upsert_accounts(upserts, actor=actor)
        self._invalidate_read_caches()
        return new_alerts, callbacks

    def ingest(self, batch: list[dict[str, Any]], source: str = "live", actor: str = DEFAULT_ACTOR, persist: bool = True) -> dict[str, Any]:
        """Validate, persist, slide window, rescore touched accounts, and emit deduplicated alerts."""
        if len(batch) > MAX_BATCH_SIZE:
            raise BatchTooLargeError(f"Batch size {len(batch)} exceeds limit of {MAX_BATCH_SIZE}.")
        clean_rows: list[dict[str, Any]] = []
        for row in batch:
            ts_parsed = pd.to_datetime(row["ts"], utc=True, errors="coerce")
            if pd.isna(ts_parsed):
                raise ValueError(f"Invalid timestamp: {row.get('ts')}")
            src, dst, amt = clean_text(row["src"], 128), clean_text(row["dst"], 128), float(row["amt"])
            fmt = clean_text(row.get("fmt") or "Wire", 64) or "Wire"
            if not src or not dst or src == dst or amt <= 0:
                raise ValueError("Transaction must have distinct src/dst and amt > 0.")
            clean_rows.append({"ts": ts_parsed.strftime("%Y-%m-%dT%H:%M:%SZ"), "src": src, "dst": dst, "amt": amt, "fmt": fmt})
        if not clean_rows:
            return {"accepted": 0, "duplicates": 0, "skipped_old": 0, "alerts": []}

        with self._lock:
            if persist:
                db_res = self.db.insert_transactions(clean_rows, source=source, actor=actor)
                accepted_rows, duplicates = db_res["rows"], int(db_res["duplicates"])
            else:
                accepted_rows, duplicates = [], 0
                for r in clean_rows:
                    accepted_rows.append({**r, "tx_id": self._replay_mem_tx_id, "source": "batch"})
                    self._replay_mem_tx_id -= 1
            if not accepted_rows:
                return {"accepted": 0, "duplicates": duplicates, "skipped_old": 0, "alerts": []}

            acc_df = pd.DataFrame(accepted_rows)
            acc_df["ts"] = normalize_ts_series(acc_df["ts"])
            acc_df["label"] = 0
            cur_end = self._window_df["ts"].max() if not self._window_df.empty else acc_df["ts"].max()
            w_start = max(cur_end, acc_df["ts"].max()) - pd.Timedelta(seconds=self.window_seconds)
            is_old = acc_df["ts"] < w_start
            skipped_old = int(is_old.sum())
            active_df = acc_df.loc[~is_old, ["tx_id", "ts", "src", "dst", "amt", "fmt", "label", "source"]].copy()
            new_alerts, callbacks = self._apply_active_df_and_score(active_df, w_start, persist=persist, actor=actor)

        for al in callbacks:
            if self._on_alert is not None:
                try:
                    self._on_alert(al)
                except Exception:
                    pass
        if self._on_tx is not None and not active_df.empty and len(active_df) <= 50:
            try:
                tx_events = [
                    {
                        "tx_id": int(r.tx_id),
                        "ts": json_safe(r.ts),
                        "src": str(r.src),
                        "dst": str(r.dst),
                        "amt": round(float(r.amt), 2),
                        "fmt": str(r.fmt),
                        "source": str(r.source),
                        "risk": round(max(self._current_risk(str(r.src)), self._current_risk(str(r.dst))), 4),
                    }
                    for r in active_df.tail(25).itertuples(index=False)
                ]
                for item in tx_events:
                    item["band"] = risk_band(item["risk"])
                self._on_tx(tx_events)
            except Exception:
                pass
        return json_safe({"accepted": len(accepted_rows), "duplicates": duplicates, "skipped_old": skipped_old, "alerts": new_alerts})

    def ingest_stream_chunk(
        self,
        chunk_df: pd.DataFrame,
        source: str = "upload",
        actor: str = DEFAULT_ACTOR,
        rescore: bool = True,
    ) -> dict[str, Any]:
        """Bulk-persist a validated pandas chunk and optionally rescore top touched accounts."""
        if chunk_df.empty:
            return {"accepted": 0, "duplicates": 0, "skipped_old": 0, "alerts": []}
        now_iso = utc_now_iso()
        import hashlib
        sha1 = hashlib.sha1
        tuples = [
            (ts_s, s, d, a, fmt, source, sha1(f"{ts_s}|{s}|{d}|{a:.2f}".encode("utf-8")).hexdigest(), now_iso)
            for ts_s, s, d, a, fmt in zip(
                chunk_df["ts_str"].tolist(),
                chunk_df["src"].tolist(),
                chunk_df["dst"].tolist(),
                chunk_df["amt"].tolist(),
                chunk_df["fmt"].tolist(),
            )
        ]
        accepted, duplicates = self.db.insert_transactions_tuples(tuples, source=source, actor=actor)
        with self._lock:
            cur_end = self._window_df["ts"].max() if not self._window_df.empty else chunk_df["ts"].max()
            w_start = max(cur_end, chunk_df["ts"].max()) - pd.Timedelta(seconds=self.window_seconds)
            is_old = chunk_df["ts"] < w_start
            skipped_old = int(is_old.sum())
            active = chunk_df.loc[~is_old, ["ts", "src", "dst", "amt", "fmt"]].copy()
            new_alerts, callbacks = [], []
            if not active.empty and accepted > 0:
                active["tx_id"] = np.arange(-1, -1 - len(active), -1, dtype=np.int64)
                active["label"] = 0
                active["source"] = source
                active_ordered = active[["tx_id", "ts", "src", "dst", "amt", "fmt", "label", "source"]]
                if rescore:
                    new_alerts, callbacks = self._apply_active_df_and_score(
                        active_ordered, w_start, persist=True, actor=actor, max_score_accounts=2000
                    )
                else:
                    if len(active_ordered) >= MAX_WINDOW_ROWS:
                        merged = active_ordered.tail(MAX_WINDOW_ROWS)
                    elif self._window_df.empty:
                        merged = active_ordered
                    else:
                        keep_old = max(0, MAX_WINDOW_ROWS - len(active_ordered))
                        base = self._window_df.tail(keep_old) if len(self._window_df) > keep_old else self._window_df
                        merged = pd.concat([base, active_ordered], ignore_index=True)
                    self._window_df = merged.loc[merged["ts"] >= w_start].reset_index(drop=True)
                    self._invalidate_read_caches()
        for al in callbacks:
            if self._on_alert is not None:
                try:
                    self._on_alert(al)
                except Exception:
                    pass
        return {"accepted": accepted, "duplicates": duplicates, "skipped_old": skipped_old, "alerts": new_alerts}

    def rescore_window_top(self, max_accounts: int = 2000, actor: str = DEFAULT_ACTOR) -> list[dict[str, Any]]:
        """Score the top most-active accounts currently in the sliding window."""
        with self._lock:
            if self._window_df.empty:
                return []
            if not self._window_df["ts"].is_monotonic_increasing:
                self._window_df = self._window_df.sort_values("ts", kind="mergesort").reset_index(drop=True)
            w_start = self._window_df["ts"].max() - pd.Timedelta(seconds=self.window_seconds)
            recent = self._window_df.tail(min(len(self._window_df), 100_000))
            new_alerts, callbacks = self._apply_active_df_and_score(
                recent, w_start, persist=True, actor=actor, max_score_accounts=max_accounts
            )
        for al in callbacks:
            if self._on_alert is not None:
                try:
                    self._on_alert(al)
                except Exception:
                    pass
        return new_alerts

    def _current_risk(self, acc: str) -> float:
        if acc in self._live_accounts:
            return float(self._live_accounts[acc]["risk"])
        return self._batch_risk_map.get(acc, 0.0)

    def rings(self, k: int = DEFAULT_K, min_size: int = DEFAULT_MIN_RING_SIZE) -> list[dict[str, Any]]:
        with self._lock:
            key = (self._version, int(k), int(min_size))
            if key not in self._rings_cache:
                self._rings_cache[key] = build_rings(self._get_merged_scores(), self._window_df, top_k=int(k), min_size=int(min_size), rule_hits=self._batch_rule_hits)
            return self._rings_cache[key]

    def overview(self, k: int = DEFAULT_K) -> dict[str, Any]:
        with self._lock:
            settings = self.db.get_settings()
            threshold = float(settings.get("alert_threshold", RISK_MEDIUM_THRESHOLD))
            ck = (self._version, int(k), round(threshold, 4))
            if ck in self._overview_cache:
                return self._overview_cache[ck]
            scores_df = self._get_merged_scores()
            top_df = scores_df.sort_values("risk", ascending=False, kind="mergesort").head(int(k))
            flagged = int((top_df["risk"] >= threshold).sum()) if not top_df.empty else 0
            rings_list = self.rings(k=int(k), min_size=DEFAULT_MIN_RING_SIZE)
            if "y" in scores_df.columns and not top_df.empty:
                y_top = top_df["y"].fillna(0).astype(float)
                prec_k = float(y_top.mean())
                tot_pos = float(scores_df["y"].fillna(0).sum())
                rec_k = float(y_top.sum() / tot_pos) if tot_pos > 0 else 0.0
            else:
                prec_k, rec_k = 0.0, 0.0

            risks = scores_df["risk"].to_numpy(dtype=float) if not scores_df.empty else np.array([], dtype=float)
            risk_dist = {
                "high": int((risks >= 0.8).sum()),
                "medium": int(((risks >= threshold) & (risks < 0.8)).sum()),
                "low": int((risks < threshold).sum()),
            }
            activity_series: list[dict[str, Any]] = []
            top_connected: list[dict[str, Any]] = []
            if not self._window_df.empty:
                buckets = self._window_df.assign(_b=self._window_df["ts"].dt.floor("12h")).groupby("_b", sort=True).agg(count=("amt", "count"), volume=("amt", "sum")).tail(14)
                for ts_b, r in buckets.iterrows():
                    activity_series.append({"bucket": pd.Timestamp(ts_b).strftime("%m-%d %H:%M"), "count": int(r["count"]), "volume": round(float(r["volume"]), 2)})
                deg_s = pd.concat([self._window_df["src"], self._window_df["dst"]], ignore_index=True).value_counts().head(40)
                for acc_id, deg_cnt in deg_s.items():
                    a_str = str(acc_id)
                    r_val = self._current_risk(a_str)
                    if r_val >= threshold:
                        top_connected.append({"acc": a_str, "degree": int(deg_cnt), "risk": round(r_val, 4), "band": risk_band(r_val)})
                top_connected.sort(key=lambda x: (x["risk"], x["degree"]), reverse=True)

            alerts_mem = list(self._alerts)
            high_alerts = sum(1 for a in alerts_mem if a.get("band") == "High")
            critical_alerts = sum(1 for a in alerts_mem if float(a.get("risk", 0)) >= 0.9 or a.get("priority") == "CRITICAL")
            det_trend: list[dict[str, Any]] = []
            if alerts_mem:
                al_df = pd.DataFrame(alerts_mem)
                al_df["_ts"] = pd.to_datetime(al_df["ts"], utc=True, errors="coerce")
                al_df = al_df.dropna(subset=["_ts"])
                if not al_df.empty:
                    tb = al_df.assign(_b=al_df["_ts"].dt.floor("1h")).groupby("_b", sort=True).size().tail(12)
                    det_trend = [{"bucket": pd.Timestamp(k_ts).strftime("%m-%d %H:%M"), "count": int(v)} for k_ts, v in tb.items()]

            db_stats = self.db.stats()
            res = json_safe({
                "flagged": flagged, "rings": len(rings_list),
                "amount_in_rings": round(float(sum(r["amount"] for r in rings_list)), 2),
                "precision_at_k": round(prec_k, 4), "recall_at_k": round(rec_k, 4),
                "source": self.meta.get("source", "demo"), "k": int(k),
                "alert_threshold": threshold,
                "total_transactions": int(self.meta.get("total_tx", len(self._window_df))) + int(db_stats["live_transactions"]),
                "window_transactions": int(len(self._window_df)),
                "total_accounts": int(len(scores_df)),
                "high_risk_accounts": int((risks >= 0.8).sum()),
                "high_risk_alerts": int(high_alerts),
                "critical_alerts": int(critical_alerts),
                "total_alerts": int(len(alerts_mem)),
                "risk_distribution": risk_dist,
                "activity_series": activity_series,
                "detection_trend": det_trend,
                "top_connected_accounts": top_connected[:8],
                "system_status": {
                    "model_ready": self._xgb is not None,
                    "replay_state": self._replay_state,
                    "stream_label": "Simulated Transaction Stream" if self.meta.get("source", "demo") == "demo" else "Uploaded / API Transaction Stream",
                },
            })
            self._overview_cache[ck] = res
            return res

    def ring_graph(self, ring_id: int, neighbours: bool = True, max_edges: int = 250, k: int = DEFAULT_K, min_size: int = DEFAULT_MIN_RING_SIZE) -> dict[str, Any] | None:
        with self._lock:
            target = next((r for r in self.rings(k=int(k), min_size=int(min_size)) if r["id"] == int(ring_id)), None)
            if target is None:
                return None
            ring_accs = set(target["accounts"])
            w = self._window_df
            sub = w.loc[w["src"].isin(ring_accs) | w["dst"].isin(ring_accs)] if neighbours else w.loc[w["src"].isin(ring_accs) & w["dst"].isin(ring_accs)]
            internal_df = w.loc[w["src"].isin(ring_accs) & w["dst"].isin(ring_accs)] if not w.empty else pd.DataFrame()
            in_d_map = internal_df["dst"].value_counts().to_dict() if not internal_df.empty else {}
            out_d_map = internal_df["src"].value_counts().to_dict() if not internal_df.empty else {}
            if sub.empty:
                edge_df = pd.DataFrame(columns=["tx_id", "src", "dst", "amt", "ts", "internal"])
            else:
                edge_df = sub.copy()
                edge_df["internal"] = edge_df["src"].isin(ring_accs) & edge_df["dst"].isin(ring_accs)
                edge_df = edge_df.sort_values(["internal", "ts"], ascending=[False, True]).head(int(max_edges))
            node_ids = set(ring_accs) | (set(edge_df["src"].astype(str)) | set(edge_df["dst"].astype(str)) if not edge_df.empty else set())
            scores_df = self._get_merged_scores()
            statuses = self.db.list_account_statuses()
            thresh = float(self.db.get_settings().get("alert_threshold", 0.7))
            nodes = []
            for a in sorted(node_ids):
                r_val = float(scores_df.loc[a, "risk"]) if a in scores_df.index else self._current_risk(a)
                i_c = int((sub["dst"] == a).sum()) if not sub.empty else 0
                o_c = int((sub["src"] == a).sum()) if not sub.empty else 0
                i_a = round(float(sub.loc[sub["dst"] == a, "amt"].sum()), 2) if i_c else 0.0
                o_a = round(float(sub.loc[sub["src"] == a, "amt"].sum()), 2) if o_c else 0.0
                if a not in ring_accs:
                    rc, rlabel = "neighbour", "1-Hop Context Account"
                elif in_d_map.get(a, 0) == 0 and out_d_map.get(a, 0) > 0:
                    rc, rlabel = "source", "Source Account"
                elif (in_d_map.get(a, 0) > 0 and out_d_map.get(a, 0) == 0) or (in_d_map.get(a, 0) >= 3 and out_d_map.get(a, 0) <= 2):
                    rc, rlabel = "collector", "Collector / Destination"
                else:
                    rc, rlabel = "mule", "Mule / Intermediary"
                st_r = statuses.get(a)
                d_stat = str(st_r["status"]) if (st_r and st_r.get("updated_at")) else ("Flagged" if r_val >= thresh else "Normal")
                nodes.append({"data": {"id": a, "label": a, "risk": round(r_val, 4), "risk_pct": round(r_val * 100.0, 1), "band": risk_band(r_val), "in_ring": a in ring_accs, "role": rlabel, "role_code": rc, "in_cnt": i_c, "out_cnt": o_c, "in_amt": i_a, "out_amt": o_a, "detection_status": d_stat}})
            edges = [{"data": {"id": f"e:{int(r.tx_id)}:{i}", "tx_id": int(r.tx_id), "source": str(r.src), "target": str(r.dst), "amt": round(float(r.amt), 2), "ts": json_safe(r.ts), "internal": bool(r.internal)}} for i, r in enumerate(edge_df.itertuples(index=False), start=1)]
            return json_safe({"ring": target, "elements": {"nodes": nodes, "edges": edges}})

    def account(self, acc: str) -> dict[str, Any] | None:
        with self._lock:
            scores_df = self._get_merged_scores()
            if acc not in scores_df.index:
                return None
            row = scores_df.loc[acc]
            acc_tx = self._window_df.loc[(self._window_df["src"] == acc) | (self._window_df["dst"] == acc)]
            hits = (detect_motifs(acc_tx, candidates={acc}) if not acc_tx.empty else {}).get(acc, []) or self._batch_rule_hits.get(acc, [])
            feat_vals = {col: float(row[col]) for col in FEATURE_NAMES if col in row}
            contribs = self._booster.predict(xgb.DMatrix(pd.DataFrame([feat_vals], columns=FEATURE_NAMES, dtype=np.float32)), pred_contribs=True)[0] if self._booster is not None else None
            reasons = explain_account(acc, feat_vals, hits, contribs)
            risk = float(row["risk"])
            cps: list[dict[str, Any]] = []
            if not acc_tx.empty:
                out_cp = acc_tx.loc[acc_tx["src"] == acc].groupby("dst")["amt"].agg(["count", "sum"])
                in_cp = acc_tx.loc[acc_tx["dst"] == acc].groupby("src")["amt"].agg(["count", "sum"])
                for cp in set(out_cp.index).union(set(in_cp.index)):
                    o_c, o_s = (int(out_cp.loc[cp, "count"]), float(out_cp.loc[cp, "sum"])) if cp in out_cp.index else (0, 0.0)
                    i_c, i_s = (int(in_cp.loc[cp, "count"]), float(in_cp.loc[cp, "sum"])) if cp in in_cp.index else (0, 0.0)
                    cps.append({"acc": str(cp), "out_cnt": o_c, "out_sum": round(o_s, 2), "in_cnt": i_c, "in_sum": round(i_s, 2), "total_amt": round(o_s + i_s, 2)})
                cps.sort(key=lambda c: c["total_amt"], reverse=True)
            ring_id = next((r["id"] for r in self.rings(k=DEFAULT_K, min_size=DEFAULT_MIN_RING_SIZE) if acc in r["accounts"]), None)
            return json_safe({"acc": acc, "risk": round(risk, 4), "risk_xgb": round(float(row.get("risk_xgb", risk)), 4), "risk_sage": row.get("risk_sage"), "band": risk_band(risk), "rule_score": int(round(feat_vals.get("rule_score", 0))), "features": feat_vals, "rules": hits, "reasons": reasons, "top_counterparties": cps[:15], "ring_id": ring_id})

    def account_tx(self, acc: str, limit: int = 500) -> list[dict[str, Any]] | None:
        with self._lock:
            if acc not in self._get_merged_scores().index:
                return None
            sub = self._window_df.loc[(self._window_df["src"] == acc) | (self._window_df["dst"] == acc)].sort_values("ts", ascending=False).head(int(limit))
            return [{"tx_id": int(r.tx_id), "ts": json_safe(r.ts), "src": str(r.src), "dst": str(r.dst), "amt": round(float(r.amt), 2), "fmt": str(r.fmt), "direction": "OUT" if str(r.src) == acc else "IN"} for r in sub.itertuples(index=False)]

    def search(self, prefix: str, limit: int = 10) -> list[dict[str, Any]]:
        q = clean_text(prefix, 64).lower()
        with self._lock:
            scores_df = self._get_merged_scores()
            if scores_df.empty:
                return []
            sub = scores_df.loc[scores_df.index.astype(str).str.lower().str.startswith(q)] if q else scores_df
            top = sub.sort_values("risk", ascending=False, kind="mergesort").head(int(limit))
            return json_safe([{"acc": str(acc), "risk": round(float(r["risk"]), 4), "band": risk_band(float(r["risk"]))} for acc, r in top.iterrows()])

    def metrics(self) -> dict[str, Any]:
        return json_safe({
            "ablation": self.meta.get("metrics_table", []), "pr_vs_k": self.meta.get("pr_vs_k", []),
            "k": self.meta.get("k", 100), "source": self.meta.get("source", "demo"),
            "n_accounts": self.meta.get("n_accounts", 0), "n_positive": self.meta.get("n_positive", 0),
            "train_range": self.meta.get("train_range", []), "test_range": self.meta.get("test_range", []),
            "torch_used": self.meta.get("torch_used", False), "trained_at": self.meta.get("trained_at", ""),
            "notes": "Batch evaluation uses a strict time-ordered split (first 40% train, last 40% test) with a 20% middle gap to prevent leakage. Live scoring uses XGBoost + local rules on the sliding in-memory window.",
        })

    def live_feed(self, limit: int = 80, q: str = "", band: str | None = None) -> dict[str, Any]:
        """Return latest transactions in the active sliding window with O(1) risk score lookup."""
        q_low = clean_text(q, 64).lower()
        want_band = band.lower() if (band and band.lower() != "all") else None
        with self._lock:
            w = self._window_df
            if w.empty:
                return {"items": [], "replay": self.replay_status(), "stream_mode": "No Active Stream"}
            sub = w.tail(min(len(w), 1200))
            tx_ids = sub["tx_id"].to_numpy()
            ts_strs = sub["ts"].dt.strftime("%Y-%m-%dT%H:%M:%SZ").to_numpy()
            srcs = sub["src"].to_numpy()
            dsts = sub["dst"].to_numpy()
            amts = sub["amt"].to_numpy()
            fmts = sub["fmt"].to_numpy()
            sources = sub["source"].to_numpy()
            items: list[dict[str, Any]] = []
            max_items = int(limit)
            for idx in range(len(sub) - 1, -1, -1):
                src, dst = str(srcs[idx]), str(dsts[idx])
                tx_i = int(tx_ids[idx])
                if q_low and (q_low not in src.lower() and q_low not in dst.lower() and q_low not in str(tx_i)):
                    continue
                rk = round(max(self._current_risk(src), self._current_risk(dst)), 4)
                bd = risk_band(rk)
                if want_band and bd.lower() != want_band:
                    continue
                items.append({
                    "tx_id": tx_i,
                    "ts": str(ts_strs[idx]),
                    "src": src,
                    "dst": dst,
                    "amt": round(float(amts[idx]), 2),
                    "fmt": str(fmts[idx]),
                    "source": str(sources[idx]),
                    "risk": rk,
                    "band": bd,
                })
                if len(items) >= max_items:
                    break
            mode = (
                "Simulated Transaction Stream (Replay Active)"
                if self._replay_state in ("running", "paused")
                else ("Live API / CSV Ingestion" if self.db.stats()["live_transactions"] > 0 else "Simulated Transaction Stream (Window History)")
            )
            return {"items": items, "replay": self.replay_status(), "stream_mode": mode}

    def get_alerts(self, since_id: int = 0, status: str | None = None) -> list[dict[str, Any]]:
        rows = self.db.list_alerts(since_id=since_id, status=status, limit=MAX_ALERTS_MEMORY)
        with self._lock:
            scores_df = self._get_merged_scores()
            w = self._window_df
            rings_list = self.rings(k=DEFAULT_K, min_size=DEFAULT_MIN_RING_SIZE) if not w.empty else []
            acc_ring = {a: r["id"] for r in rings_list for a in r["accounts"]}
            for a in rows:
                risk = float(a.get("risk", 0.0))
                acc = str(a.get("acc", ""))
                reason = str(a.get("top_reason", "")).lower()
                if "priority" not in a:
                    a["priority"] = "CRITICAL" if risk >= 0.9 else ("HIGH" if risk >= 0.8 else ("MEDIUM" if risk >= 0.5 else "LOW"))
                if "detection_type" not in a:
                    if "cycle" in reason:
                        a["detection_type"] = "Suspicious Transaction Cycle"
                    elif "fan_in" in reason or "distinct senders" in reason or "received from" in reason:
                        a["detection_type"] = "Suspicious Fan-In Pattern"
                    elif "fan_out" in reason or "distinct receivers" in reason or "sent to" in reason:
                        a["detection_type"] = "Suspicious Fan-Out Pattern"
                    elif "80-100%" in reason or "pass" in reason:
                        a["detection_type"] = "Rapid Pass-Through Activity"
                    elif acc in acc_ring:
                        a["detection_type"] = "Potential Mule Ring Detected"
                    else:
                        a["detection_type"] = "Potential Mule Account Detected"
                a["ring_id"] = acc_ring.get(acc)
                if acc in scores_df.index:
                    row_s = scores_df.loc[acc]
                    a["linked_accounts"] = int(round(float(row_s.get("n_senders", 0)) + float(row_s.get("n_receivers", 0))))
                else:
                    a["linked_accounts"] = 0
                if "amount_involved" not in a:
                    if not w.empty and acc:
                        sub_tx = w.loc[(w["src"] == acc) | (w["dst"] == acc)]
                        a["amount_involved"] = round(float(sub_tx["amt"].sum()), 2) if not sub_tx.empty else 0.0
                    else:
                        a["amount_involved"] = 0.0
        return json_safe(rows)

    def reset_live(self, actor: str = DEFAULT_ACTOR) -> dict[str, int]:
        with self._lock:
            res = self.db.reset_live_data(actor=actor)
            self._warm_start_from_db()
            return res

    def _stop_replay_thread(self) -> None:
        self._replay_stop.set()
        self._replay_pause.set()
        if self._replay_thread is not None and self._replay_thread.is_alive():
            self._replay_thread.join(timeout=2.0)
        self._replay_thread = None

    def _replay_worker(self) -> None:
        replay_df, total = self._base_edges, len(self._base_edges)
        while not self._replay_stop.is_set():
            self._replay_pause.wait()
            if self._replay_stop.is_set():
                break
            with self._replay_lock:
                idx, speed = self._replay_idx, self._replay_speed
                if idx >= total:
                    self._replay_state = "completed"
                    break
                end_idx = min(idx + 25, total)
                chunk = replay_df.iloc[idx:end_idx]
                self._replay_idx = end_idx
            self.ingest([{"ts": pd.Timestamp(r.ts).strftime("%Y-%m-%dT%H:%M:%SZ"), "src": str(r.src), "dst": str(r.dst), "amt": float(r.amt), "fmt": str(r.fmt)} for r in chunk.itertuples(index=False)], source="batch", persist=False)
            time.sleep(max(0.02, 0.5 / float(max(speed, 1))))

    def start_replay(self) -> dict[str, Any]:
        self._stop_replay_thread()
        with self._replay_lock:
            self._replay_stop.clear()
            self._replay_pause.set()
            self._replay_idx, self._replay_total, self._replay_alerts, self._replay_state = 0, len(self._base_edges), 0, "running"
            self._replay_thread = threading.Thread(target=self._replay_worker, name="mulegraph-replay", daemon=True)
            self._replay_thread.start()
        return self.replay_status()

    def pause_replay(self) -> dict[str, Any]:
        with self._replay_lock:
            if self._replay_state == "running":
                self._replay_pause.clear()
                self._replay_state = "paused"
        return self.replay_status()

    def resume_replay(self) -> dict[str, Any]:
        with self._replay_lock:
            if self._replay_state == "paused":
                self._replay_pause.set()
                self._replay_state = "running"
        return self.replay_status()

    def stop_replay(self) -> dict[str, Any]:
        self._stop_replay_thread()
        with self._replay_lock:
            self._replay_state = "stopped"
        with self._lock:
            self._warm_start_from_db()
        return self.replay_status()

    def reset_replay(self) -> dict[str, Any]:
        self._stop_replay_thread()
        with self._replay_lock:
            self._replay_idx, self._replay_total, self._replay_alerts, self._replay_state = 0, len(self._base_edges), 0, "idle"
        with self._lock:
            self._warm_start_from_db()
        return self.replay_status()

    def set_replay_speed(self, speed: int) -> dict[str, Any]:
        with self._replay_lock:
            self._replay_speed = max(1, min(50, int(speed)))
        return self.replay_status()

    def replay_status(self) -> dict[str, Any]:
        with self._replay_lock:
            return {"state": self._replay_state, "speed": self._replay_speed, "processed": self._replay_idx, "total": self._replay_total or len(self._base_edges), "alerts": self._replay_alerts}
