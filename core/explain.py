"""Plain-English explanation generator combining motif rule hits and XGBoost feature contributions."""

from __future__ import annotations

from typing import Any, Mapping

import numpy as np

from core.config import FEATURE_NAMES, LOG1P_FEATURES

FEATURE_LABELS: dict[str, str] = {
    "out_cnt": "Outgoing transfer count",
    "out_sum": "Total outgoing volume",
    "out_mean": "Average outgoing amount",
    "n_receivers": "Distinct destination accounts",
    "in_cnt": "Incoming transfer count",
    "in_sum": "Total incoming volume",
    "in_mean": "Average incoming amount",
    "n_senders": "Distinct source accounts",
    "out_in_ratio": "Outgoing-to-incoming volume ratio",
    "fan_in_day": "Peak daily incoming senders",
    "fan_out_day": "Peak daily outgoing receivers",
    "burst_hr": "Peak 1-hour transaction burst",
    "passthru_cnt": "Rapid 30-min pass-through count",
    "rule_score": "AML motif rule count",
}


def _format_feature_value(name: str, raw_val: float) -> str:
    val = float(np.expm1(raw_val)) if name in LOG1P_FEATURES else float(raw_val)
    if name in ("out_sum", "in_sum", "out_mean", "in_mean"):
        return f"${val:,.2f}"
    if name == "out_in_ratio":
        return f"{val:.2f}x"
    return f"{int(round(val))}" if abs(val - round(val)) < 1e-4 else f"{val:.2f}"


def explain_account(
    acc: str,
    feats_row: Mapping[str, float] | Any,
    hits: list[dict[str, Any]] | None,
    contribs: np.ndarray | list[float] | None,
) -> list[dict[str, Any]]:
    """Build ordered human-readable reasons for an account's risk score."""
    reasons: list[dict[str, Any]] = []

    if hits:
        sorted_hits = sorted(hits, key=lambda h: int(h.get("severity", 1)), reverse=True)
        for h in sorted_hits:
            reasons.append(
                {
                    "text": str(h.get("detail", h.get("rule", "Rule triggered"))),
                    "severity": int(h.get("severity", 1)),
                    "tx_ids": [int(x) for x in h.get("tx_ids", [])],
                }
            )

    if contribs is not None:
        arr = np.asarray(contribs, dtype=np.float64).ravel()
        # Drop bias term if booster pred_contribs returned len(FEATURE_NAMES) + 1
        if len(arr) == len(FEATURE_NAMES) + 1:
            arr = arr[:-1]
        if len(arr) == len(FEATURE_NAMES):
            positive_pairs = [
                (FEATURE_NAMES[i], float(arr[i]))
                for i in range(len(FEATURE_NAMES))
                if float(arr[i]) > 0.0
            ]
            positive_pairs.sort(key=lambda item: item[1], reverse=True)
            for fname, impact in positive_pairs[:3]:
                raw_val = float(feats_row[fname]) if fname in feats_row else 0.0
                val_str = _format_feature_value(fname, raw_val)
                label = FEATURE_LABELS.get(fname, fname)
                sev = 2 if impact >= 0.5 else 1
                reasons.append(
                    {
                        "text": f"Model driver: {label} ({val_str}, contribution +{impact:.2f})",
                        "severity": sev,
                        "tx_ids": [],
                    }
                )

    if not reasons:
        reasons.append(
            {
                "text": "Flagged by the model on its overall pattern",
                "severity": 1,
                "tx_ids": [],
            }
        )
    return reasons
