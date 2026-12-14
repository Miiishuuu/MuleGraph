"""Chunked, resumable, memory-bounded 2 GB CSV upload manager and streaming processor."""

from __future__ import annotations

import csv
import hashlib
import json
import re
import shutil
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Callable

import numpy as np
import pandas as pd

from core.account_features import inspect_csv_sample, process_account_features_streaming
from core.analysis import build_suspicious_analysis
from core.config import (
    CSV_PROCESS_CHUNK_ROWS,
    DEFAULT_ACTOR,
    MAX_CONCURRENT_UPLOADS,
    MAX_UPLOAD_BYTES,
    UPLOAD_CHUNK_SIZE,
    UPLOAD_SESSION_TIMEOUT_SECONDS,
    UPLOAD_STREAM_READ_BYTES,
    UPLOAD_TEMP_DIR,
)
from core.security import clean_text, json_safe

_UPLOAD_ID_RE = re.compile(r"^[0-9a-f]{32}$")
_SAFE_NAME_RE = re.compile(r"[^A-Za-z0-9._-]+")
_BINARY_SIGNATURES = (
    b"PK\x03\x04",
    b"%PDF-",
    b"\x89PNG\r\n\x1a\n",
    b"\xff\xd8\xff",
    b"MZ",
    b"\x7fELF",
    b"\x1f\x8b",
    b"GIF8",
)


class UploadValidationError(ValueError):
    """Raised when an upload fails file type, header, or integrity validation."""


class UploadTooLargeError(ValueError):
    """Raised when an upload exceeds MAX_UPLOAD_BYTES."""


class InsufficientStorageError(RuntimeError):
    """Raised when free disk space is insufficient for the upload."""


class TooManyUploadsError(RuntimeError):
    """Raised when concurrent processing limit is exceeded."""


def sanitize_filename(name: str) -> str:
    """Strip directory components and dangerous characters from an uploaded filename."""
    base = Path(name or "upload.csv").name
    cleaned = _SAFE_NAME_RE.sub("_", base).strip("._")
    return (cleaned or "upload.csv")[:120]


def validate_upload_header_bytes(sample: bytes) -> None:
    """Reject binary files, null bytes, and non-text content using initial bytes."""
    if not sample:
        raise UploadValidationError("Uploaded file is empty.")
    head = sample[:8192]
    if b"\x00" in head:
        raise UploadValidationError("Binary/null bytes detected; only UTF-8/CP1252 CSV files are accepted.")
    for sig in _BINARY_SIGNATURES:
        if head.startswith(sig):
            raise UploadValidationError("Binary file signature detected; expected a plain CSV file.")
    trimmed = head[:-4] if len(head) >= 64 else head
    for enc in ("utf-8-sig", "utf-8", "cp1252"):
        try:
            trimmed.decode(enc)
            return
        except UnicodeDecodeError:
            continue
    raise UploadValidationError("File must be valid UTF-8 or CP1252 text.")


def parse_csv_schema(header_cols: list[str]) -> tuple[bool, dict[str, int]]:
    """Validate CSV header as IBM AML, simple (ts,src,dst,amt), or mapped alias header."""
    cleaned = [c.strip() for c in header_cols]
    lower = [c.lower() for c in cleaned]
    is_ibm = len(cleaned) >= 11 and ("from bank" in lower or "is laundering" in lower)
    is_simple = {"ts", "src", "dst", "amt"}.issubset(set(lower))
    if not is_ibm and not is_simple:
        raise UploadValidationError(
            "Unsupported CSV header. Expected 'ts,src,dst,amt[,fmt]', aliased bank columns, or 11-column IBM AML format."
        )
    col_idx = {name: lower.index(name) for name in lower if name in ("ts", "src", "dst", "amt", "fmt")}
    return is_ibm, col_idx


def inspect_file_schema(file_path: Path, column_mapping: dict[str, str] | None = None) -> dict[str, Any]:
    """Read up to 64 KB of a CSV on disk to detect transaction vs account-feature schema."""
    with file_path.open("rb") as f:
        sample = f.read(65536)
    validate_upload_header_bytes(sample)
    schema = inspect_csv_sample(sample, column_mapping=column_mapping)
    if schema["dataset_type"] == "unsupported":
        raise UploadValidationError("; ".join(schema["validation_errors"]) or "Unsupported CSV format.")
    return schema


