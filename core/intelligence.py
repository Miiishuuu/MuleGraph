"""Deep account intelligence, hop-by-hop ring traversal, and grounded investigation assistant."""

from __future__ import annotations

import re
from collections import deque
from typing import Any, Protocol

import networkx as nx
import numpy as np
import pandas as pd
import xgboost as xgb

from core.config import DEFAULT_K, DEFAULT_MIN_RING_SIZE, FEATURE_NAMES, risk_band
from core.explain import explain_account
from core.rules import detect_motifs
from core.security import clean_text, json_safe


class LLMProvider(Protocol):
    """Interface stub for future external LLM integration."""

    name: str

    def generate(self, prompt: str, context: dict[str, Any]) -> str: ...


def _priority_for_risk(risk: float) -> str:
    if risk >= 0.9:
        return "CRITICAL"
    if risk >= 0.8:
        return "HIGH"
    if risk >= 0.5:
        return "MEDIUM"
    return "LOW"


def _effective_account_status(acc: str, risk: float, threshold: float, status_row: dict[str, Any] | None) -> str:
    if status_row and status_row.get("updated_at"):
        return str(status_row["status"])
    return "Flagged" if risk >= threshold else "Normal"


def _compute_pagerank_pure(dg: nx.DiGraph, damping: float = 0.85, max_iter: int = 30) -> dict[str, float]:
    nodes = list(dg.nodes())
    n = len(nodes)
    if n == 0:
        return {}
    pr = {u: 1.0 / n for u in nodes}
    out_deg = {u: dg.out_degree(u) for u in nodes}
    for _ in range(max_iter):
        sink_sum = sum(pr[u] for u in nodes if out_deg[u] == 0)
        base = (1.0 - damping) / n + damping * sink_sum / n
        nxt: dict[str, float] = {}
        for v in nodes:
            in_sum = sum(pr[u] / out_deg[u] for u in dg.predecessors(v) if out_deg[u] > 0)
            nxt[v] = base + damping * in_sum
        pr = nxt
    return pr


