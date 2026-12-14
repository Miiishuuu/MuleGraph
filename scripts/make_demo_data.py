"""Generate synthetic IBM-AML-format demo dataset with planted laundering topologies."""

from __future__ import annotations

import argparse
import sys
from datetime import datetime, timedelta
from pathlib import Path

import numpy as np
import pandas as pd

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from core.config import DEMO_CSV_PATH

START_DT = datetime(2022, 9, 1, 0, 0)
FORMATS = ["ACH", "Wire", "Cheque", "Credit Card", "Cash"]


def _fmt_ts(dt: datetime) -> str:
    return dt.strftime("%Y/%m/%d %H:%M")


def _make_row(
    ts: datetime,
    src_bank: int,
    src_acc: str,
    dst_bank: int,
    dst_acc: str,
    amt: float,
    fmt: str,
    label: int,
) -> tuple[str, int, str, int, str, float, str, float, str, str, int]:
    rounded = round(float(amt), 2)
    return (
        _fmt_ts(ts),
        src_bank,
        src_acc,
        dst_bank,
        dst_acc,
        rounded,
        "US Dollar",
        rounded,
        "US Dollar",
        fmt,
        int(label),
    )


def generate_demo_csv(out_path: str | Path = DEMO_CSV_PATH, seed: int = 7) -> Path:
    """Create data/DEMO_Trans.csv with normal heavy-tailed activity and planted AML patterns."""
    rng = np.random.default_rng(seed)
    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)

    n_normal = 6000
    n_merchants = 25
    n_normal_tx = 45000

    banks = rng.integers(10, 50, size=n_normal)
    accs = [f"N{idx:05d}" for idx in range(n_normal)]
    m_banks = rng.integers(60, 80, size=n_merchants)
    m_accs = [f"M{idx:03d}" for idx in range(n_merchants)]

    # Heavy-tailed Pareto activity weights for normal accounts
    weights = rng.pareto(1.4, size=n_normal) + 0.2
    probs = weights / weights.sum()

    rows: list[tuple] = []

    # 1. Normal background traffic (~45,000 txs, ~35% to 25 merchants)
    src_indices = rng.choice(n_normal, size=n_normal_tx, p=probs)
    is_merchant = rng.random(n_normal_tx) < 0.35
    dst_norm = rng.choice(n_normal, size=n_normal_tx, p=probs)
    dst_merch = rng.integers(0, n_merchants, size=n_normal_tx)
    minutes_offset = rng.integers(0, 10 * 24 * 60, size=n_normal_tx)
    amounts = np.round(np.exp(rng.normal(5.0, 1.1, size=n_normal_tx)) + 15.0, 2)
    fmts = rng.choice(FORMATS, size=n_normal_tx, p=[0.35, 0.25, 0.15, 0.15, 0.10])

    for idx in range(n_normal_tx):
        s = int(src_indices[idx])
        if is_merchant[idx]:
            d = int(dst_merch[idx])
            d_bank, d_acc = int(m_banks[d]), m_accs[d]
        else:
            d = int(dst_norm[idx])
            if d == s:
                d = (d + 1) % n_normal
            d_bank, d_acc = int(banks[d]), accs[d]
        ts = START_DT + timedelta(minutes=int(minutes_offset[idx]))
        rows.append(
            _make_row(
                ts,
                int(banks[s]),
                accs[s],
                d_bank,
                d_acc,
                float(amounts[idx]),
                str(fmts[idx]),
                0,
            )
        )

    # Helper to create dedicated accounts for planted topologies
    acct_seq = 0

    def next_acc(prefix: str) -> tuple[int, str]:
        nonlocal acct_seq
        acct_seq += 1
        return int(80 + (acct_seq % 15)), f"{prefix}{acct_seq:05d}"

    def pick_window_start(is_test: bool) -> datetime:
        # Train window: days 0..3.6; Test window: days 6.2..9.6
        if not is_test:
            day_off = float(rng.uniform(0.15, 3.3))
        else:
            day_off = float(rng.uniform(6.35, 9.35))
        return START_DT + timedelta(days=day_off)

    # 2. 14 fan-out/fan-in rings (7 train, 7 test), 8-13 mules each
    for r_idx in range(14):
        base_t = pick_window_start(is_test=(r_idx >= 7))
        n_mules = int(rng.integers(8, 14))
        src_b, src_a = next_acc("RS")
        col_b, col_a = next_acc("RC")
        cash_b, cash_a = next_acc("RX")
        total_in = 0.0
        max_col_t = base_t
        for m in range(n_mules):
            mule_b, mule_a = next_acc("RM")
            amt = float(rng.uniform(2500.0, 9500.0))
            t1 = base_t + timedelta(minutes=int(rng.integers(1, 58)))
            rows.append(_make_row(t1, src_b, src_a, mule_b, mule_a, amt, "Wire", 1))
            fwd_ratio = float(rng.uniform(0.90, 0.99))
            fwd_amt = amt * fwd_ratio
            t2 = t1 + timedelta(minutes=int(rng.integers(3, 26)))
            rows.append(_make_row(t2, mule_b, mule_a, col_b, col_a, fwd_amt, "ACH", 1))
            total_in += fwd_amt
            if t2 > max_col_t:
                max_col_t = t2
        t_cash = max_col_t + timedelta(minutes=15)
        rows.append(_make_row(t_cash, col_b, col_a, cash_b, cash_a, total_in * 0.90, "Cash", 1))

    # 3. 9 cycles (A->B->C->A, 3 rounds, 2% decay per hop, 8 minutes apart)
    for c_idx in range(9):
        base_t = pick_window_start(is_test=(c_idx >= 4))
        nodes = [next_acc("CY") for _ in range(3)]
        amt = float(rng.uniform(4000.0, 12000.0))
        cur_t = base_t
        for _ in range(3):
            for h in range(3):
                u_b, u_a = nodes[h]
                v_b, v_a = nodes[(h + 1) % 3]
                rows.append(_make_row(cur_t, u_b, u_a, v_b, v_a, amt, "Wire", 1))
                amt *= 0.98
                cur_t += timedelta(minutes=8)

    # 4. 10 pass-through chains (5 accounts, 4 hops 12 minutes apart, 4 repeats, 3% decay per hop)
    for p_idx in range(10):
        base_t = pick_window_start(is_test=(p_idx >= 5))
        chain = [next_acc("PT") for _ in range(5)]
        for rep in range(4):
            amt = float(rng.uniform(3000.0, 8000.0))
            cur_t = base_t + timedelta(hours=rep * 2)
            for h in range(4):
                u_b, u_a = chain[h]
                v_b, v_a = chain[h + 1]
                rows.append(_make_row(cur_t, u_b, u_a, v_b, v_a, amt, "ACH", 1))
                amt *= 0.97
                cur_t += timedelta(minutes=12)

    # 5. 12 hard-negative "busy hubs" (14 random senders into one account within a day, label 0)
    for h_idx in range(12):
        base_t = pick_window_start(is_test=(h_idx >= 6))
        hub_b, hub_a = next_acc("HB")
        senders = rng.choice(n_normal, size=14, replace=False)
        for s_idx in senders:
            s = int(s_idx)
            t_s = base_t + timedelta(minutes=int(rng.integers(0, 12 * 60)))
            amt = float(rng.uniform(100.0, 1800.0))
            rows.append(_make_row(t_s, int(banks[s]), accs[s], hub_b, hub_a, amt, "ACH", 0))

    cols = [
        "Timestamp",
        "From Bank",
        "Account",
        "To Bank",
        "Account.1",
        "Amount Receiving",
        "Receiving Currency",
        "Amount Paid",
        "Payment Currency",
        "Payment Format",
        "Is Laundering",
    ]
    df = pd.DataFrame(rows, columns=cols)
    df = df.sort_values("Timestamp", kind="mergesort").reset_index(drop=True)
    # Write repeated "Account" header exactly matching IBM AML CSV format
    header_line = (
        "Timestamp,From Bank,Account,To Bank,Account,"
        "Amount Receiving,Receiving Currency,Amount Paid,Payment Currency,"
        "Payment Format,Is Laundering\n"
    )
    with out.open("w", encoding="utf-8", newline="") as f:
        f.write(header_line)
        df.to_csv(f, index=False, header=False, lineterminator="\n")

    share = 100.0 * float(df["Is Laundering"].mean())
    print(f"Wrote {out} | shape={df.shape} | laundering_share={share:.3f}%")
    return out


def main() -> None:
    parser = argparse.ArgumentParser(description="Generate MuleGraph synthetic IBM-AML demo CSV.")
    parser.add_argument("--out", default=str(DEMO_CSV_PATH), help="Output CSV path")
    parser.add_argument("--seed", type=int, default=7, help="NumPy random seed")
    args = parser.parse_args()
    generate_demo_csv(args.out, seed=args.seed)


if __name__ == "__main__":
    main()
