"""Dual-format CSV schema inspector and streaming account-level feature preprocessing & ML pipeline."""

from __future__ import annotations

import csv
import json
import threading
import time
from collections import Counter
from pathlib import Path
from typing import Any, Callable

import numpy as np
import pandas as pd
import xgboost as xgb
from sklearn.ensemble import IsolationForest
from sklearn.impute import SimpleImputer
from sklearn.metrics import average_precision_score, roc_curve
from sklearn.model_selection import train_test_split
from sklearn.preprocessing import OrdinalEncoder, RobustScaler

from core.config import (
    ARTIFACTS_DIR,
    CSV_PROCESS_CHUNK_ROWS,
    DEFAULT_ACTOR,
    FEATURE_NAMES,
    RANDOM_SEED,
    risk_band,
)
from core.security import clean_text, json_safe

ACCOUNT_ID_CANDIDATES = (
    "account",
    "acc",
    "account_id",
    "acct_id",
    "acct",
    "customer_id",
    "entity_id",
    "node_id",
    "id",
)
LABEL_COL_CANDIDATES = ("label", "is_laundering", "target", "fraud", "is_fraud", "y", "class")
SENDER_ALIASES = ("src", "sender", "sender_id", "source", "from_account", "debit_account", "originator", "from_acc")
RECEIVER_ALIASES = ("dst", "receiver", "receiver_id", "destination", "to_account", "credit_account", "beneficiary", "to_acc")
AMOUNT_ALIASES = ("amt", "amount", "transaction_amount", "transfer_amount", "value", "amount_paid")
TIMESTAMP_ALIASES = ("ts", "timestamp", "date", "transaction_date", "created_at", "tx_time", "time")
FORMAT_ALIASES = ("fmt", "format", "payment_format", "type", "tx_type", "channel", "transaction_type")
_BINARY_SIGNATURES = (b"PK\x03\x04", b"%PDF-", b"\x89PNG\r\n\x1a\n", b"\xff\xd8\xff", b"MZ", b"\x7fELF", b"\x1f\x8b", b"GIF8")


def detect_encoding(sample_bytes: bytes) -> str:
    """Detect text encoding safely from UTF-8-SIG, UTF-8, CP1252, or Latin-1."""
    trimmed = sample_bytes[:8192]
    if len(trimmed) >= 64:
        trimmed = trimmed[:-4]
    for enc in ("utf-8-sig", "utf-8", "cp1252", "latin-1"):
        try:
            trimmed.decode(enc)
            return enc
        except UnicodeDecodeError:
            continue
    return "utf-8-sig"


def validate_text_header_bytes(sample: bytes) -> str:
    """Reject empty files, null bytes, and binary signatures; return detected encoding."""
    if not sample:
        raise ValueError("Uploaded file is empty.")
    head = sample[:8192]
    if b"\x00" in head:
        raise ValueError("Binary/null bytes detected; only plain text CSV files are accepted.")
    for sig in _BINARY_SIGNATURES:
        if head.startswith(sig):
            raise ValueError("Binary file signature detected; expected a plain CSV file.")
    trimmed = head[:-4] if len(head) >= 64 else head
    for enc in ("utf-8-sig", "utf-8", "cp1252"):
        try:
            trimmed.decode(enc)
            return enc
        except UnicodeDecodeError:
            continue
    raise ValueError("File must be valid UTF-8 or Windows-1252 CSV text.")


def _sniff_delimiter(lines: list[str]) -> str:
    sample_txt = "\n".join(lines[:10])
    try:
        dialect = csv.Sniffer().sniff(sample_txt, delimiters=",;\t|")
        return str(dialect.delimiter)
    except csv.Error:
        counts = {d: lines[0].count(d) for d in (",", ";", "\t", "|")}
        best = max(counts, key=counts.get)  # type: ignore[arg-type]
        return best if counts[best] > 0 else ","


def _parse_sample_rows(sample_bytes: bytes, max_rows: int = 50) -> tuple[list[str], list[list[str]], str, str]:
    enc = validate_text_header_bytes(sample_bytes)
    text = sample_bytes.decode(enc, errors="replace")
    lines = text.splitlines()
    if len(sample_bytes) >= 65536 and len(lines) > 2:
        lines = lines[:-1]
    lines = [ln for ln in lines if ln.strip()]
    if not lines:
        raise ValueError("CSV contains no header or data rows.")
    delim = _sniff_delimiter(lines)
    rows = list(csv.reader(lines[: max_rows + 1], delimiter=delim))
    header = [c.strip() for c in rows[0]]
    return header, rows[1:], delim, enc