def compute_account_deep_profile(engine: Any, acc: str) -> dict[str, Any] | None:
    """Compute comprehensive behavioural, centrality, counterparty, and governance profile for an account."""
    with engine._lock:
        settings = engine.db.get_settings()
        threshold = float(settings.get("alert_threshold", 0.70))
        ck = (engine._version, acc, round(threshold, 4))
        if ck in engine._account_deep_cache:
            return engine._account_deep_cache[ck]
        scores_df = engine._get_merged_scores()
        if acc not in scores_df.index:
            return None
        row = scores_df.loc[acc]
        w = engine._window_df
        acc_tx = w.loc[(w["src"] == acc) | (w["dst"] == acc)].copy() if not w.empty else pd.DataFrame()
        hits = (detect_motifs(acc_tx, candidates={acc}) if not acc_tx.empty else {}).get(acc, []) or engine._batch_rule_hits.get(acc, [])
        feat_vals = {col: float(row[col]) for col in FEATURE_NAMES if col in row}
        if engine._booster is not None:
            vec = np.asarray([[feat_vals.get(col, 0.0) for col in FEATURE_NAMES]], dtype=np.float32)
            contribs = engine._booster.predict(xgb.DMatrix(vec, feature_names=FEATURE_NAMES), pred_contribs=True)[0]
        else:
            contribs = None
        reasons = explain_account(acc, feat_vals, hits, contribs)
        risk = float(row["risk"])

        in_df = acc_tx.loc[acc_tx["dst"] == acc] if not acc_tx.empty else pd.DataFrame()
        out_df = acc_tx.loc[acc_tx["src"] == acc] if not acc_tx.empty else pd.DataFrame()
        in_cnt, out_cnt = int(len(in_df)), int(len(out_df))
        in_sum = float(in_df["amt"].sum()) if in_cnt else float(feat_vals.get("in_sum", 0.0))
        out_sum = float(out_df["amt"].sum()) if out_cnt else float(feat_vals.get("out_sum", 0.0))
        all_amts = acc_tx["amt"].astype(float) if not acc_tx.empty else pd.Series(dtype=float)

        first_ts = json_safe(acc_tx["ts"].min()) if not acc_tx.empty else None
        last_ts = json_safe(acc_tx["ts"].max()) if not acc_tx.empty else None
        span_hours = 1.0
        if not acc_tx.empty:
            delta_h = (pd.Timestamp(acc_tx["ts"].max()) - pd.Timestamp(acc_tx["ts"].min())).total_seconds() / 3600.0
            span_hours = max(delta_h, 1.0)
        tx_freq_hr = round((in_cnt + out_cnt) / span_hours, 3) if not acc_tx.empty else 0.0
        retention_ratio = round(max(0.0, (in_sum - out_sum) / in_sum), 4) if in_sum > 0 else None
        passthru_ratio = round(min(1.0, out_sum / in_sum), 4) if in_sum > 0 else None
        in_out_ratio = round(in_sum / out_sum, 4) if out_sum > 0 else None

        senders: list[dict[str, Any]] = []
        receivers: list[dict[str, Any]] = []
        cps: list[dict[str, Any]] = []
        if not acc_tx.empty:
            in_cp = in_df.groupby("src").agg(cnt=("amt", "count"), amt=("amt", "sum"), last_ts=("ts", "max")) if not in_df.empty else pd.DataFrame()
            out_cp = out_df.groupby("dst").agg(cnt=("amt", "count"), amt=("amt", "sum"), last_ts=("ts", "max")) if not out_df.empty else pd.DataFrame()
            for cp, r in in_cp.iterrows():
                cp_s = str(cp)
                cp_risk = engine._current_risk(cp_s)
                senders.append({"acc": cp_s, "cnt": int(r["cnt"]), "amt": round(float(r["amt"]), 2), "last_ts": json_safe(r["last_ts"]), "risk": round(cp_risk, 4), "suspicious": cp_risk >= threshold})
            for cp, r in out_cp.iterrows():
                cp_s = str(cp)
                cp_risk = engine._current_risk(cp_s)
                receivers.append({"acc": cp_s, "cnt": int(r["cnt"]), "amt": round(float(r["amt"]), 2), "last_ts": json_safe(r["last_ts"]), "risk": round(cp_risk, 4), "suspicious": cp_risk >= threshold})
            senders.sort(key=lambda x: x["amt"], reverse=True)
            receivers.sort(key=lambda x: x["amt"], reverse=True)

            for cp in set(in_cp.index if not in_cp.empty else []).union(set(out_cp.index if not out_cp.empty else [])):
                cp_s = str(cp)
                o_c, o_s = (int(out_cp.loc[cp_s, "cnt"]), float(out_cp.loc[cp_s, "amt"])) if not out_cp.empty and cp_s in out_cp.index else (0, 0.0)
                i_c, i_s = (int(in_cp.loc[cp_s, "cnt"]), float(in_cp.loc[cp_s, "amt"])) if not in_cp.empty and cp_s in in_cp.index else (0, 0.0)
                cp_risk = engine._current_risk(cp_s)
                cps.append({"acc": cp_s, "out_cnt": o_c, "out_sum": round(o_s, 2), "in_cnt": i_c, "in_sum": round(i_s, 2), "total_amt": round(o_s + i_s, 2), "risk": round(cp_risk, 4), "suspicious": cp_risk >= threshold})
            cps.sort(key=lambda c: c["total_amt"], reverse=True)

        # Bounded 2-hop ego graph for centrality metrics
        deg_cent, betw_cent, pr_val, max_hops = 0.0, 0.0, 0.0, 0
        if not w.empty and not acc_tx.empty:
            one_hop = {acc} | {s["acc"] for s in senders[:40]} | {r["acc"] for r in receivers[:40]}
            ego_tx = w.loc[w["src"].isin(one_hop) & w["dst"].isin(one_hop)].head(600)
            if not ego_tx.empty:
                dg = nx.DiGraph()
                for t in ego_tx[["src", "dst"]].drop_duplicates().itertuples(index=False):
                    dg.add_edge(str(t.src), str(t.dst))
                if acc in dg:
                    n_nodes = max(dg.number_of_nodes() - 1, 1)
                    deg_cent = round((dg.in_degree(acc) + dg.out_degree(acc)) / (2.0 * n_nodes), 4)
                    bc = nx.betweenness_centrality(dg, k=min(25, dg.number_of_nodes()), normalized=True) if dg.number_of_nodes() > 25 else nx.betweenness_centrality(dg, normalized=True)
                    betw_cent = round(float(bc.get(acc, 0.0)), 4)
                    pr_map = _compute_pagerank_pure(dg)
                    pr_val = round(float(pr_map.get(acc, 0.0)), 4)
                    lengths = nx.single_source_shortest_path_length(dg, acc, cutoff=6)
                    max_hops = max(lengths.values(), default=0)

        rings_all = engine.rings(k=DEFAULT_K, min_size=DEFAULT_MIN_RING_SIZE)
        linked_rings = [{"id": r["id"], "ring_code": f"MR-{r['id']:03d}", "size": r["size"], "shape": r["shape"], "risk_mean": r["risk_mean"], "amount": r["amount"]} for r in rings_all if acc in r["accounts"]]
        status_row = engine.db.get_account_status(acc)
        eff_status = _effective_account_status(acc, risk, threshold, status_row)
        freezes = engine.db.list_freeze_recommendations(acc=acc, limit=10)
        acc_alerts = [a for a in engine.get_alerts() if a.get("acc") == acc][:10]

        out_prof = json_safe({
            "acc": acc,
            "risk": round(risk, 4),
            "risk_pct": round(risk * 100.0, 1),
            "risk_xgb": round(float(row.get("risk_xgb", risk)), 4),
            "risk_sage": row.get("risk_sage"),
            "band": risk_band(risk),
            "priority": _priority_for_risk(risk),
            "threshold": threshold,
            "flagged_by_threshold": risk >= threshold,
            "detection_status": eff_status,
            "status_record": status_row,
            "first_ts": first_ts,
            "last_ts": last_ts,
            "rule_score": int(round(feat_vals.get("rule_score", 0))),
            "features": feat_vals,
            "rules": hits,
            "reasons": reasons,
            "summary": {
                "in_cnt": in_cnt,
                "out_cnt": out_cnt,
                "in_sum": round(in_sum, 2),
                "out_sum": round(out_sum, 2),
                "net_retained": round(in_sum - out_sum, 2),
                "unique_senders": len(senders),
                "unique_receivers": len(receivers),
                "avg_tx_amt": round(float(all_amts.mean()), 2) if not all_amts.empty else 0.0,
                "max_tx_amt": round(float(all_amts.max()), 2) if not all_amts.empty else 0.0,
            },
            "behaviour": {
                "fan_in_day": int(round(feat_vals.get("fan_in_day", 0))),
                "fan_out_day": int(round(feat_vals.get("fan_out_day", 0))),
                "passthru_cnt": int(round(feat_vals.get("passthru_cnt", 0))),
                "passthru_ratio": passthru_ratio,
                "retention_ratio": retention_ratio,
                "in_out_ratio": in_out_ratio,
                "tx_frequency_per_hr": tx_freq_hr,
                "burst_hr": int(round(feat_vals.get("burst_hr", 0))),
                "max_hops_reachable": max_hops,
                "degree_centrality": deg_cent,
                "betweenness_centrality": betw_cent,
                "pagerank": pr_val,
                "centrality_disclaimer": "Centrality scores reflect local subnetwork topology and alone do not establish fraudulent intent.",
            },
            "senders": senders[:25],
            "receivers": receivers[:25],
            "connected_suspicious": [c for c in cps if c["suspicious"]][:20],
            "top_counterparties": cps[:15],
            "linked_rings": linked_rings,
            "ring_id": linked_rings[0]["id"] if linked_rings else None,
            "freeze_recommendations": freezes,
            "alerts": acc_alerts,
        })
        engine._account_deep_cache[ck] = out_prof
        return out_prof