def process_any_csv_streaming(
    file_path: Path,
    engine: Any,
    dataset_name: str = "upload.csv",
    actor: str = DEFAULT_ACTOR,
    cancel_event: threading.Event | None = None,
    progress_cb: Callable[[dict[str, Any]], None] | None = None,
    column_mapping: dict[str, str] | None = None,
    stage_cb: Callable[[int, str, str], None] | None = None,
) -> dict[str, Any]:
    """Detect CSV type (transaction-level vs account-level features) and stream-process."""
    if stage_cb:
        stage_cb(2, "processing", "Inspecting CSV headers, delimiter, encoding, and schema...")
    schema = inspect_file_schema(file_path, column_mapping=column_mapping)
    if stage_cb:
        stage_cb(2, "completed", f"Identified {schema['format_label']}.")
    if schema["dataset_type"] == "account_features":
        if stage_cb:
            stage_cb(3, "processing", f"Validating records & mapping account column '{schema['account_col']}'...")
        res = process_account_features_streaming(
            file_path=file_path,
            engine=engine,
            dataset_name=dataset_name,
            actor=actor,
            cancel_event=cancel_event,
            progress_cb=progress_cb,
        )
        if stage_cb:
            stage_cb(7, "completed", f"Risk scoring finished ({res.get('ml_status', 'completed')}).")
            stage_cb(10, "completed", "Account-level dataset investigation summary generated.")
        return res
    res = process_csv_file_streaming(
        file_path=file_path,
        engine=engine,
        actor=actor,
        cancel_event=cancel_event,
        progress_cb=progress_cb,
        schema=schema,
        stage_cb=stage_cb,
    )
    res["dataset_type"] = "transaction"
    res["n_features"] = 14
    return res


def compute_file_sha256(file_path: Path) -> str:
    """Compute SHA-256 of a file incrementally using 1 MB chunks."""
    h = hashlib.sha256()
    with file_path.open("rb") as f:
        while True:
            buf = f.read(UPLOAD_STREAM_READ_BYTES)
            if not buf:
                break
            h.update(buf)
    return h.hexdigest()


def check_disk_space(target_dir: Path, required_bytes: int) -> None:
    """Ensure target filesystem has at least 1.25x file size (min 64 MB) available."""
    target_dir.mkdir(parents=True, exist_ok=True)
    free = shutil.disk_usage(target_dir).free
    needed = max(int(required_bytes * 1.25), 64 * 1024 * 1024)
    if free < needed:
        raise InsufficientStorageError(
            f"Insufficient disk space: {free / (1024**2):.1f} MB free, need {needed / (1024**2):.1f} MB."
        )