def _is_binary_values(vals: list[str]) -> bool:
    non_empty = [v.strip().lower() for v in vals if v.strip() != ""]
    if not non_empty:
        return False
    return all(v in ("0", "1", "0.0", "1.0", "true", "false") for v in non_empty)


def _is_numeric_col(vals: list[str]) -> bool:
    non_empty = [v.strip().replace(",", "").lstrip("$€£₹") for v in vals if v.strip() != ""]
    if not non_empty:
        return False
    parsed = pd.to_numeric(pd.Series(non_empty), errors="coerce")
    return float(parsed.notna().mean()) >= 0.8 and int(parsed.notna().sum()) >= 1


def _match_alias(header: list[str], aliases: tuple[str, ...]) -> str | None:
    lower_map = {h.lower(): h for h in header}
    for a in aliases:
        if a in lower_map:
            return lower_map[a]
    for h in header:
        norm = h.lower().replace(" ", "_").replace("-", "_")
        if norm in aliases:
            return h
    return None


def inspect_csv_sample(sample_bytes: bytes, column_mapping: dict[str, str] | None = None) -> dict[str, Any]:
    """Automatically detect dataset type, delimiter, encoding, column aliases, ML compatibility, and sample preview."""
    try:
        header, sample_rows, delimiter, encoding = _parse_sample_rows(sample_bytes)
    except Exception as exc:
        return {
            "dataset_type": "unsupported",
            "subtype": "invalid",
            "format_label": "Unsupported / Unreadable File",
            "delimiter": ",",
            "encoding": "utf-8-sig",
            "detected_mapping": {},
            "account_col": None,
            "label_col": None,
            "numeric_columns": [],
            "categorical_columns": [],
            "columns": [],
            "sample_rows": [],
            "ml_compatibility": {"compatible_with_existing_model": False, "mode": "none", "message": str(exc)},
            "validation_errors": [str(exc)],
        }

    lower = [h.lower() for h in header]
    if not header or any(h == "" for h in header):
        return {
            "dataset_type": "unsupported",
            "subtype": "empty_header",
            "format_label": "Unsupported CSV Header",
            "delimiter": delimiter,
            "encoding": encoding,
            "detected_mapping": {},
            "account_col": None,
            "label_col": None,
            "numeric_columns": [],
            "categorical_columns": [],
            "columns": [],
            "sample_rows": [],
            "ml_compatibility": {"compatible_with_existing_model": False, "mode": "none", "message": "CSV header contains blank column names."},
            "validation_errors": ["CSV header contains blank column names."],
        }

    is_ibm = len(header) >= 11 and ("from bank" in lower or "is laundering" in lower)
    is_simple = {"ts", "src", "dst", "amt"}.issubset(set(lower))

    detected_map: dict[str, str] = {}
    if not is_ibm:
        ts_col = (column_mapping or {}).get("ts") or _match_alias(header, TIMESTAMP_ALIASES)
        src_col = (column_mapping or {}).get("src") or _match_alias(header, SENDER_ALIASES)
        dst_col = (column_mapping or {}).get("dst") or _match_alias(header, RECEIVER_ALIASES)
        amt_col = (column_mapping or {}).get("amt") or _match_alias(header, AMOUNT_ALIASES)
        fmt_col = (column_mapping or {}).get("fmt") or _match_alias(header, FORMAT_ALIASES)
        if ts_col and ts_col in header:
            detected_map["ts"] = ts_col
        if src_col and src_col in header:
            detected_map["src"] = src_col
        if dst_col and dst_col in header:
            detected_map["dst"] = dst_col
        if amt_col and amt_col in header:
            detected_map["amt"] = amt_col
        if fmt_col and fmt_col in header:
            detected_map["fmt"] = fmt_col

    is_aliased_tx = {"ts", "src", "dst", "amt"}.issubset(set(detected_map.keys()))
    if is_ibm or is_simple or is_aliased_tx:
        subtype = "ibm_aml" if is_ibm else ("simple_tx" if is_simple else "aliased_tx")
        fmt_label = (
            "Transaction-Level (IBM AML 11-column)"
            if is_ibm
            else ("Transaction-Level (Standard ts, src, dst, amt)" if is_simple else "Transaction-Level (Mapped Bank Alias Schema)")
        )
        inv_map = {v: k for k, v in detected_map.items()}
        cols_meta = [
            {
                "name": col,
                "inferred_type": "timestamp" if (i == 0 and is_ibm) or inv_map.get(col) == "ts" or col.lower() == "ts" else ("numeric" if inv_map.get(col) == "amt" or col.lower() in ("amt", "amount paid", "amount receiving") else "identifier/categorical"),
                "role": inv_map.get(col, "transaction_field"),
                "sample_values": [r[i] for r in sample_rows[:3] if i < len(r)],
            }
            for i, col in enumerate(header)
        ]
        preview_dicts = [
            {header[i]: (r[i] if i < len(r) else "") for i in range(len(header))}
            for r in sample_rows[:5]
        ]
        return json_safe({
            "dataset_type": "transaction",
            "subtype": subtype,
            "format_label": fmt_label,
            "delimiter": delimiter,
            "encoding": encoding,
            "detected_mapping": detected_map,
            "account_col": None,
            "label_col": "Is Laundering" if is_ibm else None,
            "numeric_columns": [c["name"] for c in cols_meta if c["inferred_type"] == "numeric"],
            "categorical_columns": [],
            "columns": cols_meta,
            "sample_rows": preview_dicts,
            "ml_compatibility": {
                "compatible_with_existing_model": True,
                "mode": "transaction_graph_xgb",
                "message": "Transaction-level format detected. Builds transaction graph, computes 14 graph+behavioural features, detects mule rings (R1-R5), and scores with MuleGraph XGBoost.",
            },
            "validation_errors": [],
        })

    # Detect Account-Level Feature Dataset
    if len(set(lower)) != len(lower):
        return {
            "dataset_type": "unsupported",
            "subtype": "duplicate_columns",
            "format_label": "Unsupported Header (Duplicate Columns)",
            "account_col": None, "label_col": None, "numeric_columns": [], "categorical_columns": [],
            "columns": [], "sample_rows": [],
            "ml_compatibility": {"compatible_with_existing_model": False, "mode": "none", "message": "Duplicate column names detected in non-IBM CSV."},
            "validation_errors": ["Duplicate column names found; feature names must be unique."],
        }

    account_col = None
    for cand in ACCOUNT_ID_CANDIDATES:
        if cand in lower:
            account_col = header[lower.index(cand)]
            break

    if account_col is None:
        msg = "Unsupported CSV format. Expected transaction columns (ts, src, dst, amt) or IBM 11-column format, OR an account identifier column (e.g. 'account', 'acc', 'account_id') with feature columns."
        return {
            "dataset_type": "unsupported",
            "subtype": "unknown_schema",
            "format_label": "Unsupported CSV Format",
            "account_col": None, "label_col": None, "numeric_columns": [], "categorical_columns": [],
            "columns": [{"name": h, "inferred_type": "unknown", "role": "unmapped", "sample_values": []} for h in header],
            "sample_rows": [{header[i]: (r[i] if i < len(r) else "") for i in range(len(header))} for r in sample_rows[:5]],
            "ml_compatibility": {"compatible_with_existing_model": False, "mode": "none", "message": msg},
            "validation_errors": [msg],
        }

    label_col = None
    numeric_cols: list[str] = []
    categorical_cols: list[str] = []
    cols_meta: list[dict[str, Any]] = []

    for idx, col in enumerate(header):
        col_vals = [r[idx] if idx < len(r) else "" for r in sample_rows]
        if col == account_col:
            cols_meta.append({"name": col, "inferred_type": "identifier", "role": "account_id", "sample_values": col_vals[:3]})
            continue
        if col.lower() in LABEL_COL_CANDIDATES and label_col is None and _is_binary_values(col_vals):
            label_col = col
            cols_meta.append({"name": col, "inferred_type": "binary_label", "role": "label", "sample_values": col_vals[:3]})
            continue
        if _is_numeric_col(col_vals):
            numeric_cols.append(col)
            cols_meta.append({"name": col, "inferred_type": "numeric", "role": "feature", "sample_values": col_vals[:3]})
        else:
            categorical_cols.append(col)
            cols_meta.append({"name": col, "inferred_type": "categorical", "role": "feature", "sample_values": col_vals[:3]})

    if not numeric_cols and not categorical_cols:
        err = f"Account column '{account_col}' detected, but no feature columns were found."
        return {
            "dataset_type": "unsupported", "subtype": "no_features", "format_label": "Incomplete Account Dataset",
            "account_col": account_col, "label_col": label_col, "numeric_columns": [], "categorical_columns": [],
            "columns": cols_meta, "sample_rows": [],
            "ml_compatibility": {"compatible_with_existing_model": False, "mode": "none", "message": err},
            "validation_errors": [err],
        }

    all_feats = set(numeric_cols) | set(categorical_cols)
    if set(FEATURE_NAMES).issubset(all_feats):
        ml_compat = {
            "compatible_with_existing_model": True,
            "mode": "existing_transaction_xgb",
            "message": "All 14 MuleGraph graph features match the existing XGBoost schema. Account-level risk will be scored directly (note: no transaction edges exist for ring detection).",
        }
    elif label_col is not None:
        ml_compat = {
            "compatible_with_existing_model": False,
            "mode": "separate_account_xgb",
            "message": f"Feature schema differs from the 14 transaction-graph features. Incompatible features will NOT be fed into the transaction model; a separate account-level XGBoost pipeline will be trained using '{label_col}' (no mule-ring network claims).",
        }
    else:
        ml_compat = {
            "compatible_with_existing_model": False,
            "mode": "unsupervised_outlier_only",
            "message": "Feature schema differs from the 14 transaction-graph features and no label column was detected. Preserving all original feature values and computing statistical outlier scores only (no supervised AML probability or mule-ring network claims).",
        }

    return json_safe({
        "dataset_type": "account_features",
        "subtype": "account_features",
        "format_label": "Account-Level Feature Dataset",
        "delimiter": delimiter,
        "encoding": encoding,
        "detected_mapping": {"account": account_col},
        "account_col": account_col,
        "label_col": label_col,
        "numeric_columns": numeric_cols,
        "categorical_columns": categorical_cols,
        "columns": cols_meta,
        "sample_rows": [{header[i]: (r[i] if i < len(r) else "") for i in range(len(header))} for r in sample_rows[:5]],
        "ml_compatibility": ml_compat,
        "validation_errors": [],
    })