def _compute_hop_frames(ring_accs: set[str], internal_tx: pd.DataFrame) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, str]]:
    """Compute true graph-traversal hop numbers and step-by-step time machine frames."""
    if internal_tx.empty:
        return [], [], {a: "Participant (Insufficient Internal Transfers)" for a in sorted(ring_accs)}

    ordered = internal_tx.sort_values("ts", kind="mergesort").reset_index(drop=True)
    in_deg = {a: 0 for a in ring_accs}
    out_deg = {a: 0 for a in ring_accs}
    adj: dict[str, list[int]] = {a: [] for a in ring_accs}
    rows = ordered.to_dict("records")
    for idx, r in enumerate(rows):
        s, d = str(r["src"]), str(r["dst"])
        out_deg[s] = out_deg.get(s, 0) + 1
        in_deg[d] = in_deg.get(d, 0) + 1
        adj.setdefault(s, []).append(idx)

    # Seed accounts: pure internal sources (in_deg == 0 and out_deg > 0); fallback earliest senders
    seed_accounts = [a for a in sorted(ring_accs) if in_deg.get(a, 0) == 0 and out_deg.get(a, 0) > 0]
    if not seed_accounts:
        earliest_src = str(rows[0]["src"])
        seed_accounts = [earliest_src]

    # BFS over edges respecting non-decreasing timestamp after arrival when seeded
    edge_hop: dict[int, int] = {}
    node_arrival_ts: dict[str, pd.Timestamp] = {a: pd.Timestamp(rows[0]["ts"]) for a in seed_accounts}
    frontier = set(seed_accounts)
    visited_nodes = set(seed_accounts)
    hop = 1
    while frontier and len(edge_hop) < len(rows) and hop <= 12:
        next_frontier: set[str] = set()
        hop_edges: list[int] = []
        for u in sorted(frontier):
            arr = node_arrival_ts.get(u)
            for idx in adj.get(u, []):
                if idx in edge_hop:
                    continue
                r = rows[idx]
                t_val = pd.Timestamp(r["ts"])
                if arr is not None and t_val < arr and u not in seed_accounts:
                    continue
                edge_hop[idx] = hop
                hop_edges.append(idx)
                v = str(r["dst"])
                if v not in visited_nodes:
                    visited_nodes.add(v)
                    next_frontier.add(v)
                    node_arrival_ts[v] = t_val
        if not hop_edges:
            break
        frontier = next_frontier
        hop += 1

    # Assign any remaining chronological edges (e.g. cyclic repeats or late splits)
    max_assigned = max(edge_hop.values(), default=0)
    remaining = [i for i in range(len(rows)) if i not in edge_hop]
    if remaining:
        rem_hop = max(1, max_assigned + 1 if max_assigned > 0 else 1)
        for i in remaining:
            edge_hop[i] = rem_hop

    # Infer structural roles cleanly: source (green), mule (purple), collector (red)
    inferred_roles: dict[str, str] = {}
    role_codes: dict[str, str] = {}
    for a in sorted(ring_accs):
        i_d, o_d = in_deg.get(a, 0), out_deg.get(a, 0)
        if i_d == 0 and o_d > 0:
            inferred_roles[a] = "Source Account"
            role_codes[a] = "source"
        elif (i_d > 0 and o_d == 0) or (i_d >= 3 and o_d <= 2):
            inferred_roles[a] = "Collector / Destination" if (i_d > 0 and o_d == 0) else "Collector / Consolidator"
            role_codes[a] = "collector"
        else:
            inferred_roles[a] = "Mule / Intermediary"
            role_codes[a] = "mule"

    tx_list: list[dict[str, Any]] = []
    by_hop: dict[int, list[dict[str, Any]]] = {}
    for idx, r in enumerate(rows):
        h = edge_hop[idx]
        tx_id_val = int(r.get("tx_id") or (idx + 1))
        item = {
            "tx_id": tx_id_val,
            "edge_id": f"e:{tx_id_val}:{idx + 1}",
            "ts": json_safe(r["ts"]),
            "src": str(r["src"]),
            "dst": str(r["dst"]),
            "amt": round(float(r["amt"]), 2),
            "fmt": str(r.get("fmt") or "Wire"),
            "hop": int(h),
        }
        tx_list.append(item)
        by_hop.setdefault(int(h), []).append(item)

    frames: list[dict[str, Any]] = []
    cum_amt = 0.0
    accs_so_far: set[str] = set()
    edge_ids_so_far: list[str] = []
    cum_flows: dict[str, dict[str, float | int]] = {
        a: {"in_cnt": 0, "out_cnt": 0, "in_amt": 0.0, "out_amt": 0.0} for a in sorted(ring_accs)
    }
    for h in sorted(by_hop.keys()):
        edges_h = by_hop[h]
        amt_h = sum(float(e["amt"]) for e in edges_h)
        cum_amt += amt_h
        active_accs = sorted({e["src"] for e in edges_h} | {e["dst"] for e in edges_h})
        accs_so_far.update(active_accs)
        edge_ids_at_hop = [e["edge_id"] for e in edges_h]
        edge_ids_so_far.extend(edge_ids_at_hop)
        for e in edges_h:
            cum_flows[e["src"]]["out_cnt"] = int(cum_flows[e["src"]]["out_cnt"]) + 1
            cum_flows[e["src"]]["out_amt"] = float(cum_flows[e["src"]]["out_amt"]) + float(e["amt"])
            cum_flows[e["dst"]]["in_cnt"] = int(cum_flows[e["dst"]]["in_cnt"]) + 1
            cum_flows[e["dst"]]["in_amt"] = float(cum_flows[e["dst"]]["in_amt"]) + float(e["amt"])
        if h == 1:
            desc = f"Hop 1: Source account(s) dispatch funds across {len(edges_h)} transfer(s) to {len({e['dst'] for e in edges_h})} recipient(s)."
        elif h == max(by_hop.keys()) and any(role_codes.get(e["dst"]) == "collector" for e in edges_h):
            desc = f"Hop {h}: Funds consolidated into collector / destination account(s) across {len(edges_h)} transfer(s)."
        else:
            desc = f"Hop {h}: Intermediary mule accounts redistribute ${amt_h:,.2f} across {len(edges_h)} transfer(s)."
        frames.append({
            "hop": h,
            "label": desc,
            "tx_count": len(edges_h),
            "amount_moved": round(amt_h, 2),
            "cumulative_amount": round(cum_amt, 2),
            "active_accounts": active_accs,
            "accounts_up_to_hop": sorted(accs_so_far),
            "accounts_up_to_hop_count": len(accs_so_far),
            "edge_ids_at_hop": edge_ids_at_hop,
            "edge_ids_up_to_hop": list(edge_ids_so_far),
            "edges": edges_h[:200],
            "cumulative_flows": {
                a: {
                    "in_cnt": int(v["in_cnt"]),
                    "out_cnt": int(v["out_cnt"]),
                    "in_amt": round(float(v["in_amt"]), 2),
                    "out_amt": round(float(v["out_amt"]), 2),
                }
                for a, v in cum_flows.items()
            },
        })
    return tx_list, frames, inferred_roles, role_codes


