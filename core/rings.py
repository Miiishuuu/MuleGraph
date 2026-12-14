"""Connected-component ring builder and topology classifier."""

from __future__ import annotations

import hashlib
from typing import Any

import networkx as nx
import pandas as pd


def _classify_ring_shape(
    accounts: list[str],
    internal_edges: pd.DataFrame,
    rule_hits: dict[str, list[dict[str, Any]]] | None,
) -> str:
    if rule_hits:
        rules_seen: set[str] = set()
        for acc in accounts:
            for hit in rule_hits.get(acc, []):
                rules_seen.add(str(hit.get("rule", "")))
        has_cycle = "R5_cycle" in rules_seen
        has_fan = "R1_fan_in" in rules_seen or "R2_fan_out" in rules_seen
        has_pt = "R3_pass_through" in rules_seen or "R4_low_retention" in rules_seen
        if has_cycle and not has_fan:
            return "cycle"
        if has_fan and not has_cycle:
            return "fan-out/fan-in"
        if has_pt and not has_fan and not has_cycle:
            return "pass-through chain"
        if len(rules_seen) >= 2:
            return "mixed"

    # Structural fallback when rule hits are absent or inconclusive
    dg = nx.DiGraph()
    for row in internal_edges[["src", "dst"]].drop_duplicates().itertuples(index=False):
        dg.add_edge(str(row.src), str(row.dst))
    try:
        next(nx.simple_cycles(dg, length_bound=4))
        has_dir_cycle = True
    except StopIteration:
        has_dir_cycle = False
    except TypeError:
        has_dir_cycle = not nx.is_directed_acyclic_graph(dg)

    max_in = max((dg.in_degree(n) for n in dg.nodes()), default=0)
    max_out = max((dg.out_degree(n) for n in dg.nodes()), default=0)
    if has_dir_cycle and max_in < 3 and max_out < 3:
        return "cycle"
    if max_in >= 3 or max_out >= 3:
        return "fan-out/fan-in"
    if len(accounts) >= 4:
        return "pass-through chain"
    return "mixed"


def build_rings(
    scores: pd.DataFrame,
    edges: pd.DataFrame,
    top_k: int = 200,
    min_size: int = 3,
    rule_hits: dict[str, list[dict[str, Any]]] | None = None,
) -> list[dict[str, Any]]:
    """Cluster top_k risky accounts into connected components of size >= min_size."""
    if scores.empty or edges.empty or top_k <= 0:
        return []

    work_scores = scores.copy()
    if "acc" in work_scores.columns:
        work_scores = work_scores.set_index("acc")
    work_scores.index = work_scores.index.astype(str)

    top_df = work_scores.sort_values("risk", ascending=False, kind="mergesort").head(int(top_k))
    top_set = set(top_df.index)
    if not top_set:
        return []

    internal = edges.loc[edges["src"].isin(top_set) & edges["dst"].isin(top_set)]
    if internal.empty:
        return []

    ug = nx.Graph()
    for row in internal[["src", "dst"]].drop_duplicates().itertuples(index=False):
        ug.add_edge(str(row.src), str(row.dst))

    raw_rings: list[dict[str, Any]] = []
    for comp in nx.connected_components(ug):
        if len(comp) < int(min_size):
            continue
        accs = sorted(str(a) for a in comp)
        acc_set = set(accs)
        comp_edges = internal.loc[internal["src"].isin(acc_set) & internal["dst"].isin(acc_set)]
        comp_scores = top_df.loc[accs]

        risk_vals = comp_scores["risk"].astype(float)
        risk_sum = float(risk_vals.sum())
        risk_mean = float(risk_vals.mean())
        amount = float(comp_edges["amt"].sum()) if not comp_edges.empty else 0.0

        if "y" in comp_scores.columns:
            y_valid = comp_scores["y"].dropna()
            gt_share = float(y_valid.astype(float).mean()) if len(y_valid) > 0 else 0.0
        else:
            gt_share = 0.0

        shape = _classify_ring_shape(accs, comp_edges, rule_hits)
        ring_key = hashlib.sha1(",".join(accs).encode("utf-8")).hexdigest()[:16]
        summary = (
            f"{shape.capitalize()} cluster of {len(accs)} accounts transferring "
            f"${amount:,.2f} internally (mean risk {risk_mean:.2f})."
        )

        raw_rings.append(
            {
                "accounts": accs,
                "size": len(accs),
                "risk_sum": round(risk_sum, 4),
                "risk_mean": round(risk_mean, 4),
                "amount": round(amount, 2),
                "shape": shape,
                "summary": summary,
                "ground_truth_share": round(gt_share, 4),
                "ring_key": ring_key,
            }
        )

    raw_rings.sort(key=lambda r: (r["risk_sum"], r["amount"]), reverse=True)
    for idx, ring in enumerate(raw_rings, start=1):
        ring["id"] = idx
    return raw_rings
