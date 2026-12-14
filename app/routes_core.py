"""Core read/analytics REST routes (health, overview, rings, accounts, search, metrics)."""

from __future__ import annotations

import csv
import importlib.util
import io
import json
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import FileResponse, Response

from app.deps import get_actor, get_engine
from app.schemas import AssistantQueryIn, ReportGenerateIn
from core.analysis import build_suspicious_analysis
from core.config import DEFAULT_K, DEFAULT_MIN_RING_SIZE, risk_band
from core.engine import Engine
from core.intelligence import GroundedAssistant, compute_account_deep_profile, compute_ring_deep_report
from core.reports import build_ring_pdf_report, persist_analysis_report
from core.security import json_safe, csv_safe

router = APIRouter(prefix="/api", tags=["core"])


@router.get("/health")
def health(engine: Engine = Depends(get_engine)) -> dict[str, Any]:
    """Return service health, dataset source, window size, and DB status."""
    db_ok = True
    try:
        engine.db.user_version()
    except Exception:
        db_ok = False
    torch_installed = importlib.util.find_spec("torch") is not None
    return json_safe(
        {
            "status": "ok" if db_ok else "degraded",
            "source": engine.meta.get("source", "demo"),
            "n_accounts": engine.meta.get("n_accounts", 0),
            "window_seconds": engine.window_seconds,
            "torch": bool(engine.meta.get("torch_used", False) or torch_installed),
            "db_ok": db_ok,
            "version": engine._version,
        }
    )


@router.get("/overview")
def overview(
    k: int = Query(default=DEFAULT_K, ge=10, le=5000),
    engine: Engine = Depends(get_engine),
) -> dict[str, Any]:
    """Return top-K KPI summary metrics."""
    return engine.overview(k=k)


@router.get("/rings")
def rings(
    k: int = Query(default=DEFAULT_K, ge=10, le=5000),
    min_size: int = Query(default=DEFAULT_MIN_RING_SIZE, ge=2, le=100),
    engine: Engine = Depends(get_engine),
) -> dict[str, Any]:
    """Return detected money-laundering rings sorted by total risk."""
    return json_safe({"rings": engine.rings(k=k, min_size=min_size), "k": k, "min_size": min_size})


@router.get("/rings/{ring_id}/graph")
def ring_graph(
    ring_id: int,
    neighbours: bool = Query(default=True),
    max_edges: int = Query(default=250, ge=10, le=1000),
    k: int = Query(default=DEFAULT_K, ge=10, le=5000),
    min_size: int = Query(default=DEFAULT_MIN_RING_SIZE, ge=2, le=100),
    engine: Engine = Depends(get_engine),
) -> dict[str, Any]:
    """Return Cytoscape nodes and edges for the requested ring."""
    data = engine.ring_graph(
        ring_id=ring_id,
        neighbours=neighbours,
        max_edges=max_edges,
        k=k,
        min_size=min_size,
    )
    if data is None:
        raise HTTPException(status_code=404, detail=f"Ring {ring_id} not found for k={k}, min_size={min_size}.")
    return data


