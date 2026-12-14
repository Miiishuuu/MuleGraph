"""Offline training, ablation evaluation, and artifact generation."""

from __future__ import annotations

import json
import platform
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import networkx as nx
import numpy as np
import pandas as pd
import sklearn
import xgboost as xgb
from sklearn.metrics import average_precision_score, roc_curve

from core.config import (
    ARTIFACTS_DIR,
    DB_PATH,
    DEFAULT_ALERT_DEDUPE_MINUTES,
    DEFAULT_ALERT_THRESHOLD,
    FAN_IN_THRESHOLD,
    FAN_OUT_THRESHOLD,
    FEATURE_NAMES,
    LOW_RETENTION_MIN_IN_CNT,
    LOW_RETENTION_RATIO_MAX,
    LOW_RETENTION_RATIO_MIN,
    PASSTHRU_MIN_COUNT,
    PASSTHRU_RATIO_MAX,
    PASSTHRU_RATIO_MIN,
    PASSTHRU_WINDOW_MIN,
    RANDOM_SEED,
    RAW_FEATURE_NAMES,
    RISK_HIGH_THRESHOLD,
    RISK_MEDIUM_THRESHOLD,
    TOP_EDGES_ACCOUNTS,
    TOP_SCORES_PARQUET,
)
from core.data import account_labels, load_clean, window_split
from core.db import Database
from core.features import compute_features
from core.sage import save_sage, score_sage, train_sage
from core.security import json_safe


def evaluate(y: pd.Series | np.ndarray, s: pd.Series | np.ndarray, k: int) -> dict[str, float]:
    """Compute PR-AUC, Recall@1%FPR, and Precision@k for binary labels y and scores s."""
    y_arr = np.asarray(y, dtype=np.int64)
    s_arr = np.asarray(s, dtype=np.float64)
    n = len(y_arr)
    if n == 0:
        return {"PR-AUC": 0.0, "Recall@1%FPR": 0.0, f"Precision@{k}": 0.0}

    pos = int(y_arr.sum())
    if pos == 0 or pos == n:
        pr_auc = float(pos / n)
        rec_1pct = 0.0
    else:
        pr_auc = float(average_precision_score(y_arr, s_arr))
        fpr, tpr, _ = roc_curve(y_arr, s_arr)
        rec_1pct = float(np.interp(0.01, fpr, tpr))

    top_n = max(1, min(int(k), n))
    order = np.argsort(-s_arr, kind="mergesort")[:top_n]
    prec_k = float(y_arr[order].mean())
    return {
        "PR-AUC": pr_auc,
        "Recall@1%FPR": rec_1pct,
        f"Precision@{k}": prec_k,
    }


def _compute_pr_vs_k(y: np.ndarray, s: np.ndarray) -> list[dict[str, float]]:
    """Compute precision/recall vs K curve from K=10 to min(3000, n) with <= 300 points."""
    n = len(y)
    if n == 0:
        return []
    total_pos = max(int(y.sum()), 1)
    order = np.argsort(-s, kind="mergesort")
    y_sorted = y[order]
    cum_tp = np.cumsum(y_sorted)

    k_max = min(3000, n)
    k_min = min(10, k_max)
    if k_max <= k_min:
        ks = [k_max]
    else:
        ks = sorted({int(round(v)) for v in np.linspace(k_min, k_max, num=min(150, k_max - k_min + 1))})

    points = []
    for k in ks:
        tp = float(cum_tp[k - 1])
        points.append(
            {
                "k": int(k),
                "precision": tp / float(k),
                "recall": tp / float(total_pos),
            }
        )
    return points


def _build_xgb(scale_pos_weight: float) -> xgb.XGBClassifier:
    return xgb.XGBClassifier(
        n_estimators=300,
        max_depth=5,
        learning_rate=0.05,
        subsample=0.8,
        scale_pos_weight=float(scale_pos_weight),
        eval_metric="aucpr",
        n_jobs=-1,
        random_state=RANDOM_SEED,
    )


