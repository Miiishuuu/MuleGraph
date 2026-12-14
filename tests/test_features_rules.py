"""Rules, graph, and feature engineering tests (T-F1 through T-F6)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import numpy as np
import pandas as pd

from core.features import compute_features
from core.graph import build_graph
from core.rules import detect_motifs


def _make_df(rows: list[tuple[datetime, str, str, float]]) -> pd.DataFrame:
    records = []
    for idx, (ts, src, dst, amt) in enumerate(rows, start=1):
        records.append(
            {
                "tx_id": idx,
                "ts": pd.Timestamp(ts, tz="UTC") if ts.tzinfo is None else pd.Timestamp(ts),
                "src": src,
                "dst": dst,
                "amt": float(amt),
                "fmt": "Wire",
                "label": 0,
            }
        )
    df = pd.DataFrame(records)
    df["ts"] = df["ts"].astype("datetime64[ns, UTC]")
    return df.sort_values("ts", kind="mergesort").reset_index(drop=True)


def test_f1_planted_fan_in_fires_r1() -> None:
    """T-F1: planted fan-in of 12 senders in one day fires R1."""
    base = datetime(2022, 9, 8, 9, 0, tzinfo=timezone.utc)
    rows = [(base + timedelta(minutes=i * 5), f"S_{i}", "HUB", 500.0) for i in range(12)]
    df = _make_df(rows)
    hits = detect_motifs(df)
    assert any(h["rule"] == "R1_fan_in" for h in hits.get("HUB", []))


def test_f2_passthru_within_20_min_at_95_pct() -> None:
    """T-F2: planted in/out pair within 20 min at 95% increments passthru_cnt and fires R3 at >=3."""
    base = datetime(2022, 9, 8, 10, 0, tzinfo=timezone.utc)
    rows = []
    for rep in range(3):
        t_in = base + timedelta(hours=rep)
        rows.append((t_in, f"SRC_{rep}", "MULE", 1000.0))
        rows.append((t_in + timedelta(minutes=20), "MULE", f"DST_{rep}", 950.0))
    df = _make_df(rows)
    feats = compute_features(df)
    assert feats.loc["MULE", "passthru_cnt"] == 3.0
    hits = detect_motifs(df)
    assert any(h["rule"] == "R3_pass_through" for h in hits.get("MULE", []))


def test_f3_planted_3_cycle_increasing_times_detected() -> None:
    """T-F3: planted 3-cycle with increasing times is detected by R5."""
    base = datetime(2022, 9, 8, 11, 0, tzinfo=timezone.utc)
    rows = [
        (base, "A", "B", 1000.0),
        (base + timedelta(minutes=10), "B", "C", 980.0),
        (base + timedelta(minutes=20), "C", "A", 960.0),
    ]
    df = _make_df(rows)
    g = build_graph(df)
    assert g.number_of_edges() == 3
    hits = detect_motifs(df)
    for acc in ("A", "B", "C"):
        assert any(h["rule"] == "R5_cycle" for h in hits.get(acc, []))


def test_f4_busy_hub_over_5_days_does_not_fire_r1() -> None:
    """T-F4: 14 senders spread over 5 days (<10/day) does NOT fire R1."""
    base = datetime(2022, 9, 1, 9, 0, tzinfo=timezone.utc)
    rows = [
        (base + timedelta(days=i // 3, hours=i % 3), f"S_{i}", "BUSY_HUB", 250.0)
        for i in range(14)
    ]
    df = _make_df(rows)
    hits = detect_motifs(df)
    assert not any(h["rule"] == "R1_fan_in" for h in hits.get("BUSY_HUB", []))


def test_f5_incremental_equals_full_window_features() -> None:
    """T-F5: features computed on only rows touching touched accounts match full-window features."""
    base = datetime(2022, 9, 1, 8, 0, tzinfo=timezone.utc)
    rows = []
    # Background graph
    for i in range(20):
        rows.append((base + timedelta(minutes=i * 15), f"BG_{i}", f"BG_{(i + 3) % 10}", 120.0 + i))
    # Target cluster including pass-through and fan-in
    for j in range(11):
        rows.append((base + timedelta(days=1, minutes=j * 5), f"IN_{j}", "TARGET", 500.0))
    for k in range(4):
        rows.append((base + timedelta(days=1, minutes=k * 5 + 15), "TARGET", f"OUT_{k}", 475.0))

    df = _make_df(rows)
    full_feats = compute_features(df)

    touched = {"TARGET", "IN_0", "OUT_0"}
    sub_df = df.loc[df["src"].isin(touched) | df["dst"].isin(touched)].copy()
    inc_feats = compute_features(sub_df)

    for acc in touched:
        np.testing.assert_allclose(
            inc_feats.loc[acc].to_numpy(),
            full_feats.loc[acc].to_numpy(),
            atol=1e-6,
            rtol=1e-6,
        )


def test_f6_sends_only_and_receives_only_no_nan() -> None:
    """T-F6: sends-only and receives-only accounts have zero NaN values."""
    base = datetime(2022, 9, 1, 8, 0, tzinfo=timezone.utc)
    df = _make_df([(base, "ONLY_SENDER", "ONLY_RECEIVER", 300.0)])
    feats = compute_features(df)
    assert not feats.isna().any().any()
    assert feats.loc["ONLY_SENDER", "in_cnt"] == 0.0
    assert feats.loc["ONLY_SENDER", "out_cnt"] == 1.0
    assert feats.loc["ONLY_RECEIVER", "out_cnt"] == 0.0
    assert feats.loc["ONLY_RECEIVER", "in_cnt"] == 1.0