@router.get("/rings/{ring_id}/case.csv")
def ring_case_csv(
    ring_id: int,
    k: int = Query(default=DEFAULT_K, ge=10, le=5000),
    min_size: int = Query(default=DEFAULT_MIN_RING_SIZE, ge=2, le=100),
    engine: Engine = Depends(get_engine),
) -> Response:
    """Export a formula-injection-safe CSV summary for all accounts in a ring."""
    rings_list = engine.rings(k=k, min_size=min_size)
    target = next((r for r in rings_list if r["id"] == ring_id), None)
    if target is None:
        raise HTTPException(status_code=404, detail=f"Ring {ring_id} not found.")

    scores_df = engine._get_merged_scores()
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(
        [
            "ring_id",
            "ring_key",
            "shape",
            "account",
            "risk",
            "band",
            "rule_score",
            "out_cnt",
            "in_cnt",
            "passthru_cnt",
            "summary",
        ]
    )
    for acc in target["accounts"]:
        if acc in scores_df.index:
            row = scores_df.loc[acc]
            risk = float(row["risk"])
            rule_score = int(round(float(row.get("rule_score", 0))))
            out_cnt = int(round(float(row.get("out_cnt", 0))))
            in_cnt = int(round(float(row.get("in_cnt", 0))))
            pt_cnt = int(round(float(row.get("passthru_cnt", 0))))
        else:
            risk = 0.0
            rule_score = out_cnt = in_cnt = pt_cnt = 0
        writer.writerow(
            [
                csv_safe(target["id"]),
                csv_safe(target["ring_key"]),
                csv_safe(target["shape"]),
                csv_safe(acc),
                csv_safe(f"{risk:.4f}"),
                csv_safe(risk_band(risk)),
                csv_safe(rule_score),
                csv_safe(out_cnt),
                csv_safe(in_cnt),
                csv_safe(pt_cnt),
                csv_safe(target["summary"]),
            ]
        )
    return Response(
        content=buf.getvalue(),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="ring_{ring_id}_case.csv"'},
    )


@router.get("/accounts/{acc}")
def get_account(acc: str, engine: Engine = Depends(get_engine)) -> dict[str, Any]:
    """Return full risk score, rules, explanations, and counterparties for an account."""
    data = engine.account(acc)
    if data is None:
        raise HTTPException(status_code=404, detail=f"Account '{acc}' not found in current window.")
    return data


@router.get("/accounts/{acc}/transactions")
def get_account_transactions(
    acc: str,
    limit: int = Query(default=500, ge=1, le=2000),
    engine: Engine = Depends(get_engine),
) -> dict[str, Any]:
    """Return recent transactions involving an account."""
    txs = engine.account_tx(acc, limit=limit)
    if txs is None:
        raise HTTPException(status_code=404, detail=f"Account '{acc}' not found in current window.")
    return json_safe({"acc": acc, "transactions": txs})


@router.get("/search")
def search_accounts(
    q: str = Query(default="", max_length=64),
    limit: int = Query(default=10, ge=1, le=50),
    engine: Engine = Depends(get_engine),
) -> dict[str, Any]:
    """Prefix-search accounts sorted by risk."""
    return {"results": engine.search(q, limit=limit)}


@router.get("/metrics")
def get_metrics(engine: Engine = Depends(get_engine)) -> dict[str, Any]:
    """Return ablation metrics table and precision/recall vs K curve."""
    return engine.metrics()


@router.get("/datasets")
def list_datasets(engine: Engine = Depends(get_engine)) -> dict[str, Any]:
    """Return imported account-level feature datasets and metadata."""
    return json_safe({"datasets": engine.db.list_datasets()})


@router.get("/datasets/{dataset_id}")
def get_dataset(
    dataset_id: int,
    q: str = Query(default="", max_length=64),
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    engine: Engine = Depends(get_engine),
) -> dict[str, Any]:
    """Return metadata, feature statistics, ML summary, and paginated records for an imported dataset."""
    data = engine.db.get_dataset(dataset_id=dataset_id, search=q, limit=limit, offset=offset)
    if data is None:
        raise HTTPException(status_code=404, detail=f"Dataset {dataset_id} not found.")
    return json_safe(data)


@router.get("/rings/{ring_id}/report")
def get_ring_report(
    ring_id: int,
    k: int = Query(default=DEFAULT_K, ge=10, le=5000),
    min_size: int = Query(default=DEFAULT_MIN_RING_SIZE, ge=2, le=100),
    engine: Engine = Depends(get_engine),
) -> dict[str, Any]:
    """Return full mule-ring investigation report including breakdown, hops, and explanations."""
    rep = compute_ring_deep_report(engine, ring_id=ring_id, k=k, min_size=min_size)
    if rep is None:
        raise HTTPException(status_code=404, detail=f"Ring {ring_id} not found for k={k}, min_size={min_size}.")
    return rep