def process_csv_file_streaming(
    file_path: Path,
    engine: Any,
    actor: str = DEFAULT_ACTOR,
    cancel_event: threading.Event | None = None,
    progress_cb: Callable[[dict[str, Any]], None] | None = None,
    schema: dict[str, Any] | None = None,
    stage_cb: Callable[[int, str, str], None] | None = None,
) -> dict[str, Any]:
    """Stream-process a CSV file of up to 2 GB in chunks with bounded RAM."""
    t0 = time.perf_counter()
    if schema is None:
        schema = inspect_file_schema(file_path)
    delimiter = str(schema.get("delimiter") or ",")
    encoding = str(schema.get("encoding") or "utf-8-sig")
    subtype = schema.get("subtype", "simple_tx")
    is_ibm = subtype == "ibm_aml"
    header_cols = [c["name"] for c in schema.get("columns", [])]

    if is_ibm:
        usecols = [0, 1, 2, 3, 4, 7, 9]
        col_names = ["ts", "fb", "fa", "tb", "ta", "amt", "fmt"]
    else:
        mapping = schema.get("detected_mapping") or {}
        if not {"ts", "src", "dst", "amt"}.issubset(set(mapping.keys())):
            lower = [h.lower() for h in header_cols]
            mapping = {k: header_cols[lower.index(k)] for k in ("ts", "src", "dst", "amt", "fmt") if k in lower}
        req_keys = ["ts", "src", "dst", "amt"] + (["fmt"] if "fmt" in mapping else [])
        col_positions = [header_cols.index(mapping[k]) for k in req_keys]
        sorted_pairs = sorted(zip(col_positions, req_keys), key=lambda p: p[0])
        usecols = [p[0] for p in sorted_pairs]
        col_names = [p[1] for p in sorted_pairs]

    if stage_cb:
        stage_cb(3, "processing", f"Validating records & column mapping ({delimiter}, {encoding})...")

    total_accepted = 0
    total_duplicates = 0
    total_skipped_old = 0
    total_rejected = 0
    processed_rows = 0
    touched_accounts: set[str] = set()
    alerts_collected: list[dict[str, Any]] = []
    errors: list[str] = []

    reader = pd.read_csv(
        file_path,
        header=0,
        sep=delimiter,
        usecols=usecols,
        names=col_names,
        dtype="string",
        keep_default_na=False,
        na_filter=False,
        encoding=encoding,
        chunksize=CSV_PROCESS_CHUNK_ROWS,
        on_bad_lines="skip",
    )

    used_stream_chunks = False
    large_bulk = file_path.stat().st_size > 25 * 1024 * 1024
    if large_bulk:
        engine.db.drop_tx_secondary_indexes()
    line_offset = 2
    try:
        for chunk in reader:
            if cancel_event is not None and cancel_event.is_set():
                raise InterruptedError("Upload processing cancelled by user.")

            n_raw = len(chunk)
            if n_raw == 0:
                continue

            non_empty = chunk.apply(lambda col: col.str.strip() != "", axis=0).any(axis=1)
            chunk = chunk.loc[non_empty].copy()
            if chunk.empty:
                line_offset += n_raw
                continue

            processed_rows += len(chunk)
            ts_raw = chunk["ts"].astype(str).str.strip()
            ts_fmt = "%Y/%m/%d %H:%M" if is_ibm else "ISO8601"
            ts_parsed = pd.to_datetime(ts_raw, format=ts_fmt, utc=True, errors="coerce")
            if ts_parsed.isna().any():
                fallback_mask = ts_parsed.isna()
                ts_parsed = ts_parsed.fillna(pd.to_datetime(ts_raw.loc[fallback_mask], utc=True, errors="coerce"))
            amt_clean = chunk["amt"].astype(str).str.strip().str.replace(r"[,$€£₹\s]", "", regex=True)
            amt_num = pd.to_numeric(amt_clean, errors="coerce")

            if is_ibm:
                fb = chunk["fb"].astype(str).str.strip()
                fa = chunk["fa"].astype(str).str.strip()
                tb = chunk["tb"].astype(str).str.strip()
                ta = chunk["ta"].astype(str).str.strip()
                valid_ids = (fb != "") & (fa != "") & (tb != "") & (ta != "")
                src = (fb + "_" + fa).where(valid_ids, "")
                dst = (tb + "_" + ta).where(valid_ids, "")
            else:
                src = chunk["src"].astype(str).str.strip()
                dst = chunk["dst"].astype(str).str.strip()
                valid_ids = (src != "") & (dst != "")

            fmt = chunk["fmt"].astype(str).str.strip() if "fmt" in chunk.columns else pd.Series("Wire", index=chunk.index)
            fmt = fmt.where(fmt != "", "Wire").str.slice(0, 64)

            valid_mask = ts_parsed.notna() & valid_ids & (src != dst) & amt_num.notna() & (amt_num > 0)
            bad_idx = chunk.index[~valid_mask]
            if len(bad_idx) > 0:
                total_rejected += int(len(bad_idx))
                for idx in bad_idx[: max(0, 5 - len(errors))]:
                    pos = int(idx) + 2 if isinstance(idx, (int, np.integer)) else line_offset
                    if pd.isna(ts_parsed.loc[idx]):
                        reason = f"Unparseable timestamp '{ts_raw.loc[idx]}'"
                    elif not valid_ids.loc[idx]:
                        reason = "Missing account identifier"
                    elif src.loc[idx] == dst.loc[idx]:
                        reason = "Self-transfer (src == dst)"
                    else:
                        reason = "Amount must be > 0"
                    errors.append(f"Row {pos}: {reason}")

            valid_df = pd.DataFrame(
                {
                    "ts": ts_parsed.loc[valid_mask].astype("datetime64[ns, UTC]"),
                    "ts_str": ts_parsed.loc[valid_mask].dt.strftime("%Y-%m-%dT%H:%M:%SZ"),
                    "src": src.loc[valid_mask].str.slice(0, 128),
                    "dst": dst.loc[valid_mask].str.slice(0, 128),
                    "amt": amt_num.loc[valid_mask].astype(np.float64),
                    "fmt": fmt.loc[valid_mask],
                }
            )

            if not valid_df.empty:
                touched_accounts.update(valid_df["src"].astype(str).tolist())
                touched_accounts.update(valid_df["dst"].astype(str).tolist())
                if len(valid_df) <= 5000 and processed_rows <= 5000:
                    rows_list = [
                        {"ts": r.ts_str, "src": r.src, "dst": r.dst, "amt": float(r.amt), "fmt": r.fmt}
                        for r in valid_df.itertuples(index=False)
                    ]
                    res = engine.ingest(rows_list, source="upload", actor=actor, persist=True)
                else:
                    used_stream_chunks = True
                    res = engine.ingest_stream_chunk(valid_df, source="upload", actor=actor, rescore=False)
                total_accepted += int(res["accepted"])
                total_duplicates += int(res["duplicates"])
                total_skipped_old += int(res["skipped_old"])
                if res.get("alerts"):
                    alerts_collected.extend(res["alerts"][: max(0, 100 - len(alerts_collected))])

            line_offset += n_raw
            if stage_cb and processed_rows > 0:
                stage_cb(3, "completed", f"Validated {processed_rows:,} record(s); {total_rejected} rejected.")
                stage_cb(4, "completed", f"Examining transaction relationships across {len(touched_accounts):,} accounts...")
                stage_cb(5, "processing", f"Constructing transaction graph ({total_accepted:,} persisted)...")
            if progress_cb is not None:
                progress_cb(
                    {
                        "processed_rows": processed_rows,
                        "accepted": total_accepted,
                        "duplicates": total_duplicates,
                        "skipped_old": total_skipped_old,
                        "rejected": total_rejected,
                        "alerts_count": len(alerts_collected),
                        "errors": errors,
                    }
                )
    finally:
        if large_bulk:
            engine.db.ensure_tx_secondary_indexes()

    if stage_cb:
        stage_cb(5, "completed", f"Transaction graph updated with {total_accepted:,} transaction(s).")
        stage_cb(6, "processing", "Identifying accounts with unusual transaction behaviour...")
    if used_stream_chunks and total_accepted > 0:
        stream_alerts = engine.rescore_window_top(max_accounts=2000, actor=actor)
        if stream_alerts:
            alerts_collected.extend(stream_alerts[: max(0, 100 - len(alerts_collected))])
    if stage_cb:
        stage_cb(6, "completed", "Transaction patterns analysed (fan-in, fan-out, pass-through, cycles).")
        stage_cb(7, "completed", "Calculating account-level risk scores completed.")
        stage_cb(8, "processing", "Evaluating suspicious transaction networks and flagged mule accounts...")
    rings_found = engine.rings()
    if stage_cb:
        stage_cb(8, "completed", "Mule accounts identified against active threshold.")
        stage_cb(9, "completed", f"Identified {len(rings_found)} potential mule ring(s) in network.")
        stage_cb(10, "processing", "Generating layman-language investigation summary...")

    elapsed = round(time.perf_counter() - t0, 3)
    return json_safe(
        {
            "accepted": total_accepted,
            "duplicates": total_duplicates,
            "skipped_old": total_skipped_old,
            "alerts": alerts_collected,
            "alerts_count": len(alerts_collected),
            "rejected": total_rejected,
            "errors": errors,
            "processed_rows": processed_rows,
            "touched_accounts": sorted(touched_accounts),
            "elapsed_seconds": elapsed,
        }
    )