def _prepare_matrix(
    records_df: pd.DataFrame,
    numeric_cols: list[str],
    categorical_cols: list[str],
    imputer: SimpleImputer | None = None,
    encoder: OrdinalEncoder | None = None,
    fit: bool = False,
) -> tuple[np.ndarray, SimpleImputer | None, OrdinalEncoder | None]:
    parts: list[np.ndarray] = []
    if numeric_cols:
        num_arr = records_df[numeric_cols].to_numpy(dtype=np.float64)
        if fit:
            imputer = SimpleImputer(strategy="median")
            num_arr = imputer.fit_transform(num_arr)
        elif imputer is not None:
            num_arr = imputer.transform(num_arr)
        parts.append(num_arr)
    if categorical_cols:
        cat_df = records_df[categorical_cols].fillna("__MISSING__").astype(str)
        if fit:
            encoder = OrdinalEncoder(handle_unknown="use_encoded_value", unknown_value=-1, encoded_missing_value=-1)
            cat_arr = encoder.fit_transform(cat_df)
        elif encoder is not None:
            cat_arr = encoder.transform(cat_df)
        else:
            cat_arr = np.zeros((len(records_df), len(categorical_cols)), dtype=np.float64)
        parts.append(cat_arr)
    mat = np.hstack(parts).astype(np.float32) if parts else np.zeros((len(records_df), 0), dtype=np.float32)
    return mat, imputer, encoder