@router.get("/rings/{ring_id}/report.pdf")
def download_ring_pdf(
    ring_id: int,
    k: int = Query(default=DEFAULT_K, ge=10, le=5000),
    min_size: int = Query(default=DEFAULT_MIN_RING_SIZE, ge=2, le=100),
    actor: str = Depends(get_actor),
    engine: Engine = Depends(get_engine),
) -> Response:
    """Generate and download a PDF investigation dossier for a mule ring."""
    rep = compute_ring_deep_report(engine, ring_id=ring_id, k=k, min_size=min_size)
    if rep is None:
        raise HTTPException(status_code=404, detail=f"Ring {ring_id} not found.")
    pdf_bytes = build_ring_pdf_report(rep)
    engine.db.log_report_export("ring", str(ring_id), "pdf", actor=actor)
    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="mulegraph_ring_{ring_id:03d}_report.pdf"'},
    )


@router.get("/rings/{ring_id}/report.json")
def download_ring_json(
    ring_id: int,
    k: int = Query(default=DEFAULT_K, ge=10, le=5000),
    min_size: int = Query(default=DEFAULT_MIN_RING_SIZE, ge=2, le=100),
    actor: str = Depends(get_actor),
    engine: Engine = Depends(get_engine),
) -> Response:
    """Download structured JSON dossier for a mule ring."""
    rep = compute_ring_deep_report(engine, ring_id=ring_id, k=k, min_size=min_size)
    if rep is None:
        raise HTTPException(status_code=404, detail=f"Ring {ring_id} not found.")
    engine.db.log_report_export("ring", str(ring_id), "json", actor=actor)
    return Response(
        content=json.dumps(rep, indent=2),
        media_type="application/json; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="mulegraph_ring_{ring_id:03d}_report.json"'},
    )


@router.get("/accounts/{acc}/deep")
def get_account_deep(acc: str, engine: Engine = Depends(get_engine)) -> dict[str, Any]:
    """Return advanced account intelligence: centralities, counterparty network, explanations, and status."""
    prof = compute_account_deep_profile(engine, acc)
    if prof is None:
        raise HTTPException(status_code=404, detail=f"Account '{acc}' not found in current window.")
    return prof


@router.get("/accounts/{acc}/status")
def get_account_status(acc: str, engine: Engine = Depends(get_engine)) -> dict[str, Any]:
    """Return current governance/freeze status and freeze recommendations for an account."""
    prof = compute_account_deep_profile(engine, acc)
    if prof is None:
        raise HTTPException(status_code=404, detail=f"Account '{acc}' not found in current window.")
    return json_safe({
        "acc": acc,
        "model_risk": prof["risk"],
        "threshold": prof["threshold"],
        "detection_status": prof["detection_status"],
        "status_record": prof["status_record"],
        "freeze_recommendations": prof["freeze_recommendations"],
    })


_ASSISTANT = GroundedAssistant()


@router.post("/assistant/query")
def query_assistant(
    body: AssistantQueryIn,
    engine: Engine = Depends(get_engine),
) -> dict[str, Any]:
    """Run deterministic grounded investigation query against live backend data."""
    return json_safe(_ASSISTANT.answer(engine, query=body.query, ring_id=body.ring_id, acc=body.acc))


@router.get("/analyses/live")
def get_live_analysis(engine: Engine = Depends(get_engine)) -> dict[str, Any]:
    """Return suspicious-only accounts, counts, rings, and layman AI summary for Live Intelligence."""
    return build_suspicious_analysis(engine, analysis_type="LIVE", dataset_name="Live Transaction Stream")


@router.get("/analyses/session/{session_id}")
def get_analysis_session(session_id: str, engine: Engine = Depends(get_engine)) -> dict[str, Any]:
    """Return stored analysis session results (suspicious accounts only + AI summary)."""
    sess = engine.db.get_analysis_session(session_id)
    if sess is None:
        raise HTTPException(status_code=404, detail=f"Analysis session '{session_id}' not found.")
    return json_safe(sess)