_AI_STAGE_DEFS = [
    (1, "received", "Dataset received", "Verifying assembled file chunks on disk."),
    (2, "structure", "Dataset structure identified", "Inspecting CSV headers, delimiter, and encoding."),
    (3, "validated", "Records validated", "Validating record formats, timestamps, and amounts."),
    (4, "relationships", "Account relationships extracted", "Examining transaction relationships across accounts..."),
    (5, "network", "Transaction graph constructed", "Tracing the movement of funds through network edges..."),
    (6, "patterns", "Transaction patterns analysed", "Identifying accounts with unusual transaction behaviour..."),
    (7, "ml_scores", "Risk scores calculated", "Calculating account-level risk scores..."),
    (8, "mule_accounts", "Mule accounts identified", "Filtering suspicious accounts exceeding risk threshold."),
    (9, "rings", "Mule rings identified", "Evaluating suspicious transaction networks..."),
    (10, "report", "Investigation summary generated", "Generating plain-English AI investigation summary."),
]


def _make_stages() -> list[dict[str, Any]]:
    return [{"step": s, "key": k, "title": t, "message": m, "status": "pending", "updated_at": None} for s, k, t, m in _AI_STAGE_DEFS]


def _mark_stage(stages: list[dict[str, Any]], step: int, status: str, message: str | None = None) -> None:
    now = time.time()
    for st in stages:
        if st["step"] < step and st["status"] in ("pending", "processing"):
            st["status"] = "completed"
            st["updated_at"] = now
        elif st["step"] == step:
            st["status"] = status
            if message:
                st["message"] = message
            st["updated_at"] = now