def train_all(
    csv: str | Path,
    out_dir: str | Path = ARTIFACTS_DIR,
    days: float | None = None,
    max_rows: int | None = None,
    use_sage: bool = True,
    db_path: str | Path | None = DB_PATH,
) -> dict[str, Any]:
    """Run offline training, ablation evaluation, and write model/score/edge artifacts."""
    csv_path = Path(csv)
    out_path = Path(out_dir)
    out_path.mkdir(parents=True, exist_ok=True)

    df = load_clean(csv_path, days=days, max_rows=max_rows)
    if df.empty:
        raise ValueError(f"No valid transactions loaded from {csv_path}")

    train_df, test_df = window_split(df)
    if train_df.empty or test_df.empty:
        raise ValueError("Dataset window is too small to split into train and test windows.")

    train_feats = compute_features(train_df)
    test_feats = compute_features(test_df)

    y_train = account_labels(train_df, train_feats.index)
    y_test = account_labels(test_df, test_feats.index)

    n_pos_train = int(y_train.sum())
    n_neg_train = int((y_train == 0).sum())
    assert n_pos_train > 0, "Training window contains zero positive laundering accounts."

    scale_pw = float(n_neg_train) / float(n_pos_train)

    # 1. Raw-feature XGBoost baseline (for ablation)
    xgb_raw = _build_xgb(scale_pw)
    xgb_raw.fit(train_feats[RAW_FEATURE_NAMES], y_train)
    s_raw = pd.Series(
        xgb_raw.predict_proba(test_feats[RAW_FEATURE_NAMES])[:, 1],
        index=test_feats.index,
        dtype=np.float32,
    )

    # 2. Full XGBoost model (14 features)
    xgb_full = _build_xgb(scale_pw)
    xgb_full.fit(train_feats[FEATURE_NAMES], y_train)
    s_xgb = pd.Series(
        xgb_full.predict_proba(test_feats[FEATURE_NAMES])[:, 1],
        index=test_feats.index,
        dtype=np.float32,
    )
    xgb_full.save_model(str(out_path / "xgb.json"))

    # 3. Optional pure-PyTorch GraphSAGE
    sage_bundle = None
    if use_sage:
        sage_bundle = train_sage(train_feats[FEATURE_NAMES], train_df[["src", "dst"]], y_train)
        if sage_bundle is not None:
            save_sage(sage_bundle, out_path / "sage.pt")

    if sage_bundle is not None:
        s_sage = score_sage(sage_bundle, test_feats[FEATURE_NAMES], test_df[["src", "dst"]])
        s_ensemble = ((s_xgb + s_sage) * 0.5).astype(np.float32)
    else:
        s_sage = pd.Series(np.full(len(test_feats), np.nan, dtype=np.float32), index=test_feats.index)
        s_ensemble = s_xgb

    # Evaluation & ablation table
    k = min(100, max(10, int(0.01 * len(y_test))))
    s_rules = np.clip(test_feats["rule_score"].to_numpy(dtype=np.float64) / 4.0, 0.0, 1.0)

    ablation: list[dict[str, Any]] = [
        {"model": "Rules only", **evaluate(y_test, s_rules, k)},
        {"model": "XGBoost: raw features", **evaluate(y_test, s_raw, k)},
        {"model": "XGBoost: + graph features + rules", **evaluate(y_test, s_xgb, k)},
    ]
    if sage_bundle is not None:
        ablation.append({"model": "GraphSAGE", **evaluate(y_test, s_sage, k)})
    ablation.append({"model": "MuleGraph ensemble", **evaluate(y_test, s_ensemble, k)})

    # Artifacts: scores.parquet & edges.parquet
    scores_df = test_feats[FEATURE_NAMES].copy()
    scores_df["risk_xgb"] = s_xgb.astype(np.float32)
    scores_df["risk_sage"] = s_sage.astype(np.float32)
    scores_df["risk"] = s_ensemble.astype(np.float32)
    scores_df["y"] = y_test.astype(np.int64)
    scores_df = scores_df.sort_values("risk", ascending=False, kind="mergesort")
    top_scores_df = scores_df.head(TOP_SCORES_PARQUET).reset_index()
    top_scores_df.to_parquet(out_path / "scores.parquet", index=False)

    top_edge_accs = set(scores_df.head(TOP_EDGES_ACCOUNTS).index.astype(str))
    edges_df = test_df.loc[
        test_df["src"].isin(top_edge_accs) | test_df["dst"].isin(top_edge_accs),
        ["tx_id", "ts", "src", "dst", "amt", "fmt", "label"],
    ].copy()
    edges_df.to_parquet(out_path / "edges.parquet", index=False)

    window_seconds = int((test_df["ts"].max() - test_df["ts"].min()).total_seconds())
    window_seconds = max(window_seconds, 3600)
    source_tag = "demo" if "DEMO" in csv_path.name.upper() else "real"
    trained_at = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    pr_vs_k = _compute_pr_vs_k(y_test.to_numpy(dtype=np.int64), s_ensemble.to_numpy(dtype=np.float64))

    meta: dict[str, Any] = {
        "feature_names": FEATURE_NAMES,
        "window_seconds": window_seconds,
        "thresholds": {
            "fan_in": FAN_IN_THRESHOLD,
            "fan_out": FAN_OUT_THRESHOLD,
            "passthru_window_min": PASSTHRU_WINDOW_MIN,
            "passthru_ratio_min": PASSTHRU_RATIO_MIN,
            "passthru_ratio_max": PASSTHRU_RATIO_MAX,
            "passthru_min_count": PASSTHRU_MIN_COUNT,
            "low_retention_ratio_min": LOW_RETENTION_RATIO_MIN,
            "low_retention_ratio_max": LOW_RETENTION_RATIO_MAX,
            "low_retention_min_in_cnt": LOW_RETENTION_MIN_IN_CNT,
            "risk_high": RISK_HIGH_THRESHOLD,
            "risk_medium": RISK_MEDIUM_THRESHOLD,
            "alert_threshold": DEFAULT_ALERT_THRESHOLD,
            "alert_dedupe_minutes": DEFAULT_ALERT_DEDUPE_MINUTES,
        },
        "metrics_table": ablation,
        "pr_vs_k": pr_vs_k,
        "k": int(k),
        "source": source_tag,
        "csv_name": csv_path.name,
        "total_tx": int(len(df)),
        "train_range": [
            train_df["ts"].min().strftime("%Y-%m-%dT%H:%M:%SZ"),
            train_df["ts"].max().strftime("%Y-%m-%dT%H:%M:%SZ"),
        ],
        "test_range": [
            test_df["ts"].min().strftime("%Y-%m-%dT%H:%M:%SZ"),
            test_df["ts"].max().strftime("%Y-%m-%dT%H:%M:%SZ"),
        ],
        "n_train_accounts": int(len(train_feats)),
        "n_train_positive": n_pos_train,
        "n_accounts": int(len(test_feats)),
        "n_positive": int(y_test.sum()),
        "torch_used": sage_bundle is not None,
        "sage_norm": (
            {"mean": sage_bundle["mean"], "std": sage_bundle["std"]}
            if sage_bundle is not None
            else None
        ),
        "library_versions": {
            "python": platform.python_version(),
            "pandas": pd.__version__,
            "numpy": np.__version__,
            "scikit-learn": sklearn.__version__,
            "xgboost": xgb.__version__,
            "networkx": nx.__version__,
        },
        "trained_at": trained_at,
    }
    meta = json_safe(meta)

    with (out_path / "meta.json").open("w", encoding="utf-8") as f:
        json.dump(meta, f, indent=2)

    if db_path is not None:
        db = Database(db_path)
        db.init_schema()
        db.record_model_run(source_tag, {"ablation": ablation, "k": k}, meta)
        db.close()

    return meta