@router.post("/reports/generate")
def generate_persistent_report(
    body: ReportGenerateIn,
    actor: str = Depends(get_actor),
    engine: Engine = Depends(get_engine),
) -> dict[str, Any]:
    """Generate and permanently save a LIVE or DATA_ANALYSIS investigation report (PDF, JSON, PNG, CSV)."""
    analysis = None
    if body.session_id:
        analysis = engine.db.get_analysis_session(body.session_id)
    if analysis is None:
        analysis = build_suspicious_analysis(engine, analysis_type=body.analysis_type)
    if body.ring_id is not None:
        ring_rep = compute_ring_deep_report(engine, ring_id=body.ring_id)
        if ring_rep is not None:
            analysis["primary_ring_report"] = ring_rep
    reports_root = engine.db.path.parent / "reports"
    saved = persist_analysis_report(engine, analysis, actor=actor, reports_root=reports_root)
    return json_safe(saved)


@router.get("/reports")
def list_persistent_reports(
    analysis_type: str | None = Query(default=None),
    q: str = Query(default="", max_length=64),
    limit: int = Query(default=100, ge=1, le=500),
    engine: Engine = Depends(get_engine),
) -> dict[str, Any]:
    """List permanently stored investigation reports across restarts."""
    return json_safe({"reports": engine.db.list_generated_reports(analysis_type=analysis_type, search=q, limit=limit)})


@router.get("/reports/{report_id}")
def get_persistent_report(report_id: str, engine: Engine = Depends(get_engine)) -> dict[str, Any]:
    """Reopen a saved investigation report snapshot by numeric ID or REPORT_XXX code."""
    row = engine.db.get_generated_report(report_id)
    if row is None:
        raise HTTPException(status_code=404, detail=f"Report '{report_id}' not found.")
    from pathlib import Path
    jp = Path(row["json_path"]) if row.get("json_path") else None
    if jp and jp.exists():
        snap = json.loads(jp.read_text(encoding="utf-8"))
        return json_safe({**snap, **row})
    return json_safe(row)


@router.get("/reports/{report_id}/pdf")
def download_persistent_report_pdf(
    report_id: str,
    actor: str = Depends(get_actor),
    engine: Engine = Depends(get_engine),
) -> FileResponse:
    """Download permanent PDF report file and record compliance audit entry."""
    row = engine.db.get_generated_report(report_id)
    if row is None or not row.get("pdf_path"):
        raise HTTPException(status_code=404, detail=f"PDF report '{report_id}' not found.")
    engine.db.log_report_export("report", str(row["report_code"]), "pdf", actor=actor)
    return FileResponse(row["pdf_path"], media_type="application/pdf", filename=f"{row['report_code']}.pdf")


@router.get("/reports/{report_id}/csv")
def download_persistent_report_csv(
    report_id: str,
    actor: str = Depends(get_actor),
    engine: Engine = Depends(get_engine),
) -> FileResponse:
    """Download permanent CSV evidence file and record compliance audit entry."""
    row = engine.db.get_generated_report(report_id)
    if row is None or not row.get("csv_path"):
        raise HTTPException(status_code=404, detail=f"CSV evidence '{report_id}' not found.")
    engine.db.log_report_export("report", str(row["report_code"]), "csv", actor=actor)
    return FileResponse(row["csv_path"], media_type="text/csv", filename=f"{row['report_code']}_transactions.csv")


@router.get("/reports/{report_id}/graph.png")
def get_persistent_report_png(report_id: str, engine: Engine = Depends(get_engine)) -> FileResponse:
    """Serve permanently saved mule-ring graph PNG for a stored report."""
    row = engine.db.get_generated_report(report_id)
    if row is None or not row.get("png_path"):
        raise HTTPException(status_code=404, detail=f"Graph PNG for report '{report_id}' not found.")
    return FileResponse(row["png_path"], media_type="image/png", filename=f"{row['report_code']}_graph.png")
