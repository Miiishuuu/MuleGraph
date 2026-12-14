"""Data layer tests (T-D1 through T-D5)."""

from __future__ import annotations

from pathlib import Path

import pandas as pd

from core.data import account_labels, load_clean, window_split
from core.features import compute_features


def _write_raw_csv(path: Path, text: str, encoding: str = "utf-8") -> Path:
    path.write_text(text, encoding=encoding)
    return path


def test_d1_self_transfers_and_invalid_rows_dropped(tmp_path: Path) -> None:
    """T-D1: self-transfers, missing IDs, non-positive amounts, and bad timestamps are dropped."""
    csv_path = _write_raw_csv(
        tmp_path / "dirty.csv",
        (
            "Timestamp,From Bank,Account,To Bank,Account,Amount Receiving,Receiving Currency,Amount Paid,Payment Currency,Payment Format,Is Laundering\n"
            "2022/09/01 10:00,10,A1,10,A1,100,USD,100,USD,Wire,0\n"
            "2022/09/01 10:05,10,A1,20,A2,0,USD,0,USD,Wire,0\n"
            "2022/09/01 10:10,10,,20,A2,50,USD,50,USD,Wire,0\n"
            "bad-timestamp,10,A1,20,A2,50,USD,50,USD,Wire,0\n"
            "2022/09/01 10:15,10,A1,20,A2,250,USD,250,USD,ACH,1\n"
        ),
    )
    df = load_clean(csv_path)
    assert len(df) == 1
    assert df.iloc[0]["src"] == "10_A1"
    assert df.iloc[0]["dst"] == "20_A2"
    assert df.iloc[0]["amt"] == 250.0
    assert df.iloc[0]["label"] == 1


def test_d2_stable_time_order(tmp_path: Path) -> None:
    """T-D2: rows are stably sorted chronologically by timestamp."""
    csv_path = _write_raw_csv(
        tmp_path / "order.csv",
        (
            "Timestamp,From Bank,Account,To Bank,Account,Amount Receiving,Receiving Currency,Amount Paid,Payment Currency,Payment Format,Is Laundering\n"
            "2022/09/02 12:00,1,B,2,C,10,USD,10,USD,Wire,0\n"
            "2022/09/01 09:00,1,A,2,B,20,USD,20,USD,Wire,0\n"
            "2022/09/01 09:00,1,A,2,D,30,USD,30,USD,Wire,0\n"
        ),
    )
    df = load_clean(csv_path)
    assert list(df["amt"]) == [20.0, 30.0, 10.0]
    assert list(df["tx_id"]) == [1, 2, 3]


def test_d3_window_split_non_overlapping_equal_length(tmp_path: Path) -> None:
    """T-D3: train and test windows do not overlap and span equal durations."""
    csv_path = _write_raw_csv(
        tmp_path / "split.csv",
        (
            "Timestamp,From Bank,Account,To Bank,Account,Amount Receiving,Receiving Currency,Amount Paid,Payment Currency,Payment Format,Is Laundering\n"
            "2022/09/01 00:00,1,A,2,B,10,USD,10,USD,Wire,0\n"
            "2022/09/03 00:00,1,A,2,C,10,USD,10,USD,Wire,0\n"
            "2022/09/05 00:00,1,A,2,D,10,USD,10,USD,Wire,0\n"
            "2022/09/08 00:00,1,A,2,E,10,USD,10,USD,Wire,0\n"
            "2022/09/11 00:00,1,A,2,F,10,USD,10,USD,Wire,0\n"
        ),
    )
    df = load_clean(csv_path)
    train_df, test_df = window_split(df, frac=0.4)
    assert not train_df.empty and not test_df.empty
    assert train_df["ts"].max() < test_df["ts"].min()
    assert set(train_df["tx_id"]).isdisjoint(set(test_df["tx_id"]))
    t_min, t_max = df["ts"].min(), df["ts"].max()
    L = 0.4 * (t_max - t_min)
    assert train_df["ts"].max() < t_min + L
    assert test_df["ts"].min() >= t_max - L


def test_d4_labels_never_in_features(tmp_path: Path) -> None:
    """T-D4: labels are never included in feature columns and don't alter features."""
    rows_0 = (
        "Timestamp,From Bank,Account,To Bank,Account,Amount Receiving,Receiving Currency,Amount Paid,Payment Currency,Payment Format,Is Laundering\n"
        "2022/09/01 08:00,1,A,2,B,100,USD,100,USD,Wire,0\n"
        "2022/09/01 08:10,2,B,3,C,95,USD,95,USD,Wire,0\n"
    )
    rows_1 = rows_0.replace(",0\n", ",1\n")
    df0 = load_clean(_write_raw_csv(tmp_path / "l0.csv", rows_0))
    df1 = load_clean(_write_raw_csv(tmp_path / "l1.csv", rows_1))
    f0 = compute_features(df0)
    f1 = compute_features(df1)
    assert "label" not in f0.columns and "y" not in f0.columns
    pd.testing.assert_frame_equal(f0, f1)
    y = account_labels(df1, f1.index)
    assert int(y.loc["2_B"]) == 1


def test_d5_csv_with_bom_and_repeated_header(tmp_path: Path) -> None:
    """T-D5: CSV encoded with UTF-8 BOM and repeated Account header parses cleanly."""
    csv_path = _write_raw_csv(
        tmp_path / "bom.csv",
        (
            "Timestamp,From Bank,Account,To Bank,Account,Amount Receiving,Receiving Currency,Amount Paid,Payment Currency,Payment Format,Is Laundering\n"
            "2022/09/01 10:00,10,A1,20,A2,420.5,USD,420.5,USD,Wire,0\n"
        ),
        encoding="utf-8-sig",
    )
    df = load_clean(csv_path)
    assert len(df) == 1
    assert df.iloc[0]["src"] == "10_A1"
    assert df.iloc[0]["dst"] == "20_A2"
