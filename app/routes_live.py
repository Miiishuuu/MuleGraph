"""Live ingestion, CSV upload, alerts, WebSocket stream, and replay control routes."""

from __future__ import annotations

import csv
import io
import uuid
from typing import Any

import anyio
from fastapi import (
    APIRouter,
    Body,
    Depends,
    File,
    HTTPException,
    Query,
    Request,
    UploadFile,
    WebSocket,
    WebSocketDisconnect,
)
from fastapi.responses import Response

from app.deps import AlertHub, get_actor, get_engine, get_upload_manager
from app.schemas import AlertPatchIn, ReplaySpeedIn, TransactionIn, UploadCompleteIn, UploadInitIn
from core.account_features import inspect_csv_sample
from core.config import MAX_BATCH_SIZE, MAX_UPLOAD_BYTES, UPLOAD_STREAM_READ_BYTES
from core.engine import BatchTooLargeError, Engine
from core.security import csv_safe, json_safe
from core.uploads import (
    InsufficientStorageError,
    TooManyUploadsError,
    UploadManager,
    UploadTooLargeError,
    UploadValidationError,
    check_disk_space,
    process_any_csv_streaming,
    sanitize_filename,
    validate_upload_header_bytes,
)

router = APIRouter(tags=["live"])


@router.post("/api/transactions")
def post_transactions(
    payload: TransactionIn | list[TransactionIn] = Body(...),
    actor: str = Depends(get_actor),
    engine: Engine = Depends(get_engine),
) -> dict[str, Any]:
    """Ingest one or a batch of JSON transactions, rescore touched accounts, and emit alerts."""
    items = payload if isinstance(payload, list) else [payload]
    if len(items) > MAX_BATCH_SIZE:
        raise HTTPException(
            status_code=413,
            detail=f"Batch size {len(items)} exceeds maximum of {MAX_BATCH_SIZE}.",
        )
    batch = [item.model_dump() for item in items]
    try:
        return engine.ingest(batch, source="live", actor=actor, persist=True)
    except BatchTooLargeError as exc:
        raise HTTPException(status_code=413, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


def _raise_upload_http_error(exc: Exception) -> None:
    if isinstance(exc, UploadTooLargeError):
        raise HTTPException(status_code=413, detail=str(exc)) from exc
    if isinstance(exc, UploadValidationError):
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if isinstance(exc, InsufficientStorageError):
        raise HTTPException(status_code=507, detail=str(exc)) from exc
    if isinstance(exc, TooManyUploadsError):
        raise HTTPException(status_code=429, detail=str(exc)) from exc
    if isinstance(exc, KeyError):
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    raise exc


@router.post("/api/transactions/upload")
async def upload_transactions(
    file: UploadFile = File(...),
    actor: str = Depends(get_actor),
    engine: Engine = Depends(get_engine),
    upload_mgr: UploadManager = Depends(get_upload_manager),
) -> dict[str, Any]:
    """Stream-upload a CSV file up to 2 GB directly to temp disk and process in 50k-row chunks."""
    safe_name = sanitize_filename(file.filename or "upload.csv")
    if not safe_name.lower().endswith((".csv", ".txt")):
        raise HTTPException(status_code=422, detail="Only .csv or .txt files are accepted.")

    tmp_path = (upload_mgr.temp_dir.resolve() / f"direct_{uuid.uuid4().hex}.part").resolve()
    if tmp_path.parent != upload_mgr.temp_dir.resolve():
        raise HTTPException(status_code=422, detail="Invalid upload path.")

    total_bytes = 0
    try:
        check_disk_space(upload_mgr.temp_dir, 64 * 1024 * 1024)
        with tmp_path.open("wb") as out_f:
            first_chunk = True
            while True:
                chunk = await file.read(UPLOAD_STREAM_READ_BYTES)
                if not chunk:
                    break
                total_bytes += len(chunk)
                if total_bytes > MAX_UPLOAD_BYTES:
                    raise UploadTooLargeError(
                        f"Uploaded file exceeds 2 GB ({MAX_UPLOAD_BYTES} bytes) limit."
                    )
                if first_chunk:
                    validate_upload_header_bytes(chunk)
                    first_chunk = False
                out_f.write(chunk)
        if total_bytes == 0:
            raise UploadValidationError("Uploaded CSV is empty.")

        check_disk_space(upload_mgr.temp_dir, total_bytes)
        summary = await anyio.to_thread.run_sync(
            process_any_csv_streaming, tmp_path, engine, safe_name, actor
        )
        summary["bytes_processed"] = total_bytes
        return json_safe(summary)
    except (UploadTooLargeError, UploadValidationError, InsufficientStorageError, TooManyUploadsError) as exc:
        _raise_upload_http_error(exc)
    finally:
        await file.close()
        tmp_path.unlink(missing_ok=True)


@router.post("/api/uploads/preview")
async def upload_preview(file: UploadFile = File(...)) -> dict[str, Any]:
    """Inspect up to the first 64 KB of a CSV file and return detected schema, columns, and ML compatibility."""
    safe_name = sanitize_filename(file.filename or "upload.csv")
    try:
        sample = await file.read(65536)
    finally:
        await file.close()
    info = inspect_csv_sample(sample)
    if not safe_name.lower().endswith((".csv", ".txt")):
        info["dataset_type"] = "unsupported"
        info["validation_errors"] = ["Only .csv or .txt files are permitted."]
    info["filename"] = safe_name
    return json_safe(info)


@router.post("/api/uploads/init")
def upload_init(
    body: UploadInitIn,
    upload_mgr: UploadManager = Depends(get_upload_manager),
) -> dict[str, Any]:
    """Initialize a chunked, resumable 2 GB CSV upload session."""
    try:
        return upload_mgr.init_session(
            filename=body.filename,
            total_size=body.total_size,
            chunk_size=body.chunk_size,
            sha256=body.sha256,
        )
    except Exception as exc:
        _raise_upload_http_error(exc)


@router.put("/api/uploads/{upload_id}/chunk")
async def upload_chunk(
    upload_id: str,
    request: Request,
    index: int = Query(..., ge=0),
    upload_mgr: UploadManager = Depends(get_upload_manager),
) -> dict[str, Any]:
    """Receive one binary chunk up to chunk_size bytes and write it directly to temp disk."""
    try:
        status = upload_mgr.get_status(upload_id)
        max_chunk = int(status["chunk_size"])
        buf = bytearray()
        async for piece in request.stream():
            buf.extend(piece)
            if len(buf) > max_chunk:
                raise UploadTooLargeError(f"Chunk exceeds declared chunk_size ({max_chunk} bytes).")
        return upload_mgr.write_chunk(upload_id, index=index, data=bytes(buf))
    except Exception as exc:
        _raise_upload_http_error(exc)


@router.get("/api/uploads")
def list_upload_history(
    limit: int = Query(default=20, ge=1, le=100),
    upload_mgr: UploadManager = Depends(get_upload_manager),
) -> dict[str, Any]:
    """List recent chunked upload sessions and processing results."""
    return {"uploads": upload_mgr.list_history(limit=limit)}


@router.post("/api/uploads/{upload_id}/complete")
def upload_complete(
    upload_id: str,
    body: UploadCompleteIn | None = Body(default=None),
    actor: str = Depends(get_actor),
    engine: Engine = Depends(get_engine),
    upload_mgr: UploadManager = Depends(get_upload_manager),
) -> dict[str, Any]:
    """Verify assembled 2 GB CSV integrity and begin streaming background ingestion."""
    try:
        mapping = body.column_mapping if body is not None else None
        return upload_mgr.start_processing(upload_id, engine=engine, actor=actor, column_mapping=mapping)
    except Exception as exc:
        _raise_upload_http_error(exc)


@router.get("/api/uploads/{upload_id}")
def upload_status(
    upload_id: str,
    upload_mgr: UploadManager = Depends(get_upload_manager),
) -> dict[str, Any]:
    """Poll upload progress, processed rows, alerts, and completion status."""
    try:
        return upload_mgr.get_status(upload_id)
    except Exception as exc:
        _raise_upload_http_error(exc)


@router.delete("/api/uploads/{upload_id}")
def upload_cancel(
    upload_id: str,
    upload_mgr: UploadManager = Depends(get_upload_manager),
) -> dict[str, Any]:
    """Cancel an active or interrupted upload session and clean up temporary files."""
    try:
        return upload_mgr.cancel_session(upload_id)
    except Exception as exc:
        _raise_upload_http_error(exc)


@router.get("/api/live/feed")
def get_live_feed(
    limit: int = Query(default=80, ge=10, le=300),
    q: str = Query(default="", max_length=64),
    band: str | None = Query(default=None),
    engine: Engine = Depends(get_engine),
) -> dict[str, Any]:
    """Return recent live/window transactions enriched with current account risk scores."""
    return engine.live_feed(limit=limit, q=q, band=band)


@router.get("/api/alerts")
def list_alerts(
    since_id: int = Query(default=0, ge=0),
    status: str | None = Query(default=None),
    engine: Engine = Depends(get_engine),
) -> dict[str, Any]:
    """Return persisted alerts, optionally filtered by since_id and status."""
    return {"alerts": engine.get_alerts(since_id=since_id, status=status)}


@router.patch("/api/alerts/{alert_id}")
def patch_alert(
    alert_id: int,
    body: AlertPatchIn,
    actor: str = Depends(get_actor),
    engine: Engine = Depends(get_engine),
) -> dict[str, Any]:
    """Acknowledge, dismiss, or reopen an alert."""
    updated = engine.db.update_alert_status(alert_id, body.status, actor=actor)
    if updated is None:
        raise HTTPException(status_code=404, detail=f"Alert {alert_id} not found.")
    with engine._lock:
        for item in engine._alerts:
            if item.get("id") == alert_id:
                item["status"] = body.status
    return json_safe(updated)


@router.get("/api/export/alerts.csv")
def export_alerts_csv(engine: Engine = Depends(get_engine)) -> Response:
    """Export all alerts as a formula-injection-safe CSV download."""
    alerts = engine.get_alerts(since_id=0)
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(["id", "ts", "acc", "risk", "band", "status", "top_reason", "tx_id", "created_at"])
    for a in alerts:
        writer.writerow(
            [
                csv_safe(a.get("id")),
                csv_safe(a.get("ts")),
                csv_safe(a.get("acc")),
                csv_safe(a.get("risk")),
                csv_safe(a.get("band")),
                csv_safe(a.get("status")),
                csv_safe(a.get("top_reason")),
                csv_safe(a.get("tx_id")),
                csv_safe(a.get("created_at")),
            ]
        )
    return Response(
        content=buf.getvalue(),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="alerts.csv"'},
    )


@router.websocket("/ws/alerts")
async def ws_alerts(ws: WebSocket) -> None:
    """WebSocket stream pushing newly triggered alerts in real time."""
    hub: AlertHub = ws.app.state.hub
    await hub.connect(ws)
    try:
        while True:
            await ws.receive_text()
    except WebSocketDisconnect:
        hub.disconnect(ws)
    except Exception:
        hub.disconnect(ws)


@router.post("/api/replay/start")
def replay_start(actor: str = Depends(get_actor), engine: Engine = Depends(get_engine)) -> dict[str, Any]:
    res = engine.start_replay()
    engine.db.log_activity("live_monitoring_started", "stream", "simulated_replay", actor=actor, prev_status="idle", new_status="running", result="started")
    return json_safe(res)


@router.post("/api/replay/pause")
def replay_pause(engine: Engine = Depends(get_engine)) -> dict[str, Any]:
    return json_safe(engine.pause_replay())


@router.post("/api/replay/resume")
def replay_resume(engine: Engine = Depends(get_engine)) -> dict[str, Any]:
    return json_safe(engine.resume_replay())


@router.post("/api/replay/reset")
def replay_reset(engine: Engine = Depends(get_engine)) -> dict[str, Any]:
    return json_safe(engine.reset_replay())


@router.post("/api/replay/stop")
def replay_stop(actor: str = Depends(get_actor), engine: Engine = Depends(get_engine)) -> dict[str, Any]:
    res = engine.stop_replay()
    engine.db.log_activity("live_monitoring_stopped", "stream", "simulated_replay", actor=actor, prev_status="running", new_status="stopped", result="stopped")
    return json_safe(res)


@router.post("/api/replay/speed")
def replay_speed(body: ReplaySpeedIn, engine: Engine = Depends(get_engine)) -> dict[str, Any]:
    return json_safe(engine.set_replay_speed(body.speed))


@router.get("/api/replay/status")
def replay_status(engine: Engine = Depends(get_engine)) -> dict[str, Any]:
    return json_safe(engine.replay_status())
