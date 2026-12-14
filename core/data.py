"""Data loading, cleaning, chronological sorting, time-window splitting, and label extraction."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd

from core.config import TRAIN_TEST_SPLIT_FRAC

_USECOLS = [0, 1, 2, 3, 4, 7, 9, 10]
_COL_NAMES = ["ts", "from_bank", "from_acc", "to_bank", "to_acc", "amt", "fmt", "label"]
_RAW_DTYPES = {
    0: "string",
    1: "string",
    2: "string",
    3: "string",
    4: "string",
    7: "string",
    9: "string",
    10: "string",
}


def normalize_ts_series(series: pd.Series) -> pd.Series:
    """Normalize a timestamp series to nanosecond-resolution UTC datetimes."""
    parsed = pd.to_datetime(series, utc=True, errors="coerce")
    return parsed.astype("datetime64[ns, UTC]")


def load_clean(
    path: str | Path,
    days: float | None = None,
    max_rows: int | None = None,
) -> pd.DataFrame:
    """Load an IBM-AML-format CSV, clean invalid/self-transfer rows, and sort stably by timestamp."""
    csv_path = Path(path)
    if not csv_path.exists():
        raise FileNotFoundError(f"CSV file not found: {csv_path}")

    df = pd.read_csv(
        csv_path,
        header=0,
        usecols=_USECOLS,
        names=_COL_NAMES,
        dtype=_RAW_DTYPES,
        nrows=max_rows,
        encoding="utf-8-sig",
        low_memory=False,
    )

    df["ts"] = pd.to_datetime(df["ts"], format="%Y/%m/%d %H:%M", errors="coerce", utc=True)
    df["ts"] = df["ts"].astype("datetime64[ns, UTC]")
    df["amt"] = pd.to_numeric(df["amt"], errors="coerce")
    df["label"] = pd.to_numeric(df["label"], errors="coerce")

    req_cols = ["ts", "from_bank", "from_acc", "to_bank", "to_acc", "amt", "label"]
    df = df.dropna(subset=req_cols).copy()

    for col in ("from_bank", "from_acc", "to_bank", "to_acc"):
        df[col] = df[col].astype(str).str.strip()

    valid_ids = (
        (df["from_bank"] != "")
        & (df["from_acc"] != "")
        & (df["to_bank"] != "")
        & (df["to_acc"] != "")
    )
    df = df.loc[valid_ids].copy()

    df["src"] = df["from_bank"] + "_" + df["from_acc"]
    df["dst"] = df["to_bank"] + "_" + df["to_acc"]
    df = df.loc[(df["src"] != df["dst"]) & (df["amt"] > 0)].copy()

    df["amt"] = df["amt"].astype(np.float64)
    df["label"] = (df["label"].astype(np.int64) > 0).astype(np.int64)
    df["fmt"] = df["fmt"].fillna("Wire").astype(str).str.strip()
    df.loc[df["fmt"] == "", "fmt"] = "Wire"

    df = df.sort_values("ts", kind="mergesort").reset_index(drop=True)

    if days is not None and len(df) > 0:
        t_min = df["ts"].min()
        cutoff = t_min + pd.Timedelta(days=float(days))
        df = df.loc[df["ts"] <= cutoff].reset_index(drop=True)

    df["tx_id"] = np.arange(1, len(df) + 1, dtype=np.int64)
    return df[["tx_id", "ts", "src", "dst", "amt", "fmt", "label"]]


def window_split(
    df: pd.DataFrame,
    frac: float = TRAIN_TEST_SPLIT_FRAC,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Split a time-ordered dataframe into equal-length, non-overlapping train and test windows."""
    if df.empty:
        return df.copy(), df.copy()
    t_min = df["ts"].min()
    t_max = df["ts"].max()
    length = (t_max - t_min) * float(frac)
    train_df = df.loc[df["ts"] < t_min + length].copy()
    test_df = df.loc[df["ts"] >= t_max - length].copy()
    return train_df, test_df


def account_labels(df: pd.DataFrame, index: pd.Index) -> pd.Series:
    """Compute binary account labels (1 if involved in any laundering transaction in df)."""
    if df.empty or len(index) == 0:
        return pd.Series(np.zeros(len(index), dtype=np.int64), index=index, name="y")
    pos = df.loc[df["label"] == 1, ["src", "dst"]]
    if pos.empty:
        return pd.Series(np.zeros(len(index), dtype=np.int64), index=index, name="y")
    pos_accs = pd.Index(pos["src"]).union(pd.Index(pos["dst"]))
    y = pd.Series(index.isin(pos_accs).astype(np.int64), index=index, name="y")
    return y
