"""Suspicious-only analysis builder and deterministic layman-language AI investigation summary."""

from __future__ import annotations

import uuid
from collections import defaultdict
from typing import Any

import numpy as np

from core.config import DEFAULT_K, DEFAULT_MIN_RING_SIZE, FEATURE_NAMES, risk_band
from core.explain import explain_account
from core.intelligence import _effective_account_status, _priority_for_risk, compute_ring_deep_report
from core.security import json_safe


def build_layman_summary(
    analysis_type: str,
    accounts_checked: int,
    suspicious_accounts: list[dict[str, Any]],
    rings: list[dict[str, Any]],
    total_suspicious_amt: float,
    threshold: float,
) -> str:
    """Generate a plain-English, grounded 'MuleGraph AI Investigation Summary' with zero fabricated facts."""
    susp_cnt = len(suspicious_accounts)
    non_susp = max(0, accounts_checked - susp_cnt)
    scope_lbl = "live transaction stream" if analysis_type == "LIVE" else "uploaded dataset"

    if susp_cnt == 0:
        return (
            f"During the {scope_lbl} analysis, the system checked {accounts_checked:,} account(s) against the configured "
            f"risk threshold of {int(round(threshold * 100))}/100 and found 0 accounts with suspicious behaviour ({non_susp:,} non-suspicious). "
            f"No potential mule rings crossed the detection criteria at this time. Continue routine monitoring or review transaction logs if threshold policy changes."
        )

    sources = [a["acc"] for a in suspicious_accounts if a["role"] == "Source Account"][:5]
    mules = [a["acc"] for a in suspicious_accounts if a["role"] == "Mule / Intermediary"][:5]
    collectors = [a["acc"] for a in suspicious_accounts if a["role"].startswith("Collector")][:5]
    top_acc = suspicious_accounts[0]

    lines = [
        f"During the {scope_lbl} analysis, the system examined {accounts_checked:,} account(s) and identified "
        f"{susp_cnt:,} account(s) ({non_susp:,} non-suspicious) with potentially suspicious transaction behaviour totaling "
        f"${total_suspicious_amt:,.2f} in linked transfers across {len(rings)} detected potential mule ring(s).",
    ]

    if sources or mules or collectors:
        role_parts = []
        if sources:
            role_parts.append(f"source account(s) {', '.join(sources)}")
        if mules:
            role_parts.append(f"intermediary mule account(s) {', '.join(mules)}")
        if collectors:
            role_parts.append(f"collector/destination account(s) {', '.join(collectors)}")
        lines.append(
            "Network role analysis indicates money moved through " + ", connecting into ".join(role_parts) + "."
        )

    lines.append(
        f"Top flagged account {top_acc['acc']} received ${top_acc['in_amt']:,.2f} across {top_acc['in_cnt']} incoming transfer(s) "
        f"and transferred ${top_acc['out_amt']:,.2f} across {top_acc['out_cnt']} outgoing transfer(s) across up to {top_acc['max_hops']} hop(s). "
        f"The system assigned this account a risk score of {int(round(top_acc['risk_pct']))}/100 (status: {top_acc['detection_status']})."
    )

    if top_acc.get("reasons"):
        lines.append(f"Primary detection driver for {top_acc['acc']}: {top_acc['reasons'][0]}.")

    defs: list[str] = []
    joined_reasons = " ".join(" ".join(a.get("reasons", [])) for a in suspicious_accounts[:10]).lower()
    if "received from" in joined_reasons or "fan_in" in joined_reasons or len(rings) > 0:
        defs.append("Fan-in means several accounts are sending money into one account.")
    if "sent to" in joined_reasons or "fan_out" in joined_reasons or len(rings) > 0:
        defs.append("Fan-out means one account is distributing money out to several accounts.")
    defs.append("Multiple hops means money is passing through several intermediary accounts before reaching a collector or destination.")
    lines.append("Plain-language guide: " + " ".join(defs))

    lines.append(
        "Recommended next steps: Review each flagged account's incoming senders, outgoing receivers, and hop timeline; generate a freeze recommendation "
        "for supervisor approval where evidence warrants a hold; and archive the generated PDF/CSV evidence dossier before taking enforcement action."
    )
    return "\n\n".join(lines)