def compute_ring_deep_report(engine: Any, ring_id: int, k: int = DEFAULT_K, min_size: int = DEFAULT_MIN_RING_SIZE) -> dict[str, Any] | None:
    """Build full evidence report, account breakdown, hop-by-hop time machine, and linked cases for a ring."""
    with engine._lock:
        settings = engine.db.get_settings()
        threshold = float(settings.get("alert_threshold", 0.70))
        rck = (engine._version, int(ring_id), int(k), int(min_size), round(threshold, 4))
        if rck in engine._ring_report_cache:
            return engine._ring_report_cache[rck]
        rings = engine.rings(k=int(k), min_size=int(min_size))
        target = next((r for r in rings if r["id"] == int(ring_id)), None)
        if target is None:
            return None
        scores_df = engine._get_merged_scores()
        ring_accs = set(target["accounts"])
        w = engine._window_df
        internal_tx = w.loc[w["src"].isin(ring_accs) & w["dst"].isin(ring_accs)].copy() if not w.empty else pd.DataFrame()
        touching_tx = w.loc[w["src"].isin(ring_accs) | w["dst"].isin(ring_accs)] if not w.empty else pd.DataFrame()

        in_stats: dict[str, tuple[int, float]] = {}
        out_stats: dict[str, tuple[int, float]] = {}
        if not touching_tx.empty:
            for row_t in touching_tx[["src", "dst", "amt"]].itertuples(index=False):
                s_id, d_id, amt_v = str(row_t.src), str(row_t.dst), float(row_t.amt)
                if s_id in ring_accs:
                    oc, oa = out_stats.get(s_id, (0, 0.0))
                    out_stats[s_id] = (oc + 1, oa + amt_v)
                if d_id in ring_accs:
                    ic, ia = in_stats.get(d_id, (0, 0.0))
                    in_stats[d_id] = (ic + 1, ia + amt_v)

        tx_list, hop_frames, inferred_roles, role_codes = _compute_hop_frames(ring_accs, internal_tx)
        statuses = engine.db.list_account_statuses()
        cases = [c for c in engine.db.list_cases() if c.get("ring_key") == target.get("ring_key")]
        case_detail = engine.db.get_case(cases[0]["id"]) if cases else None
        freezes = [f for f in engine.db.list_freeze_recommendations(limit=100) if f.get("ring_id") == target["id"] or f.get("acc") in ring_accs]
        feat_cols = [c for c in FEATURE_NAMES if c in scores_df.columns]
        feat_lookup = scores_df.loc[scores_df.index.isin(ring_accs), feat_cols].to_dict("index") if feat_cols else {}

        breakdown: list[dict[str, Any]] = []
        breakdown_by_acc: dict[str, dict[str, Any]] = {}
        all_reasons: list[dict[str, Any]] = []
        for acc in sorted(ring_accs):
            i_cnt, i_amt = in_stats.get(acc, (0, 0.0))
            o_cnt, o_amt = out_stats.get(acc, (0, 0.0))
            in_amt, out_amt = round(i_amt, 2), round(o_amt, 2)
            risk = engine._current_risk(acc)
            st_row = statuses.get(acc)
            eff_status = _effective_account_status(acc, risk, threshold, st_row)
            hits = engine._batch_rule_hits.get(acc, [])
            raw_f = feat_lookup.get(acc, {})
            feat_vals = {col: float(raw_f.get(col, 0.0)) for col in feat_cols}
            reasons = explain_account(acc, feat_vals, hits, None)
            if reasons:
                all_reasons.append({"acc": acc, "risk": round(risk, 4), "reasons": reasons[:3]})
            b_rec = {
                "acc": acc,
                "in_cnt": i_cnt,
                "out_cnt": o_cnt,
                "in_amt": in_amt,
                "out_amt": out_amt,
                "net_retained": round(in_amt - out_amt, 2),
                "risk": round(risk, 4),
                "risk_pct": round(risk * 100.0, 1),
                "band": risk_band(risk),
                "status": eff_status,
                "inferred_role": inferred_roles.get(acc, "Mule / Intermediary"),
                "role_code": role_codes.get(acc, "mule"),
                "rule_hits": len(hits),
            }
            breakdown.append(b_rec)
            breakdown_by_acc[acc] = b_rec
        breakdown.sort(key=lambda r: r["risk"], reverse=True)

        first_ts = tx_list[0]["ts"] if tx_list else None
        last_ts = tx_list[-1]["ts"] if tx_list else None
        overall_risk = round(float(target["risk_mean"]), 4)

        # Build Cytoscape elements from ACTUAL individual transactions (with role & stats metadata)
        graph_edges: list[dict[str, Any]] = []
        edge_nodes: set[str] = set(ring_accs)
        for tx in tx_list[:250]:
            edge_nodes.add(tx["src"])
            edge_nodes.add(tx["dst"])
            graph_edges.append({
                "data": {
                    "id": tx["edge_id"],
                    "tx_id": tx["tx_id"],
                    "source": tx["src"],
                    "target": tx["dst"],
                    "amt": tx["amt"],
                    "ts": tx["ts"],
                    "fmt": tx["fmt"],
                    "hop": tx["hop"],
                    "internal": True,
                }
            })
        graph_nodes: list[dict[str, Any]] = []
        for a in sorted(edge_nodes):
            info_b = breakdown_by_acc.get(a)
            r_val = info_b["risk"] if info_b else engine._current_risk(a)
            graph_nodes.append({
                "data": {
                    "id": a,
                    "label": a,
                    "risk": round(r_val, 4),
                    "risk_pct": round(r_val * 100.0, 1),
                    "band": risk_band(r_val),
                    "in_ring": a in ring_accs,
                    "role": info_b["inferred_role"] if info_b else "1-Hop Context Account",
                    "role_code": info_b["role_code"] if info_b else "neighbour",
                    "in_cnt": info_b["in_cnt"] if info_b else 0,
                    "out_cnt": info_b["out_cnt"] if info_b else 0,
                    "in_amt": info_b["in_amt"] if info_b else 0.0,
                    "out_amt": info_b["out_amt"] if info_b else 0.0,
                    "detection_status": info_b["status"] if info_b else "Normal",
                }
            })

        rep_out = json_safe({
            "report_id": f"MGR-{target['id']:03d}-{target['ring_key'][:6].upper()}",
            "ring_code": f"MR-{target['id']:03d}",
            "ring": target,
            "overall_risk": overall_risk,
            "overall_risk_pct": round(overall_risk * 100.0, 1),
            "risk_category": risk_band(overall_risk),
            "priority": _priority_for_risk(overall_risk),
            "threshold": threshold,
            "tx_count": len(tx_list),
            "first_ts": first_ts,
            "last_ts": last_ts,
            "hop_count": len(hop_frames),
            "investigation_status": case_detail["status"] if case_detail else ("freeze_recommended" if freezes else "open"),
            "account_breakdown": breakdown,
            "transactions": tx_list,
            "hops": hop_frames,
            "fund_movement": {
                "sources": [b["acc"] for b in breakdown if b["role_code"] == "source"],
                "intermediaries": [b["acc"] for b in breakdown if b["role_code"] == "mule"],
                "consolidators": [b["acc"] for b in breakdown if b["role_code"] == "collector"],
                "terminal_receivers": [b["acc"] for b in breakdown if b["role_code"] == "collector" and b["out_cnt"] == 0],
                "note": "Roles are inferred from observed internal transfers; external bank settlements outside the CSV/stream window are not observable.",
            },
            "explanations": all_reasons,
            "freeze_recommendations": freezes,
            "notes": case_detail.get("notes", []) if case_detail else [],
            "case_id": case_detail["id"] if case_detail else None,
            "elements": {"nodes": graph_nodes, "edges": graph_edges},
        })
        engine._ring_report_cache[rck] = rep_out
        return rep_out


