"""Graph motif and AML rule detectors (R1-R5)."""

from __future__ import annotations

from bisect import bisect_right
from collections import defaultdict
from typing import Any, Iterable

import networkx as nx
import pandas as pd

from core.config import (
    CYCLE_CANDIDATE_CAP,
    CYCLE_MAX_LEN,
    CYCLE_MAX_RESULTS,
    CYCLE_MIN_LEN,
    CYCLE_WINDOW_HOURS,
    FAN_IN_THRESHOLD,
    FAN_OUT_THRESHOLD,
    LOW_RETENTION_MIN_IN_CNT,
    LOW_RETENTION_RATIO_MAX,
    LOW_RETENTION_RATIO_MIN,
    PASSTHRU_MIN_COUNT,
    PASSTHRU_RATIO_MAX,
    PASSTHRU_RATIO_MIN,
    PASSTHRU_WINDOW_MIN,
    RULE_TX_ID_CAP,
)


def compute_passthru_matches(df: pd.DataFrame) -> pd.DataFrame:
    """Match incoming transfers to outgoing transfers within 30 min and 80-100% ratio."""
    if df.empty:
        return pd.DataFrame(columns=["acc", "t_in", "a_in", "tx_in", "t_out", "a_out", "tx_out"])

    inc = (
        df[["dst", "ts", "amt", "tx_id"]]
        .rename(columns={"dst": "acc", "ts": "t_in", "amt": "a_in", "tx_id": "tx_in"})
        .sort_values("t_in", kind="mergesort")
    )
    outg = (
        df[["src", "ts", "amt", "tx_id"]]
        .rename(columns={"src": "acc", "ts": "t_out", "amt": "a_out", "tx_id": "tx_out"})
        .sort_values("t_out", kind="mergesort")
    )
    matched = pd.merge_asof(
        inc,
        outg,
        left_on="t_in",
        right_on="t_out",
        by="acc",
        direction="forward",
        tolerance=pd.Timedelta(minutes=PASSTHRU_WINDOW_MIN),
    ).dropna(subset=["t_out"])
    if matched.empty:
        return matched
    ratio = matched["a_out"] / matched["a_in"]
    return matched.loc[(ratio > PASSTHRU_RATIO_MIN) & (ratio <= PASSTHRU_RATIO_MAX)].copy()


