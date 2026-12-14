"""Case management, audit log, settings, and database admin REST routes."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query

from app.deps import get_actor, get_engine
from app.schemas import CaseCreateIn, CaseNoteIn, CasePatchIn, FreezeActionIn, ResetLiveIn, SettingsIn
from core.engine import Engine
from core.security import json_safe

router = APIRouter(prefix="/api", tags=["cases"])


@router.post("/cases")
def create_case(
    body: CaseCreateIn,
    actor: str = Depends(get_actor),
    engine: Engine = Depends(get_engine),
) -> dict[str, Any]:
    """Create an investigation case from a ring_id or an explicit account list."""
    accounts = list(body.accounts or [])
    ring_key: str | None = None
    summary = body.summary or ""
    title = body.title

    if body.ring_id is not None:
        rings = engine.rings(k=body.k, min_size=body.min_size)
        ring = next((r for r in rings if r["id"] == body.ring_id), None)
        if ring is None:
            raise HTTPException(status_code=404, detail=f"Ring {body.ring_id} not found.")
        accounts = ring["accounts"]
        ring_key = ring["ring_key"]
        if not summary:
            summary = ring["summary"]
        if not title:
            title = f"Ring #{ring['id']} ({ring['shape']})"

    if not accounts:
        raise HTTPException(
            status_code=422,
            detail="Provide either a valid ring_id or a non-empty accounts list.",
        )

    created = engine.db.create_case(
        title=title or f"Account Investigation ({accounts[0]})",
        accounts=accounts,
        ring_key=ring_key,
        priority=body.priority,
        summary=summary,
        assignee=body.assignee or "",
        actor=actor,
    )
    return json_safe(created)


@router.get("/cases")
def list_cases(
    status: str | None = Query(default=None),
    engine: Engine = Depends(get_engine),
) -> dict[str, Any]:
    """List investigation cases optionally filtered by status."""
    return json_safe({"cases": engine.db.list_cases(status=status)})


@router.get("/cases/{case_id}")
def get_case(case_id: int, engine: Engine = Depends(get_engine)) -> dict[str, Any]:
    """Return full case details including linked accounts, notes, and audit trail."""
    case = engine.db.get_case(case_id)
    if case is None:
        raise HTTPException(status_code=404, detail=f"Case {case_id} not found.")
    return json_safe(case)


@router.patch("/cases/{case_id}")
def patch_case(
    case_id: int,
    body: CasePatchIn,
    actor: str = Depends(get_actor),
    engine: Engine = Depends(get_engine),
) -> dict[str, Any]:
    """Update case status, priority, or assignee."""
    updated = engine.db.update_case(
        case_id=case_id,
        status=body.status,
        priority=body.priority,
        assignee=body.assignee,
        actor=actor,
    )
    if updated is None:
        raise HTTPException(status_code=404, detail=f"Case {case_id} not found.")
    return json_safe(updated)


@router.post("/cases/{case_id}/notes")
def add_case_note(
    case_id: int,
    body: CaseNoteIn,
    actor: str = Depends(get_actor),
    engine: Engine = Depends(get_engine),
) -> dict[str, Any]:
    """Append an investigator note to a case."""
    note = engine.db.add_case_note(case_id=case_id, note=body.note, actor=actor)
    if note is None:
        raise HTTPException(status_code=404, detail=f"Case {case_id} not found.")
    return json_safe(note)


@router.get("/audit")
def list_audit(
    limit: int = Query(default=100, ge=1, le=500),
    engine: Engine = Depends(get_engine),
) -> dict[str, Any]:
    """Return recent audit log entries."""
    return json_safe({"audit": engine.db.list_audit(limit=limit)})


@router.get("/settings")
def get_settings(engine: Engine = Depends(get_engine)) -> dict[str, Any]:
    """Return current alert threshold and dedupe settings."""
    return json_safe(engine.db.get_settings())


@router.put("/settings")
def put_settings(
    body: SettingsIn,
    actor: str = Depends(get_actor),
    engine: Engine = Depends(get_engine),
) -> dict[str, Any]:
    """Update alert/critical thresholds, auto-simulated freeze policy, and dedupe window."""
    updated = engine.db.update_settings(
        alert_threshold=body.alert_threshold,
        alert_dedupe_minutes=body.alert_dedupe_minutes,
        actor=actor,
        critical_threshold=body.critical_threshold,
        auto_simulated_freeze=body.auto_simulated_freeze,
    )
    engine.invalidate_read_caches()
    return json_safe(updated)


@router.get("/db/stats")
def db_stats(engine: Engine = Depends(get_engine)) -> dict[str, Any]:
    """Return SQLite database row counts and file size."""
    return json_safe(engine.db.stats())


@router.post("/admin/reset-live")
def reset_live(
    body: ResetLiveIn,
    actor: str = Depends(get_actor),
    engine: Engine = Depends(get_engine),
) -> dict[str, Any]:
    """Clear live/upload transactions, live accounts, and alerts (requires confirm:true)."""
    if not body.confirm:
        raise HTTPException(status_code=400, detail="Reset requires confirm: true.")
    return json_safe({"status": "ok", **engine.reset_live(actor=actor)})


@router.get("/freeze-recommendations")
def list_freeze_recommendations(
    acc: str | None = Query(default=None),
    limit: int = Query(default=100, ge=1, le=500),
    engine: Engine = Depends(get_engine),
) -> dict[str, Any]:
    """List freeze recommendations and simulated freeze actions."""
    return json_safe({"recommendations": engine.db.list_freeze_recommendations(acc=acc, limit=limit)})


@router.post("/accounts/{acc}/freeze-recommend")
def recommend_freeze(
    acc: str,
    body: FreezeActionIn,
    actor: str = Depends(get_actor),
    engine: Engine = Depends(get_engine),
) -> dict[str, Any]:
    """Create a freeze recommendation for a suspicious account (does not freeze any real account)."""
    info = engine.account(acc)
    if info is None:
        raise HTTPException(status_code=404, detail=f"Account '{acc}' not found.")
    rec = engine.db.create_freeze_recommendation(
        acc=acc,
        ring_id=body.ring_id or info.get("ring_id"),
        risk_score=float(info["risk"]),
        evidence={"rules": info.get("rules", []), "reasons": info.get("reasons", [])},
        reason=body.rationale or (info["reasons"][0]["text"] if info.get("reasons") else "Investigator freeze recommendation"),
        actor=actor,
    )
    engine.invalidate_read_caches()
    return json_safe(rec)


@router.post("/accounts/{acc}/freeze-approve")
def approve_freeze(
    acc: str,
    body: FreezeActionIn,
    actor: str = Depends(get_actor),
    engine: Engine = Depends(get_engine),
) -> dict[str, Any]:
    """Record investigator approval for a freeze recommendation (transitions to Freeze Requested)."""
    recs = engine.db.list_freeze_recommendations(acc=acc, limit=20)
    target_id = body.rec_id or (recs[0]["id"] if recs else None)
    if target_id is None:
        info = engine.account(acc)
        if info is None:
            raise HTTPException(status_code=404, detail=f"Account '{acc}' not found.")
        created = engine.db.create_freeze_recommendation(
            acc=acc,
            ring_id=body.ring_id or info.get("ring_id"),
            risk_score=float(info["risk"]),
            evidence={"reasons": info.get("reasons", [])},
            reason=body.rationale or "Approved for freeze review",
            actor=actor,
        )
        target_id = created["id"]
    updated = engine.db.update_freeze_recommendation(target_id, action_status="approved", actor=actor)
    engine.invalidate_read_caches()
    return json_safe(updated)


@router.post("/accounts/{acc}/freeze-simulate")
def simulate_freeze(
    acc: str,
    body: FreezeActionIn,
    actor: str = Depends(get_actor),
    engine: Engine = Depends(get_engine),
) -> dict[str, Any]:
    """Execute a clearly labelled SIMULATED freeze action in the local database (no bank integration connected)."""
    recs = engine.db.list_freeze_recommendations(acc=acc, limit=20)
    target_id = body.rec_id or (recs[0]["id"] if recs else None)
    if target_id is None:
        info = engine.account(acc)
        if info is None:
            raise HTTPException(status_code=404, detail=f"Account '{acc}' not found.")
        created = engine.db.create_freeze_recommendation(
            acc=acc,
            ring_id=body.ring_id or info.get("ring_id"),
            risk_score=float(info["risk"]),
            evidence={"reasons": info.get("reasons", [])},
            reason=body.rationale or "Simulated freeze action",
            actor=actor,
        )
        target_id = created["id"]
    updated = engine.db.update_freeze_recommendation(target_id, action_status="simulated_frozen", actor=actor)
    engine.invalidate_read_caches()
    return json_safe(updated)


@router.post("/accounts/{acc}/clear")
def clear_account_status(
    acc: str,
    body: FreezeActionIn,
    actor: str = Depends(get_actor),
    engine: Engine = Depends(get_engine),
) -> dict[str, Any]:
    """Mark an account as Cleared in investigator workflow."""
    info = engine.account(acc)
    if info is None:
        raise HTTPException(status_code=404, detail=f"Account '{acc}' not found.")
    st = engine.db.set_account_status(
        acc,
        "Cleared",
        freeze_reason=body.rationale or "Cleared after investigator review",
        actor=actor,
        simulated=True,
        action_name="account_clear",
    )
    engine.invalidate_read_caches()
    return json_safe(st)