class GroundedAssistant:
    """Deterministic grounded investigation assistant using actual stored transactions, graph, and model scores."""

    engine_name = "deterministic-grounded"
    llm_connected = False

    def __init__(self, llm: LLMProvider | None = None) -> None:
        self._llm = llm

    def answer(self, engine: Any, query: str, ring_id: int | None = None, acc: str | None = None) -> dict[str, Any]:
        q_clean = clean_text(query, 500)
        q_low = q_clean.lower()
        if not q_clean:
            return {"answer": "Enter an investigation question, account ID, or ring ID (for example: 'Explain why account ... was flagged' or 'Summarise MR-001').", "grounded": True, "llm_connected": self.llm_connected, "engine": self.engine_name, "evidence": {}}

        # Detect account ID mentioned in query
        target_acc = acc
        if not target_acc:
            tokens = re.findall(r"[A-Za-z0-9_:-]{3,64}", q_clean)
            with engine._lock:
                idx_set = set(engine._get_merged_scores().index.astype(str))
            for tok in tokens:
                if tok in idx_set:
                    target_acc = tok
                    break
                if tok.upper() in idx_set:
                    target_acc = tok.upper()
                    break

        # Detect ring ID mentioned in query (MR-001 or ring 1)
        target_ring = ring_id
        if target_ring is None:
            m = re.search(r"(?:MR-|ring\s*#?)(\d+)", q_clean, re.IGNORECASE)
            if m:
                target_ring = int(m.group(1))

        # 1. Account-focused question
        if target_acc:
            prof = compute_account_deep_profile(engine, target_acc)
            if prof is None:
                return {"answer": f"Account `{target_acc}` was not found in the active dataset or live scoring window.", "grounded": True, "llm_connected": self.llm_connected, "engine": self.engine_name, "evidence": {}}

            reasons_txt = "; ".join(r["text"] for r in prof["reasons"][:4]) or "No specific rule triggers recorded."
            s = prof["summary"]
            b = prof["behaviour"]
            if "connect" in q_low or "counterpart" in q_low or "sender" in q_low or "receiver" in q_low:
                top_s = ", ".join(f"{x['acc']} (${x['amt']:,.2f})" for x in prof["senders"][:5]) or "none in window"
                top_r = ", ".join(f"{x['acc']} (${x['amt']:,.2f})" for x in prof["receivers"][:5]) or "none in window"
                ans = (
                    f"Account {target_acc} has {s['unique_senders']} incoming sender(s) totaling ${s['in_sum']:,.2f} "
                    f"and {s['unique_receivers']} outgoing receiver(s) totaling ${s['out_sum']:,.2f}. "
                    f"Top senders: {top_s}. Top receivers: {top_r}."
                )
            elif "trace" in q_low or "hop" in q_low:
                ans = (
                    f"Trace for {target_acc}: Risk score {prof['risk_pct']}% ({prof['band']}). "
                    f"Observed {s['in_cnt']} incoming transfers (${s['in_sum']:,.2f}) and {s['out_cnt']} outgoing transfers (${s['out_sum']:,.2f}), "
                    f"with {b['passthru_cnt']} rapid pass-through matches and {b['max_hops_reachable']} max reachable hops in its local subnetwork."
                )
            else:
                ans = (
                    f"Account {target_acc} carries a model risk score of {prof['risk_pct']}% ({prof['band']}, threshold {int(prof['threshold']*100)}%, "
                    f"status: {prof['detection_status']}). Observed transactions: {s['in_cnt']} IN (${s['in_sum']:,.2f}) and {s['out_cnt']} OUT (${s['out_sum']:,.2f}). "
                    f"Key evidence drivers: {reasons_txt}"
                )
            return {
                "answer": ans,
                "grounded": True,
                "llm_connected": self.llm_connected,
                "engine": self.engine_name,
                "evidence": {"acc": target_acc, "risk_pct": prof["risk_pct"], "band": prof["band"], "ring_id": prof["ring_id"], "tx_count": s["in_cnt"] + s["out_cnt"]},
            }

        # 2. Ring-focused question
        if target_ring is not None:
            rep = compute_ring_deep_report(engine, target_ring)
            if rep is None:
                return {"answer": f"Mule ring MR-{target_ring:03d} was not found under current parameters.", "grounded": True, "llm_connected": self.llm_connected, "engine": self.engine_name, "evidence": {}}
            bd = rep["account_breakdown"]
            top_recv = max(bd, key=lambda x: x["in_amt"]) if bd else None
            top_risk = bd[0] if bd else None
            if "highest" in q_low or "most" in q_low or "top" in q_low:
                ans = (
                    f"Inside {rep['ring_code']} ({rep['ring']['shape']}), account {top_recv['acc']} received the highest volume "
                    f"(${top_recv['in_amt']:,.2f} across {top_recv['in_cnt']} transfers), while {top_risk['acc']} carries the highest risk score ({top_risk['risk_pct']}%)."
                ) if top_recv else f"{rep['ring_code']} has no internal transaction breakdown."
            elif "hop" in q_low or "trace" in q_low or "path" in q_low:
                hop_lines = " | ".join(f"Hop {h['hop']}: {h['tx_count']} tx (${h['amount_moved']:,.2f})" for h in rep["hops"][:6])
                ans = f"Fund movement across {rep['hop_count']} hop(s) in {rep['ring_code']}: {hop_lines or 'No internal hops observed'}."
            else:
                ans = (
                    f"{rep['ring_code']} links {rep['ring']['size']} accounts across {rep['tx_count']} internal transfer(s) totaling ${rep['ring']['amount']:,.2f} "
                    f"({rep['hop_count']} hop(s), shape: {rep['ring']['shape']}). Mean risk score is {rep['overall_risk_pct']}% ({rep['risk_category']}). "
                    f"Highest-risk account: {top_risk['acc'] if top_risk else 'N/A'} ({top_risk['risk_pct'] if top_risk else 0}%)."
                )
            return {
                "answer": ans,
                "grounded": True,
                "llm_connected": self.llm_connected,
                "engine": self.engine_name,
                "evidence": {"ring_id": target_ring, "ring_code": rep["ring_code"], "accounts": rep["ring"]["size"], "tx_count": rep["tx_count"], "amount": rep["ring"]["amount"]},
            }

        # 3. Portfolio overview summary
        ov = engine.overview(DEFAULT_K)
        rings = engine.rings(DEFAULT_K, DEFAULT_MIN_RING_SIZE)
        top_r = f"MR-{rings[0]['id']:03d} ({rings[0]['size']} accounts, ${rings[0]['amount']:,.2f})" if rings else "none detected"
        ans = (
            f"Current workspace holds {ov['total_transactions']:,} transactions across {ov['total_accounts']:,} monitored accounts. "
            f"{ov['flagged']} top-window accounts exceed the risk bar, forming {ov['rings']} potential mule ring(s) totaling ${ov['amount_in_rings']:,.2f}. "
            f"Highest-risk cluster: {top_r}. Ask about a specific account ID or ring (e.g., MR-001) for detailed evidence."
        )
        return {"answer": ans, "grounded": True, "llm_connected": self.llm_connected, "engine": self.engine_name, "evidence": {"rings": ov["rings"], "flagged": ov["flagged"], "total_accounts": ov["total_accounts"]}}
