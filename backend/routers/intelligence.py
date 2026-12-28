from __future__ import annotations

import json
from datetime import date
from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session

from ..database import get_db
from ..models import AlertRecord, Company, DecisionRecord, ExternalIndicator
from ..security import get_current_context, log_audit, require_role
from ..services.ai_alerts import refresh_external_indicators, run_alert_analysis
from ..services.obsidian_sync import (
    export_alerts_to_obsidian,
    export_report_to_obsidian,
    get_vault_overview,
    record_decision_and_sync,
    search_vault_notes,
)

router = APIRouter(prefix="/api/intelligence", tags=["intelligence"])


class DecisionCreate(BaseModel):
    title: str
    context: str
    expected_impact: Optional[str] = ""
    business_unit_id: Optional[int] = None
    related_alert_id: Optional[int] = None
    decision_date: Optional[date] = None


class ReportExportReq(BaseModel):
    year: int = date.today().year
    month: Optional[int] = None
    business_unit_id: Optional[int] = None


@router.get("/alerts")
def list_alerts(
    include_resolved: bool = False,
    ctx: Dict[str, Any] = Depends(get_current_context),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    cid = ctx["company"].id
    q = db.query(AlertRecord).filter(AlertRecord.company_id == cid)
    if not include_resolved:
        q = q.filter(AlertRecord.is_resolved == False)
    rows = q.order_by(AlertRecord.created_at.desc()).limit(100).all()
    return {
        "unread_count": sum(1 for r in rows if not r.is_read and not r.is_resolved),
        "alerts": [
            {
                "id": a.id,
                "severity": a.severity,
                "category": a.category,
                "title": a.title,
                "what_happened": a.what_happened,
                "supporting_data": json.loads(a.supporting_data_json or "{}"),
                "why_important": a.why_important,
                "consequence": a.consequence,
                "recommended_action": a.recommended_action,
                "is_read": a.is_read,
                "is_resolved": a.is_resolved,
                "created_at": a.created_at.isoformat(),
            }
            for a in rows
        ],
    }


@router.post("/alerts/analyze")
def analyze_alerts(
    year: int = date.today().year,
    ctx: Dict[str, Any] = Depends(get_current_context),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    return run_alert_analysis(db, ctx["company"], year)


@router.post("/alerts/{alert_id}/resolve")
def resolve_alert(
    alert_id: int,
    ctx: Dict[str, Any] = Depends(get_current_context),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    a = db.query(AlertRecord).filter(AlertRecord.id == alert_id, AlertRecord.company_id == ctx["company"].id).first()
    if not a:
        raise HTTPException(status_code=404, detail="Alert non trovato.")
    a.is_resolved = True
    a.is_read = True
    db.commit()
    return {"ok": True}


@router.get("/macro")
def get_macro(db: Session = Depends(get_db), _ctx: Dict[str, Any] = Depends(get_current_context)) -> Dict[str, Any]:
    rows = db.query(ExternalIndicator).order_by(ExternalIndicator.category.asc()).all()
    return {
        "indicators": [
            {
                "code": r.indicator_code,
                "title": r.title,
                "category": r.category,
                "value_text": r.value_text,
                "numeric_value": float(r.numeric_value) if r.numeric_value is not None else None,
                "period_label": r.period_label,
                "source_name": r.source_name,
                "source_url": r.source_url,
                "observed_date": r.observed_date.isoformat() if r.observed_date else None,
                "relevance_note": r.relevance_note,
                "fetched_at": r.fetched_at.isoformat(),
            }
            for r in rows
        ]
    }


@router.post("/macro/refresh")
def refresh_macro(db: Session = Depends(get_db), _ctx: Dict[str, Any] = Depends(get_current_context)) -> Dict[str, Any]:
    return refresh_external_indicators(db)


@router.get("/obsidian/overview")
def obsidian_overview(ctx: Dict[str, Any] = Depends(get_current_context)) -> Dict[str, Any]:
    return get_vault_overview(ctx["company"].obsidian_vault_path)


@router.get("/obsidian/search")
def obsidian_search(q: str = "", ctx: Dict[str, Any] = Depends(get_current_context)) -> Dict[str, Any]:
    try:
        return {"results": search_vault_notes(ctx["company"].obsidian_vault_path, q)}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post("/obsidian/export-report")
def obsidian_export_report(
    body: ReportExportReq,
    ctx: Dict[str, Any] = Depends(require_role("owner", "manager", "accountant")),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    try:
        res = export_report_to_obsidian(db, ctx["company"], body.year, body.month, body.business_unit_id)
        log_audit(db, ctx["company"].id, ctx["user"].id, "obsidian_export_report", "obsidian", res.get("rel_path"))
        db.commit()
        return res
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post("/obsidian/export-alerts")
def obsidian_export_alerts(
    ctx: Dict[str, Any] = Depends(require_role("owner", "manager", "accountant")),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    try:
        return export_alerts_to_obsidian(db, ctx["company"])
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.get("/decisions")
def list_decisions(ctx: Dict[str, Any] = Depends(get_current_context), db: Session = Depends(get_db)) -> Dict[str, Any]:
    rows = (
        db.query(DecisionRecord)
        .filter(DecisionRecord.company_id == ctx["company"].id)
        .order_by(DecisionRecord.decision_date.desc(), DecisionRecord.id.desc())
        .all()
    )
    return {
        "decisions": [
            {
                "id": d.id,
                "title": d.title,
                "decision_date": d.decision_date.isoformat(),
                "context": d.context,
                "expected_impact": d.expected_impact,
                "kpi_snapshot": json.loads(d.kpi_snapshot_json or "{}"),
                "obsidian_note_rel_path": d.obsidian_note_rel_path,
                "status": d.status,
            }
            for d in rows
        ]
    }


@router.post("/decisions")
def create_decision(
    body: DecisionCreate,
    ctx: Dict[str, Any] = Depends(require_role("owner", "manager")),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    company: Company = ctx["company"]
    res = record_decision_and_sync(
        db=db,
        company=company,
        title=body.title.strip(),
        context=body.context.strip(),
        expected_impact=(body.expected_impact or "").strip(),
        business_unit_id=body.business_unit_id,
        related_alert_id=body.related_alert_id,
        decision_date=body.decision_date,
    )
    log_audit(db, company.id, ctx["user"].id, "create_decision", "decision", res.get("id"))
    db.commit()
    return res
