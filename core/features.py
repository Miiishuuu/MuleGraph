"""Feature engineering shared identically between offline training and live scoring."""

from __future__ import annotations

import numpy as np
import pandas as pd

from core.config import FEATURE_NAMES, LOG1P_FEATURES
from core.rules import _detect_local_rules, compute_passthru_matches


def compute_features(window_df: pd.DataFrame) -> pd.DataFrame:
    """Compute the 14 account features strictly from transactions involving each account."""
    if window_df.empty:
        empty = pd.DataFrame(columns=FEATURE_NAMES, dtype=np.float32)
        empty.index.name = "acc"
        return empty

    accounts = pd.Index(
        pd.unique(pd.concat([window_df["src"], window_df["dst"]], ignore_index=True)),
        name="acc",
    )

    out_agg = window_df.groupby("src", sort=False).agg(
        out_cnt=("amt", "count"),
        out_sum=("amt", "sum"),
        n_receivers=("dst", "nunique"),
    )
    in_agg = window_df.groupby("dst", sort=False).agg(
        in_cnt=("amt", "count"),
        in_sum=("amt", "sum"),
        n_senders=("src", "nunique"),
    )

    feats = pd.DataFrame(index=accounts)
    feats["out_cnt"] = out_agg["out_cnt"].reindex(accounts, fill_value=0)
    feats["out_sum"] = out_agg["out_sum"].reindex(accounts, fill_value=0.0)
    feats["out_mean"] = np.where(
        feats["out_cnt"] > 0, feats["out_sum"] / np.maximum(feats["out_cnt"], 1), 0.0
    )
    feats["n_receivers"] = out_agg["n_receivers"].reindex(accounts, fill_value=0)

    feats["in_cnt"] = in_agg["in_cnt"].reindex(accounts, fill_value=0)
    feats["in_sum"] = in_agg["in_sum"].reindex(accounts, fill_value=0.0)
    feats["in_mean"] = np.where(
        feats["in_cnt"] > 0, feats["in_sum"] / np.maximum(feats["in_cnt"], 1), 0.0
    )
    feats["n_senders"] = in_agg["n_senders"].reindex(accounts, fill_value=0)

    # Computed on raw sums BEFORE log1p
    feats["out_in_ratio"] = feats["out_sum"] / (feats["in_sum"] + 1.0)

    # Daily fan-in / fan-out
    day_bucket = window_df["ts"].dt.floor("D")
    daily_in = (
        window_df.assign(_day=day_bucket)
        .groupby(["dst", "_day"], sort=False)["src"]
        .nunique()
    )
    feats["fan_in_day"] = (
        daily_in.groupby(level="dst").max().reindex(accounts, fill_value=0)
        if len(daily_in) > 0
        else 0
    )

    daily_out = (
        window_df.assign(_day=day_bucket)
        .groupby(["src", "_day"], sort=False)["dst"]
        .nunique()
    )
    feats["fan_out_day"] = (
        daily_out.groupby(level="src").max().reindex(accounts, fill_value=0)
        if len(daily_out) > 0
        else 0
    )

    # Hourly burstiness across both incoming and outgoing events
    ev = pd.concat(
        [
            window_df[["dst", "ts"]].rename(columns={"dst": "acc"}),
            window_df[["src", "ts"]].rename(columns={"src": "acc"}),
        ],
        ignore_index=True,
    )
    ev["hr"] = ev["ts"].dt.floor("h")
    hr_counts = ev.groupby(["acc", "hr"], sort=False).size()
    feats["burst_hr"] = (
        hr_counts.groupby(level="acc").max().reindex(accounts, fill_value=0)
        if len(hr_counts) > 0
        else 0
    )

    # Pass-through count + strictly 1-hop rule score (R1-R4) so incremental == full holds unconditionally
    local_hits, pt_matches = _detect_local_rules(window_df, candidate_set=None)
    if not pt_matches.empty:
        pt_counts = pt_matches.groupby("acc", sort=False).size()
        feats["passthru_cnt"] = pt_counts.reindex(accounts, fill_value=0)
    else:
        feats["passthru_cnt"] = 0

    rule_scores = {acc: len({h["rule"] for h in acc_hits}) for acc, acc_hits in local_hits.items()}
    feats["rule_score"] = pd.Series(rule_scores, dtype=np.float32).reindex(accounts, fill_value=0.0)

    for col in LOG1P_FEATURES:
        feats[col] = np.log1p(np.maximum(feats[col].astype(np.float64), 0.0))

    feats = feats[FEATURE_NAMES].fillna(0.0).astype(np.float32)
    feats.index.name = "acc"
    return feats