class UploadManager:
    """Manages chunked, resumable upload sessions on disk with cleanup and concurrency limits."""

    def __init__(self, temp_dir: Path = UPLOAD_TEMP_DIR) -> None:
        self.temp_dir = Path(temp_dir)
        self.temp_dir.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._sessions: dict[str, dict[str, Any]] = {}
        self._cancel_events: dict[str, threading.Event] = {}

    def _safe_paths(self, upload_id: str) -> tuple[Path, Path]:
        if not _UPLOAD_ID_RE.match(upload_id):
            raise UploadValidationError("Invalid upload_id format.")
        base = self.temp_dir.resolve()
        part_path = (base / f"{upload_id}.part").resolve()
        meta_path = (base / f"{upload_id}.meta.json").resolve()
        if part_path.parent != base or meta_path.parent != base:
            raise UploadValidationError("Path traversal rejected.")
        return part_path, meta_path

    def cleanup_stale(self) -> int:
        """Delete incomplete temporary files older than UPLOAD_SESSION_TIMEOUT_SECONDS."""
        cutoff = time.time() - UPLOAD_SESSION_TIMEOUT_SECONDS
        removed = 0
        for p in self.temp_dir.glob("*.part"):
            try:
                if p.stat().st_mtime < cutoff:
                    uid = p.stem
                    p.unlink(missing_ok=True)
                    (self.temp_dir / f"{uid}.meta.json").unlink(missing_ok=True)
                    with self._lock:
                        self._sessions.pop(uid, None)
                    removed += 1
            except OSError:
                pass
        return removed

    def _active_processing_count(self) -> int:
        return sum(1 for s in self._sessions.values() if s.get("status") == "processing")

    def _load_session(self, upload_id: str) -> dict[str, Any]:
        with self._lock:
            if upload_id in self._sessions:
                return self._sessions[upload_id]
            _, meta_path = self._safe_paths(upload_id)
            if not meta_path.exists():
                raise KeyError(f"Upload session '{upload_id}' not found.")
            data = json.loads(meta_path.read_text(encoding="utf-8"))
            data["received_chunks"] = set(data.get("received_chunks", []))
            self._sessions[upload_id] = data
            return data

    def _save_meta(self, session: dict[str, Any]) -> None:
        _, meta_path = self._safe_paths(session["upload_id"])
        serializable = {**session, "received_chunks": sorted(session["received_chunks"])}
        meta_path.write_text(json.dumps(json_safe(serializable)), encoding="utf-8")

    def init_session(
        self,
        filename: str,
        total_size: int,
        chunk_size: int = UPLOAD_CHUNK_SIZE,
        sha256: str | None = None,
    ) -> dict[str, Any]:
        """Initialize a new resumable chunked upload session after disk and size checks."""
        self.cleanup_stale()
        safe_name = sanitize_filename(filename)
        if not safe_name.lower().endswith((".csv", ".txt")):
            raise UploadValidationError("Only .csv or .txt files are permitted.")
        if total_size <= 0:
            raise UploadValidationError("File size must be > 0 bytes.")
        if total_size > MAX_UPLOAD_BYTES:
            raise UploadTooLargeError(f"File size {total_size} exceeds 2 GB ({MAX_UPLOAD_BYTES} bytes) limit.")
        check_disk_space(self.temp_dir, total_size)

        csize = max(64 * 1024, min(int(chunk_size), 16 * 1024 * 1024))
        total_chunks = int((total_size + csize - 1) // csize)
        upload_id = uuid.uuid4().hex
        part_path, _ = self._safe_paths(upload_id)

        with part_path.open("wb") as f:
            f.truncate(0)

        now = time.time()
        session: dict[str, Any] = {
            "upload_id": upload_id,
            "filename": safe_name,
            "total_size": int(total_size),
            "chunk_size": csize,
            "total_chunks": total_chunks,
            "expected_sha256": clean_text(sha256 or "", 64).lower() or None,
            "received_chunks": set(),
            "received_bytes": 0,
            "status": "uploading",
            "processed_rows": 0,
            "accepted": 0,
            "duplicates": 0,
            "skipped_old": 0,
            "rejected": 0,
            "alerts_count": 0,
            "errors": [],
            "elapsed_seconds": 0.0,
            "detail": "",
            "stages": _make_stages(),
            "created_at": now,
            "updated_at": now,
        }
        with self._lock:
            self._sessions[upload_id] = session
            self._cancel_events[upload_id] = threading.Event()
            self._save_meta(session)
        return self.get_status(upload_id)

    def write_chunk(self, upload_id: str, index: int, data: bytes) -> dict[str, Any]:
        """Write one chunk at its exact offset, validating size and initial magic bytes."""
        session = self._load_session(upload_id)
        if session["status"] not in ("uploading", "interrupted"):
            raise UploadValidationError(f"Cannot upload chunk while status is '{session['status']}'.")
        if index < 0 or index >= session["total_chunks"]:
            raise UploadValidationError(f"Chunk index {index} out of range [0, {session['total_chunks'] - 1}].")
        if len(data) == 0 or len(data) > session["chunk_size"]:
            raise UploadValidationError(f"Invalid chunk byte length {len(data)}.")
        offset = index * session["chunk_size"]
        if offset + len(data) > session["total_size"] or offset + len(data) > MAX_UPLOAD_BYTES:
            raise UploadTooLargeError("Chunk write exceeds declared file size or 2 GB limit.")
        if index == 0:
            validate_upload_header_bytes(data)

        part_path, _ = self._safe_paths(upload_id)
        mode = "r+b" if part_path.exists() else "wb"
        with self._lock:
            with part_path.open(mode) as f:
                f.seek(offset)
                f.write(data)
            if index not in session["received_chunks"]:
                session["received_chunks"].add(index)
                session["received_bytes"] += len(data)
            session["updated_at"] = time.time()
            self._save_meta(session)
        return self.get_status(upload_id)

    def start_processing(self, upload_id: str, engine: Any, actor: str = DEFAULT_ACTOR, column_mapping: dict[str, str] | None = None) -> dict[str, Any]:
        """Verify completeness & SHA-256, then stream-process the assembled CSV in a background thread."""
        session = self._load_session(upload_id)
        part_path, _ = self._safe_paths(upload_id)
        if session["status"] == "processing":
            return self.get_status(upload_id)
        if len(session["received_chunks"]) != session["total_chunks"] or session["received_bytes"] != session["total_size"]:
            raise UploadValidationError(
                f"Upload incomplete: {len(session['received_chunks'])}/{session['total_chunks']} chunks received."
            )
        if not part_path.exists() or part_path.stat().st_size != session["total_size"]:
            raise UploadValidationError("Assembled file size mismatch on disk.")

        if session.get("expected_sha256"):
            actual_sha = compute_file_sha256(part_path)
            if actual_sha != session["expected_sha256"]:
                raise UploadValidationError("SHA-256 integrity mismatch.")

        schema = inspect_file_schema(part_path, column_mapping=column_mapping)

        with self._lock:
            if self._active_processing_count() >= MAX_CONCURRENT_UPLOADS:
                raise TooManyUploadsError(f"Maximum of {MAX_CONCURRENT_UPLOADS} concurrent uploads in progress.")
            session["status"] = "processing"
            session["dataset_type"] = schema["dataset_type"]
            session["n_features"] = len(schema["numeric_columns"]) + len(schema["categorical_columns"])
            session["ml_status"] = schema["ml_compatibility"]["mode"]
            stages = session.setdefault("stages", _make_stages())
            _mark_stage(stages, 1, "completed", f"Received {session['filename']} ({session['total_size']:,} bytes).")
            _mark_stage(stages, 2, "completed", f"Identified {schema['format_label']}.")
            session["updated_at"] = time.time()
            cancel_ev = self._cancel_events.setdefault(upload_id, threading.Event())
            cancel_ev.clear()
            self._save_meta(session)

        engine.db.log_activity("dataset_uploaded", "upload", upload_id, actor=actor, prev_status="uploading", new_status="assembled", extra={"filename": session["filename"], "bytes": session["total_size"]})
        engine.db.log_activity("dataset_analysis_started", "analysis_session", upload_id, actor=actor, prev_status="assembled", new_status="processing", extra={"dataset_type": schema["dataset_type"]})

        def _worker() -> None:
            def _on_prog(prog: dict[str, Any]) -> None:
                with self._lock:
                    session.update(prog)
                    session["updated_at"] = time.time()

            def _on_stage(step: int, st_status: str, msg: str) -> None:
                with self._lock:
                    _mark_stage(session.setdefault("stages", _make_stages()), step, st_status, msg)
                    session["detail"] = msg
                    session["updated_at"] = time.time()
                    self._save_meta(session)

            try:
                summary = process_any_csv_streaming(
                    part_path,
                    engine,
                    dataset_name=session["filename"],
                    actor=actor,
                    cancel_event=cancel_ev,
                    progress_cb=_on_prog,
                    column_mapping=column_mapping,
                    stage_cb=_on_stage,
                )
                touched = summary.pop("touched_accounts", None)
                scope_set = set(touched) if touched else None
                analysis = None
                if schema["dataset_type"] == "transaction":
                    analysis = build_suspicious_analysis(
                        engine,
                        analysis_type="DATA_ANALYSIS",
                        scope_accounts=scope_set,
                        dataset_name=session["filename"],
                        session_id=upload_id,
                    )
                    engine.db.save_analysis_session(analysis, actor=actor)
                with self._lock:
                    session.update({k: v for k, v in summary.items() if k != "alerts"})
                    if analysis:
                        session["analysis_session_id"] = analysis["session_id"]
                        session["accounts_checked"] = analysis["accounts_checked"]
                        session["suspicious_count"] = analysis["suspicious_count"]
                        session["non_suspicious_count"] = analysis["non_suspicious_count"]
                        session["rings_detected"] = analysis["rings_detected"]
                        session["total_suspicious_amt"] = analysis["total_suspicious_amt"]
                    _mark_stage(session.setdefault("stages", _make_stages()), 10, "completed", "Investigation summary and suspicious-only analysis ready.")
                    session["status"] = "completed"
                    session["detail"] = "Dataset analysis completed successfully."
                    session["updated_at"] = time.time()
                    self._save_meta(session)
            except InterruptedError:
                with self._lock:
                    session["status"] = "cancelled"
                    session["detail"] = "Upload cancelled."
                    session["updated_at"] = time.time()
                    self._save_meta(session)
            except Exception as exc:
                with self._lock:
                    for st in session.setdefault("stages", _make_stages()):
                        if st["status"] == "processing":
                            st["status"] = "failed"
                            st["message"] = str(exc)
                    session["status"] = "failed"
                    session["detail"] = str(exc)
                    session["updated_at"] = time.time()
                    self._save_meta(session)
            finally:
                part_path.unlink(missing_ok=True)

        threading.Thread(target=_worker, name=f"upload-{upload_id[:8]}", daemon=True).start()
        return self.get_status(upload_id)

    def cancel_session(self, upload_id: str) -> dict[str, Any]:
        """Cancel an active upload/processing job and delete temporary files."""
        session = self._load_session(upload_id)
        part_path, meta_path = self._safe_paths(upload_id)
        with self._lock:
            ev = self._cancel_events.get(upload_id)
            if ev is not None:
                ev.set()
            session["status"] = "cancelled"
            session["detail"] = "Upload cancelled and temporary files removed."
            session["updated_at"] = time.time()
        part_path.unlink(missing_ok=True)
        meta_path.unlink(missing_ok=True)
        return self.get_status(upload_id)

    def get_status(self, upload_id: str) -> dict[str, Any]:
        """Return JSON-safe progress and state for an upload session."""
        session = self._load_session(upload_id)
        with self._lock:
            out = {**session, "received_chunks": sorted(session["received_chunks"])}
        return json_safe(out)

    def list_history(self, limit: int = 20) -> list[dict[str, Any]]:
        """List recent upload sessions ordered newest first."""
        items: list[dict[str, Any]] = []
        for meta in self.temp_dir.glob("*.meta.json"):
            try:
                data = json.loads(meta.read_text(encoding="utf-8"))
                data["received_chunks"] = len(data.get("received_chunks", []))
                items.append(data)
            except Exception:
                continue
        items.sort(key=lambda x: float(x.get("updated_at") or 0.0), reverse=True)
        return json_safe(items[:limit])