def _detect_local_rules(
    df: pd.DataFrame,
    candidate_set: set[str] | None = None,
) -> tuple[dict[str, list[dict[str, Any]]], pd.DataFrame]:
    """Detect strictly 1-hop account-local rules R1-R4 and return hits plus pass-through matches."""
    hits: dict[str, list[dict[str, Any]]] = defaultdict(list)
    if df.empty:
        return hits, pd.DataFrame()

    work = df
    if candidate_set is not None:
        work = df.loc[df["src"].isin(candidate_set) | df["dst"].isin(candidate_set)]
        if work.empty:
            return hits, pd.DataFrame()

    work_day = work["ts"].dt.floor("D")

    # R1: fan_in >= 10 distinct senders into one account in one calendar day
    r1_daily = (
        work.assign(tx_day=work_day)
        .groupby(["dst", "tx_day"], sort=False)
        .agg(n_senders=("src", "nunique"), tx_ids=("tx_id", lambda s: list(s[:RULE_TX_ID_CAP])))
        .reset_index()
    )
    r1_hits = r1_daily.loc[r1_daily["n_senders"] >= FAN_IN_THRESHOLD]
    if candidate_set is not None:
        r1_hits = r1_hits.loc[r1_hits["dst"].isin(candidate_set)]
    if not r1_hits.empty:
        r1_peak = r1_hits.sort_values("n_senders", ascending=False).drop_duplicates("dst")
        for row in r1_peak.itertuples(index=False):
            n = int(row.n_senders)
            day_str = pd.Timestamp(row.tx_day).strftime("%Y-%m-%d")
            sev = 3 if n >= 20 else (2 if n >= 14 else 1)
            hits[str(row.dst)].append(
                {
                    "rule": "R1_fan_in",
                    "severity": sev,
                    "detail": f"Received from {n} distinct accounts on {day_str}",
                    "tx_ids": [int(x) for x in row.tx_ids[:RULE_TX_ID_CAP]],
                }
            )

    # R2: fan_out >= 10 distinct receivers from one account in one calendar day
    r2_daily = (
        work.assign(tx_day=work_day)
        .groupby(["src", "tx_day"], sort=False)
        .agg(n_receivers=("dst", "nunique"), tx_ids=("tx_id", lambda s: list(s[:RULE_TX_ID_CAP])))
        .reset_index()
    )
    r2_hits = r2_daily.loc[r2_daily["n_receivers"] >= FAN_OUT_THRESHOLD]
    if candidate_set is not None:
        r2_hits = r2_hits.loc[r2_hits["src"].isin(candidate_set)]
    if not r2_hits.empty:
        r2_peak = r2_hits.sort_values("n_receivers", ascending=False).drop_duplicates("src")
        for row in r2_peak.itertuples(index=False):
            n = int(row.n_receivers)
            day_str = pd.Timestamp(row.tx_day).strftime("%Y-%m-%d")
            sev = 3 if n >= 20 else (2 if n >= 14 else 1)
            hits[str(row.src)].append(
                {
                    "rule": "R2_fan_out",
                    "severity": sev,
                    "detail": f"Sent to {n} distinct accounts on {day_str}",
                    "tx_ids": [int(x) for x in row.tx_ids[:RULE_TX_ID_CAP]],
                }
            )

    # R3: pass_through >= 3 matches within 30 min at 80-100%
    pt = compute_passthru_matches(work)
    if not pt.empty:
        pt_grp = pt.groupby("acc", sort=False)
        for acc, grp in pt_grp:
            acc_str = str(acc)
            if candidate_set is not None and acc_str not in candidate_set:
                continue
            cnt = int(len(grp))
            if cnt >= PASSTHRU_MIN_COUNT:
                tx_ids: list[int] = []
                for row in grp.head(RULE_TX_ID_CAP // 2).itertuples(index=False):
                    tx_ids.append(int(row.tx_in))
                    tx_ids.append(int(row.tx_out))
                sev = 3 if cnt >= 6 else 2
                hits[acc_str].append(
                    {
                        "rule": "R3_pass_through",
                        "severity": sev,
                        "detail": f"Forwarded 80-100% of incoming money within 30 minutes, {cnt} times",
                        "tx_ids": tx_ids[:RULE_TX_ID_CAP],
                    }
                )

    # R4: low_retention: out_sum / (in_sum + 1) in (0.8, 1.0] and in_cnt >= 5
    in_agg = work.groupby("dst", sort=False).agg(in_cnt=("amt", "count"), in_sum=("amt", "sum"))
    out_agg = work.groupby("src", sort=False).agg(out_sum=("amt", "sum"))
    joined = in_agg.join(out_agg, how="left").fillna({"out_sum": 0.0})
    ratio = joined["out_sum"] / (joined["in_sum"] + 1.0)
    r4 = joined.loc[
        (joined["in_cnt"] >= LOW_RETENTION_MIN_IN_CNT)
        & (ratio > LOW_RETENTION_RATIO_MIN)
        & (ratio <= LOW_RETENTION_RATIO_MAX)
    ]
    if not r4.empty:
        r4_accs = set(r4.index.astype(str))
        if candidate_set is not None:
            r4_accs &= candidate_set
        if r4_accs:
            tx_lookup = (
                work.loc[work["src"].isin(r4_accs) | work["dst"].isin(r4_accs)]
                .sort_values("ts", ascending=False)
            )
            for acc_str in sorted(r4_accs):
                row_vals = r4.loc[acc_str]
                in_sum = float(row_vals["in_sum"])
                out_sum = float(row_vals["out_sum"])
                in_cnt = int(row_vals["in_cnt"])
                pct = 100.0 * out_sum / max(in_sum, 1.0)
                acc_tx = tx_lookup.loc[
                    (tx_lookup["src"] == acc_str) | (tx_lookup["dst"] == acc_str),
                    "tx_id",
                ].head(RULE_TX_ID_CAP)
                hits[acc_str].append(
                    {
                        "rule": "R4_low_retention",
                        "severity": 3 if in_cnt >= 10 else 2,
                        "detail": (
                            f"Low fund retention: forwarded {pct:.1f}% across {in_cnt} incoming "
                            f"transfers (${out_sum:,.2f} of ${in_sum:,.2f})"
                        ),
                        "tx_ids": [int(x) for x in acc_tx.tolist()],
                    }
                )

    return hits, pt


def _find_increasing_cycle_txs(
    cycle: list[str],
    edge_events: dict[tuple[str, str], list[tuple[int, int]]],
    max_delta_ns: int,
) -> list[int] | None:
    """Return cycle tx_ids if there is a time-increasing traversal within max_delta_ns."""
    k = len(cycle)
    for start in range(k):
        ordered_edges = [
            (cycle[(start + i) % k], cycle[(start + i + 1) % k]) for i in range(k)
        ]
        first_events = edge_events.get(ordered_edges[0])
        if not first_events:
            continue
        for t0, tx0 in first_events:
            chosen = [tx0]
            cur_t = t0
            ok = True
            for edge in ordered_edges[1:]:
                evs = edge_events.get(edge)
                if not evs:
                    ok = False
                    break
                # Find earliest event strictly after cur_t
                idx = bisect_right(evs, (cur_t, float("inf")))  # type: ignore[arg-type]
                if idx >= len(evs):
                    ok = False
                    break
                next_t, next_tx = evs[idx]
                if next_t - t0 > max_delta_ns:
                    ok = False
                    break
                cur_t = next_t
                chosen.append(next_tx)
            if ok:
                return chosen
    return None


def _bounded_cycles(graph: nx.DiGraph, max_len: int, max_cycles: int) -> list[list[str]]:
    """Enumerate directed simple cycles of length 3..max_len up to max_cycles."""
    cycles: list[list[str]] = []
    try:
        gen = nx.simple_cycles(graph, length_bound=max_len)
        for cyc in gen:
            if CYCLE_MIN_LEN <= len(cyc) <= max_len:
                cycles.append(cyc)
                if len(cycles) >= max_cycles:
                    break
        return cycles
    except TypeError:
        # Fallback bounded DFS for older NetworkX versions
        nodes = sorted(graph.nodes())
        for start in nodes:
            stack: list[tuple[str, list[str]]] = [(start, [start])]
            while stack:
                curr, path = stack.pop()
                for nbr in graph.successors(curr):
                    if nbr == start and len(path) >= CYCLE_MIN_LEN:
                        cycles.append(path[:])
                        if len(cycles) >= max_cycles:
                            return cycles
                    elif nbr > start and nbr not in path and len(path) < max_len:
                        stack.append((nbr, path + [nbr]))
        return cycles


def detect_motifs(
    window_df: pd.DataFrame,
    candidates: Iterable[str] | None = None,
) -> dict[str, list[dict[str, Any]]]:
    """Detect rules R1-R5 on window_df, returning per-account motif hits."""
    candidate_set = {str(c) for c in candidates} if candidates is not None else None
    hits, _ = _detect_local_rules(window_df, candidate_set=candidate_set)
    if window_df.empty:
        return dict(hits)

    # R5: cycle detection on subgraph of candidate accounts (R1-R4, capped at 300) + 1-hop neighbours
    seed_accs = sorted(hits.keys())[:CYCLE_CANDIDATE_CAP]
    if candidate_set is not None:
        merged = sorted(set(seed_accs) | candidate_set)[:CYCLE_CANDIDATE_CAP]
        seed_accs = merged
    elif not seed_accs:
        # Fallback for small test inputs without R1-R4 triggers: accounts with both in and out activity
        mutual = set(window_df["src"]).intersection(set(window_df["dst"]))
        seed_accs = sorted(str(a) for a in mutual)[:CYCLE_CANDIDATE_CAP]

    if not seed_accs:
        return dict(hits)

    seed_set = set(seed_accs)
    touching = window_df.loc[window_df["src"].isin(seed_set) | window_df["dst"].isin(seed_set)]
    if touching.empty:
        return dict(hits)

    sub_nodes = set(touching["src"]).union(set(touching["dst"]))
    sub_df = window_df.loc[window_df["src"].isin(sub_nodes) & window_df["dst"].isin(sub_nodes)]
    if sub_df.empty:
        return dict(hits)

    sub_g = nx.DiGraph()
    edges_unique = sub_df[["src", "dst"]].drop_duplicates()
    sub_g.add_edges_from(edges_unique.itertuples(index=False, name=None))

    edge_events: dict[tuple[str, str], list[tuple[int, int]]] = defaultdict(list)
    ts_ns = sub_df["ts"].astype("int64")
    for src, dst, t_val, tx_id in zip(
        sub_df["src"], sub_df["dst"], ts_ns, sub_df["tx_id"]
    ):
        edge_events[(str(src), str(dst))].append((int(t_val), int(tx_id)))
    for evs in edge_events.values():
        evs.sort(key=lambda item: item[0])

    max_delta_ns = int(pd.Timedelta(hours=CYCLE_WINDOW_HOURS).value)
    cycles = _bounded_cycles(sub_g, CYCLE_MAX_LEN, CYCLE_MAX_RESULTS)

    cycle_hits_by_acc: dict[str, tuple[int, list[int], list[str]]] = {}
    for cyc in cycles:
        tx_ids = _find_increasing_cycle_txs(cyc, edge_events, max_delta_ns)
        if not tx_ids:
            continue
        for acc in cyc:
            if candidate_set is not None and acc not in candidate_set:
                continue
            prev = cycle_hits_by_acc.get(acc)
            if prev is None:
                cycle_hits_by_acc[acc] = (1, list(tx_ids), list(cyc))
            else:
                cnt, existing_tx, sample_cyc = prev
                combined_tx = (existing_tx + tx_ids)[:RULE_TX_ID_CAP]
                cycle_hits_by_acc[acc] = (cnt + 1, combined_tx, sample_cyc)

    for acc, (cnt, tx_ids, sample_cyc) in cycle_hits_by_acc.items():
        path_str = " -> ".join(sample_cyc + [sample_cyc[0]])
        hits[acc].append(
            {
                "rule": "R5_cycle",
                "severity": 3,
                "detail": f"Involved in {cnt} directed {len(sample_cyc)}-hop cycle(s) within 6 hours ({path_str})",
                "tx_ids": tx_ids[:RULE_TX_ID_CAP],
            }
        )

    return dict(hits)