def _rows_to_frame(rows: list[dict[str, Any]], numeric_cols: list[str], categorical_cols: list[str]) -> pd.DataFrame:
    num_recs = []
    cat_recs = []
    for r in rows:
        fj = json.loads(r["features_json"] or "{}")
        cj = json.loads(r["categorical_json"] or "{}")
        num_recs.append({c: fj.get(c, np.nan) for c in numeric_cols})
        cat_recs.append({c: cj.get(c, "") for c in categorical_cols})
    df_num = pd.DataFrame(num_recs, columns=numeric_cols) if numeric_cols else pd.DataFrame(index=range(len(rows)))
    df_cat = pd.DataFrame(cat_recs, columns=categorical_cols) if categorical_cols else pd.DataFrame(index=range(len(rows)))
    return pd.concat([df_num, df_cat], axis=1)


def process_account_features_streaming(
    file_path: Path,
    engine: Any,
    dataset_name: str,
    actor: str = DEFAULT_ACTOR,
    cancel_event: threading.Event | None = None,
    progress_cb: Callable[[dict[str, Any]], None] | None = None,
) -> dict[str, Any]:
    """Stream-validate, store, and analyze an account-level feature CSV up to 2 GB."""
    t0 = time.perf_counter()
    with file_path.open("rb") as f:
        sample = f.read(65536)
    schema = inspect_csv_sample(sample)
    if schema["dataset_type"] != "account_features":
        raise ValueError("; ".join(schema["validation_errors"]) or "File is not a valid account-level feature CSV.")

    account_col = schema["account_col"]
    label_col = schema["label_col"]
    numeric_cols: list[str] = schema["numeric_columns"]
    categorical_cols: list[str] = schema["categorical_columns"]
    ml_mode = schema["ml_compatibility"]["mode"]

    dataset_id = engine.db.create_dataset(
        name=dataset_name,
        dataset_type="account_features",
        account_col=account_col,
        numeric_cols=numeric_cols,
        categorical_cols=categorical_cols,
        label_col=label_col,
        ml_status=ml_mode,
        actor=actor,
    )

    large_bulk = file_path.stat().st_size > 25 * 1024 * 1024
    if large_bulk:
        engine.db.drop_afr_secondary_indexes()

    num_stats = {c: {"count": 0, "missing": 0, "malformed": 0, "sum": 0.0, "min": None, "max": None} for c in numeric_cols}
    cat_stats = {c: Counter() for c in categorical_cols}
    sample_frames: list[pd.DataFrame] = []
    sample_cap = 30_000
    sampled_n = 0

    total_accepted = 0
    total_duplicates = 0
    total_rejected = 0
    processed_rows = 0
    errors: list[str] = []

    try:
        reader = pd.read_csv(
            file_path, header=0, sep=schema.get("delimiter", ","), dtype="string", keep_default_na=False, na_filter=False,
            encoding=schema.get("encoding", "utf-8-sig"), chunksize=CSV_PROCESS_CHUNK_ROWS, on_bad_lines="skip",
        )
        line_offset = 2
        for chunk in reader:
            if cancel_event is not None and cancel_event.is_set():
                raise InterruptedError("Upload processing cancelled by user.")
            if chunk.empty:
                continue
            processed_rows += len(chunk)

            accs = chunk[account_col].astype(str).str.strip()
            valid_acc = accs != ""
            if not valid_acc.all():
                bad = chunk.index[~valid_acc]
                total_rejected += int(len(bad))
                for idx in bad[: max(0, 5 - len(errors))]:
                    errors.append(f"Row {int(idx) + 2}: Missing account identifier in '{account_col}'")

            work = chunk.loc[valid_acc].copy()
            accs_valid = accs.loc[valid_acc].str.slice(0, 128).tolist()

            parsed_nums: dict[str, list[float | None]] = {}
            for col in numeric_cols:
                raw_s = work[col].astype(str).str.strip()
                non_empty = raw_s != ""
                num_s = pd.to_numeric(raw_s.where(non_empty, np.nan), errors="coerce")
                malformed_mask = non_empty & num_s.isna()
                mal_cnt = int(malformed_mask.sum())
                st = num_stats[col]
                st["missing"] += int((~non_empty).sum())
                st["malformed"] += mal_cnt
                if mal_cnt > 0 and len(errors) < 5:
                    bad_val = raw_s.loc[malformed_mask].iloc[0]
                    errors.append(f"Column '{col}': {mal_cnt} non-numeric value(s) (e.g. '{bad_val}') coerced to missing")
                valid_vals = num_s.dropna().astype(np.float64)
                if not valid_vals.empty:
                    st["count"] += int(len(valid_vals))
                    st["sum"] += float(valid_vals.sum())
                    vmin, vmax = float(valid_vals.min()), float(valid_vals.max())
                    st["min"] = vmin if st["min"] is None else min(st["min"], vmin)
                    st["max"] = vmax if st["max"] is None else max(st["max"], vmax)
                parsed_nums[col] = [None if pd.isna(v) else float(v) for v in num_s.tolist()]

            parsed_cats: dict[str, list[str]] = {}
            for col in categorical_cols:
                cleaned_list = [clean_text(v, 128) for v in work[col].tolist()]
                parsed_cats[col] = cleaned_list
                if len(cat_stats[col]) < 200:
                    cat_stats[col].update(v for v in cleaned_list if v)

            labels_list: list[int | None] = [None] * len(accs_valid)
            if label_col is not None and label_col in work.columns:
                l_raw = work[label_col].astype(str).str.strip().str.lower()
                labels_list = [1 if v in ("1", "1.0", "true") else (0 if v in ("0", "0.0", "false") else None) for v in l_raw.tolist()]

            tuples = []
            for i, acc in enumerate(accs_valid):
                f_obj = {c: parsed_nums[c][i] for c in numeric_cols}
                c_obj = {c: parsed_cats[c][i] for c in categorical_cols}
                tuples.append((dataset_id, acc, json.dumps(f_obj), json.dumps(c_obj), labels_list[i], None, None, None))

            acc_cnt, dup_cnt = engine.db.insert_account_feature_tuples(tuples)
            total_accepted += acc_cnt
            total_duplicates += dup_cnt

            if sampled_n < sample_cap and len(accs_valid) > 0:
                take = min(sample_cap - sampled_n, len(accs_valid))
                s_dict: dict[str, Any] = {c: parsed_nums[c][:take] for c in numeric_cols}
                for c in categorical_cols:
                    s_dict[c] = parsed_cats[c][:take]
                if label_col is not None:
                    s_dict["_y"] = labels_list[:take]
                sample_frames.append(pd.DataFrame(s_dict))
                sampled_n += take

            line_offset += len(chunk)
            if progress_cb is not None:
                progress_cb({
                    "processed_rows": processed_rows, "accepted": total_accepted, "duplicates": total_duplicates,
                    "rejected": total_rejected, "errors": errors, "dataset_id": dataset_id, "dataset_type": "account_features",
                })
    finally:
        if large_bulk:
            engine.db.ensure_afr_secondary_indexes()

    # Run compatible or separate ML / statistical scoring
    ml_summary: dict[str, Any] = {"mode": ml_mode, "network_verified": False}
    final_ml_status = ml_mode

    if total_accepted > 0 and sample_frames:
        sample_df = pd.concat(sample_frames, ignore_index=True)
        if ml_mode == "existing_transaction_xgb" and engine._xgb is not None:
            for batch in engine.db.iter_account_feature_batches(dataset_id, batch_size=50_000):
                b_df = _rows_to_frame(batch, numeric_cols, categorical_cols)
                x_mat = b_df[FEATURE_NAMES].fillna(0.0).astype(np.float32)
                probs = engine._xgb.predict_proba(x_mat)[:, 1]
                updates = [(float(p), None, risk_band(float(p)), dataset_id, r["acc"]) for r, p in zip(batch, probs)]
                engine.db.update_account_feature_scores(dataset_id, updates)
            ml_summary["note"] = "Scored directly with existing 14-feature transaction XGBoost model (no transaction edges for ring detection)."
        elif ml_mode == "separate_account_xgb" and "_y" in sample_df.columns:
            labeled = sample_df.loc[sample_df["_y"].notna()].copy()
            y_samp = labeled["_y"].astype(int).to_numpy()
            if len(np.unique(y_samp)) >= 2 and len(y_samp) >= 20:
                x_samp, imp, enc = _prepare_matrix(labeled, numeric_cols, categorical_cols, fit=True)
                n_pos = int((y_samp == 1).sum())
                n_neg = int((y_samp == 0).sum())
                scale_pw = float(n_neg) / float(max(n_pos, 1))
                if len(y_samp) >= 40 and n_pos >= 4:
                    x_tr, x_te, y_tr, y_te = train_test_split(x_samp, y_samp, test_size=0.4, stratify=y_samp, random_state=RANDOM_SEED)
                    clf_eval = xgb.XGBClassifier(n_estimators=120, max_depth=4, learning_rate=0.06, scale_pos_weight=scale_pw, eval_metric="aucpr", n_jobs=-1, random_state=RANDOM_SEED)
                    clf_eval.fit(x_tr, y_tr)
                    p_te = clf_eval.predict_proba(x_te)[:, 1]
                    fpr, tpr, _ = roc_curve(y_te, p_te)
                    ml_summary["eval_metrics"] = {
                        "PR-AUC": round(float(average_precision_score(y_te, p_te)), 4),
                        "Recall@1%FPR": round(float(np.interp(0.01, fpr, tpr)), 4),
                        "test_samples": int(len(y_te)),
                        "test_positives": int(y_te.sum()),
                    }
                clf_full = xgb.XGBClassifier(n_estimators=150, max_depth=4, learning_rate=0.06, scale_pos_weight=scale_pw, eval_metric="aucpr", n_jobs=-1, random_state=RANDOM_SEED)
                clf_full.fit(x_samp, y_samp)
                ARTIFACTS_DIR.mkdir(parents=True, exist_ok=True)
                clf_full.save_model(str(ARTIFACTS_DIR / f"account_xgb_{dataset_id}.json"))
                for batch in engine.db.iter_account_feature_batches(dataset_id, batch_size=50_000):
                    b_df = _rows_to_frame(batch, numeric_cols, categorical_cols)
                    x_mat, _, _ = _prepare_matrix(b_df, numeric_cols, categorical_cols, imputer=imp, encoder=enc, fit=False)
                    probs = clf_full.predict_proba(x_mat)[:, 1]
                    updates = [(float(p), None, risk_band(float(p)), dataset_id, r["acc"]) for r, p in zip(batch, probs)]
                    engine.db.update_account_feature_scores(dataset_id, updates)
                ml_summary["note"] = "Trained and applied a separate account-level XGBoost classifier on preserved dataset features (no transaction graph edges)."
            else:
                final_ml_status = "unsupervised_outlier_only"
                ml_mode = "unsupervised_outlier_only"

        if ml_mode == "unsupervised_outlier_only" and numeric_cols:
            x_samp, imp, enc = _prepare_matrix(sample_df, numeric_cols, categorical_cols, fit=True)
            scaler = RobustScaler()
            x_scaled = scaler.fit_transform(x_samp)
            iso = IsolationForest(n_estimators=100, contamination="auto", random_state=RANDOM_SEED, n_jobs=-1)
            iso.fit(x_scaled)
            raw_scores_s = -iso.score_samples(x_scaled)
            s_min, s_max = float(np.percentile(raw_scores_s, 1)), float(np.percentile(raw_scores_s, 99))
            span = max(s_max - s_min, 1e-6)
            for batch in engine.db.iter_account_feature_batches(dataset_id, batch_size=50_000):
                b_df = _rows_to_frame(batch, numeric_cols, categorical_cols)
                x_mat, _, _ = _prepare_matrix(b_df, numeric_cols, categorical_cols, imputer=imp, encoder=enc, fit=False)
                b_raw = -iso.score_samples(scaler.transform(x_mat))
                normed = np.clip((b_raw - s_min) / span, 0.0, 1.0)
                updates = [(None, round(float(o), 4), None, dataset_id, r["acc"]) for r, o in zip(batch, normed)]
                engine.db.update_account_feature_scores(dataset_id, updates)
            ml_summary["note"] = "Incompatible with the 14-feature transaction XGBoost model and unlabeled; computed unsupervised IsolationForest outlier score only (no supervised risk labels or mule network claims)."

    feature_stats = {
        "numeric": {
            c: {
                **num_stats[c],
                "mean": round(num_stats[c]["sum"] / num_stats[c]["count"], 4) if num_stats[c]["count"] > 0 else None,
            }
            for c in numeric_cols
        },
        "categorical": {
            c: {"top_values": [{"value": k, "count": v} for k, v in cat_stats[c].most_common(10)]}
            for c in categorical_cols
        },
    }
    engine.db.finalize_dataset(dataset_id, processed_rows, total_accepted, final_ml_status, ml_summary, feature_stats, actor=actor)
    elapsed = round(time.perf_counter() - t0, 3)

    return json_safe({
        "dataset_id": dataset_id,
        "dataset_type": "account_features",
        "account_col": account_col,
        "n_accounts": total_accepted,
        "n_features": len(numeric_cols) + len(categorical_cols),
        "numeric_columns": numeric_cols,
        "categorical_columns": categorical_cols,
        "processed_rows": processed_rows,
        "accepted": total_accepted,
        "duplicates": total_duplicates,
        "skipped_old": 0,
        "rejected": total_rejected,
        "alerts": [],
        "alerts_count": 0,
        "errors": errors,
        "ml_status": final_ml_status,
        "ml_summary": ml_summary,
        "elapsed_seconds": elapsed,
    })