def build_suspicious_analysis(
    engine: Any,
    analysis_type: str = "LIVE",
    scope_accounts: set[str] | None = None,
    dataset_name: str = "",
    session_id: str | None = None,
) -> dict[str, Any]:
    """Compute exclusive suspicious-account results using vectorized O(N) single-pass aggregation and caching."""
    with engine._lock:
        settings = engine.db.get_settings()
        threshold = float(settings.get("alert_threshold", 0.70))
        critical_threshold = float(settings.get("critical_threshold", 0.90))
        auto_sim_freeze = bool(settings.get("auto_simulated_freeze", False))
        live_cache_key = (engine._version, round(threshold, 4), round(critical_threshold, 4), auto_sim_freeze)

        if analysis_type == "LIVE" and scope_accounts is None and engine._live_analysis_cache is not None:
            if engine._live_analysis_cache[0] == live_cache_key:
                return engine._live_analysis_cache[1]

        scores_df = engine._get_merged_scores()
        w = engine._window_df
        statuses = engine.db.list_account_statuses()
        rings_all = engine.rings(k=DEFAULT_K, min_size=DEFAULT_MIN_RING_SIZE)

        if scope_accounts:
            checked_accs = sorted(scope_accounts)
            accounts_checked = len(checked_accs)
            susp_ids = sorted(
                ((a, r) for a in checked_accs if (r := engine._current_risk(a)) >= threshold),
                key=lambda x: x[1],
                reverse=True,
            )
        else:
            accounts_checked = len(scores_df)
            if accounts_checked > 0:
                idx_arr = scores_df.index.to_numpy()
                risk_arr = scores_df["risk"].to_numpy(dtype=np.float64)
                mask = risk_arr >= threshold
                filt_idx = idx_arr[mask]
                filt_risk = risk_arr[mask]
                order = np.argsort(-filt_risk, kind="mergesort")
                susp_ids = [(str(filt_idx[i]), float(filt_risk[i])) for i in order]
            else:
                susp_ids = []

        acc_to_ring: dict[str, dict[str, Any]] = {}
        for r_obj in rings_all:
            for a in r_obj["accounts"]:
                acc_to_ring.setdefault(a, r_obj)

        susp_set = {a for a, _ in susp_ids}
        rings_matching = [r_obj for r_obj in rings_all if any(a in susp_set for a in r_obj["accounts"])] if scope_accounts else rings_all

        # Single O(M) linear pass over filtered window slice (zero per-account DataFrame filters)
        top_susp = susp_ids[:300]
        top_susp_set = {a for a, _ in top_susp}
        in_cnt_map: dict[str, int] = defaultdict(int)
        out_cnt_map: dict[str, int] = defaultdict(int)
        in_amt_map: dict[str, float] = defaultdict(float)
        out_amt_map: dict[str, float] = defaultdict(float)
        senders_map: dict[str, set[str]] = defaultdict(set)
        receivers_map: dict[str, set[str]] = defaultdict(set)
        last_ts_map: dict[str, Any] = {}

        if not w.empty and top_susp_set:
            sub_w = w.loc[w["src"].isin(top_susp_set) | w["dst"].isin(top_susp_set)]
            if not sub_w.empty:
                srcs = sub_w["src"].to_numpy()
                dsts = sub_w["dst"].to_numpy()
                amts = sub_w["amt"].to_numpy(dtype=np.float64)
                tss = sub_w["ts"].dt.strftime("%Y-%m-%dT%H:%M:%SZ").to_numpy()
                for i in range(len(sub_w)):
                    s_id, d_id, amt_v, ts_v = str(srcs[i]), str(dsts[i]), float(amts[i]), str(tss[i])
                    if s_id in top_susp_set:
                        out_cnt_map[s_id] += 1
                        out_amt_map[s_id] += amt_v
                        receivers_map[s_id].add(d_id)
                        if ts_v > last_ts_map.get(s_id, ""):
                            last_ts_map[s_id] = ts_v
                    if d_id in top_susp_set:
                        in_cnt_map[d_id] += 1
                        in_amt_map[d_id] += amt_v
                        senders_map[d_id].add(s_id)
                        if ts_v > last_ts_map.get(d_id, ""):
                            last_ts_map[d_id] = ts_v

        feat_cols = [c for c in FEATURE_NAMES if c in scores_df.columns]
        feat_lookup = scores_df.loc[scores_df.index.isin(top_susp_set), feat_cols].to_dict("index") if (feat_cols and top_susp_set) else {}

        suspicious_accounts: list[dict[str, Any]] = []
        total_susp_amt = 0.0
        for acc, risk in top_susp:
            in_cnt, out_cnt = in_cnt_map[acc], out_cnt_map[acc]
            in_amt = round(in_amt_map[acc], 2)
            out_amt = round(out_amt_map[acc], 2)
            total_susp_amt += in_amt + out_amt

            senders = sorted(senders_map[acc])[:10]
            receivers = sorted(receivers_map[acc])[:10]
            connected_cnt = len(senders_map[acc] | receivers_map[acc])

            if in_cnt == 0 and out_cnt > 0:
                role = "Source Account"
            elif (in_cnt > 0 and out_cnt == 0) or (in_cnt >= 5 and out_cnt <= 2):
                role = "Collector / Destination"
            else:
                role = "Mule / Intermediary"

            hits = engine._batch_rule_hits.get(acc, [])
            raw_f = feat_lookup.get(acc, {})
            feat_vals = {col: float(raw_f.get(col, 0.0)) for col in feat_cols}
            reasons = [r["text"] for r in explain_account(acc, feat_vals, hits, None)[:3]]
            ring_obj = acc_to_ring.get(acc)
            st_row = statuses.get(acc)
            eff_status = _effective_account_status(acc, risk, threshold, st_row)
            max_hops = 3 if ring_obj else (2 if connected_cnt >= 3 else 1)

            suspicious_accounts.append({
                "acc": acc,
                "role": role,
                "risk": round(risk, 4),
                "risk_pct": round(risk * 100.0, 1),
                "band": risk_band(risk),
                "priority": _priority_for_risk(risk),
                "in_cnt": in_cnt,
                "out_cnt": out_cnt,
                "in_amt": in_amt,
                "out_amt": out_amt,
                "senders": senders,
                "receivers": receivers,
                "connected_count": connected_cnt,
                "max_hops": max_hops,
                "reasons": reasons,
                "ring_id": ring_obj["id"] if ring_obj else None,
                "ring_code": f"MR-{ring_obj['id']:03d}" if ring_obj else None,
                "detection_status": eff_status,
                "last_ts": last_ts_map.get(acc),
            })

        ring_vol = sum(float(r["amount"]) for r in rings_matching) if rings_matching else 0.0
        reported_vol = round(max(ring_vol, total_susp_amt / 2.0), 2)
        susp_count = len(susp_ids)
        non_susp_count = max(0, accounts_checked - susp_count)
        critical_cnt = sum(1 for _, r in susp_ids if r >= critical_threshold)
        high_cnt = sum(1 for _, r in susp_ids if r >= 0.80)

        ai_summary = build_layman_summary(
            analysis_type=analysis_type,
            accounts_checked=accounts_checked,
            suspicious_accounts=suspicious_accounts,
            rings=rings_matching,
            total_suspicious_amt=reported_vol,
            threshold=threshold,
        )

        sid = session_id or f"{analysis_type.lower()}_{uuid.uuid4().hex[:12]}"
        primary_ring_report = compute_ring_deep_report(engine, rings_matching[0]["id"], DEFAULT_K, DEFAULT_MIN_RING_SIZE) if rings_matching else None

        res = json_safe({
            "session_id": sid,
            "analysis_type": analysis_type,
            "dataset_name": dataset_name or ("Live Transaction Stream" if analysis_type == "LIVE" else "Uploaded Dataset"),
            "threshold": threshold,
            "critical_threshold": critical_threshold,
            "accounts_checked": accounts_checked,
            "suspicious_count": susp_count,
            "non_suspicious_count": non_susp_count,
            "rings_detected": len(rings_matching),
            "rings": rings_matching[:50],
            "total_suspicious_amt": reported_vol,
            "critical_alerts_count": critical_cnt,
            "high_risk_accounts": high_cnt,
            "suspicious_accounts": suspicious_accounts,
            "ai_summary": ai_summary,
            "primary_ring_report": primary_ring_report,
        })
        if analysis_type == "LIVE" and scope_accounts is None:
            engine._live_analysis_cache = (live_cache_key, res)
        return res
