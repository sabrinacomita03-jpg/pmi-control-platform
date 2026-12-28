from __future__ import annotations

import json
from decimal import Decimal
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from ..database import get_db
from ..models import AuditLog, BusinessUnit, Company, CompanyMembership, ConsentRecord, User
from ..security import get_current_context, hash_password, log_audit, require_role
from ..services.ade_connector import get_ade_integration_status
from ..services.exporters import create_tenant_backup

router = APIRouter(prefix="/api/company", tags=["company"])


class CompanyUpdate(BaseModel):
    name: Optional[str] = None
    vat_number: Optional[str] = None
    tax_code: Optional[str] = None
    vat_regime: Optional[str] = None
    sector: Optional[str] = None
    address: Optional[str] = None
    obsidian_vault_path: Optional[str] = None
    low_margin_threshold_pct: Optional[float] = None


class BusinessUnitCreate(BaseModel):
    code: str
    name: str
    unit_type: str = "store"
    category_focus: Optional[str] = None
    color: str = "#2563EB"


class InviteUserRequest(BaseModel):
    email: str
    full_name: str
    password: str = Field(..., min_length=8)
    role: str = "accountant"


class ConsentCreate(BaseModel):
    consent_type: str
    granted: bool
    note: Optional[str] = None


@router.get("/profile")
def get_profile(ctx: Dict[str, Any] = Depends(get_current_context), db: Session = Depends(get_db)) -> Dict[str, Any]:
    company: Company = ctx["company"]
    units = db.query(BusinessUnit).filter(BusinessUnit.company_id == company.id).order_by(BusinessUnit.id.asc()).all()
    members = (
        db.query(CompanyMembership, User)
        .join(User, CompanyMembership.user_id == User.id)
        .filter(CompanyMembership.company_id == company.id)
        .all()
    )
    consents = (
        db.query(ConsentRecord)
        .filter(ConsentRecord.company_id == company.id)
        .order_by(ConsentRecord.timestamp.desc())
        .limit(30)
        .all()
    )
    return {
        "company": {
            "id": company.id,
            "name": company.name,
            "vat_number": company.vat_number,
            "tax_code": company.tax_code,
            "vat_regime": company.vat_regime,
            "sector": company.sector,
            "address": company.address,
            "obsidian_vault_path": company.obsidian_vault_path,
            "low_margin_threshold_pct": float(company.low_margin_threshold_pct or 30),
        },
        "ade_status": get_ade_integration_status(company.vat_number or "", company.ade_status),
        "business_units": [
            {
                "id": u.id,
                "code": u.code,
                "name": u.name,
                "unit_type": u.unit_type,
                "category_focus": u.category_focus,
                "color": u.color,
                "is_active": u.is_active,
            }
            for u in units
        ],
        "users": [
            {
                "id": u.id,
                "email": u.email,
                "full_name": u.full_name,
                "role": m.role,
                "created_at": m.created_at.isoformat(),
            }
            for m, u in members
        ],
        "consents": [
            {
                "id": c.id,
                "consent_type": c.consent_type,
                "granted": c.granted,
                "note": c.note,
                "timestamp": c.timestamp.isoformat(),
            }
            for c in consents
        ],
    }


@router.put("/profile")
def update_profile(
    body: CompanyUpdate,
    ctx: Dict[str, Any] = Depends(require_role("owner", "manager")),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    company: Company = ctx["company"]
    for field in ("name", "vat_number", "tax_code", "sector", "address", "obsidian_vault_path"):
        val = getattr(body, field)
        if val is not None:
            setattr(company, field, val.strip() or None)
    if body.vat_regime in ("monthly", "quarterly"):
        company.vat_regime = body.vat_regime
    if body.low_margin_threshold_pct is not None:
        company.low_margin_threshold_pct = Decimal(str(body.low_margin_threshold_pct))

    log_audit(db, company.id, ctx["user"].id, "update_company_profile", "company", company.id)
    db.commit()
    return {"ok": True}


@router.post("/business-units")
def create_business_unit(
    body: BusinessUnitCreate,
    ctx: Dict[str, Any] = Depends(require_role("owner", "manager")),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    company: Company = ctx["company"]
    code = body.code.strip().upper().replace(" ", "_")[:32]
    if db.query(BusinessUnit).filter(BusinessUnit.company_id == company.id, BusinessUnit.code == code).first():
        raise HTTPException(status_code=409, detail="Codice punto vendita già esistente.")
    bu = BusinessUnit(
        company_id=company.id,
        code=code,
        name=body.name.strip(),
        unit_type=body.unit_type if body.unit_type in ("store", "headquarters") else "store",
        category_focus=body.category_focus,
        color=body.color or "#2563EB",
    )
    db.add(bu)
    db.flush()
    log_audit(db, company.id, ctx["user"].id, "create_business_unit", "business_unit", bu.id, {"name": bu.name})
    db.commit()
    return {"ok": True, "id": bu.id, "name": bu.name, "code": bu.code}


@router.post("/users")
def invite_user(
    body: InviteUserRequest,
    ctx: Dict[str, Any] = Depends(require_role("owner")),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    company: Company = ctx["company"]
    if body.role not in ("owner", "manager", "accountant", "staff"):
        raise HTTPException(status_code=400, detail="Ruolo non valido.")
    email = body.email.strip().lower()
    user = db.query(User).filter(User.email == email).first()
    if not user:
        user = User(email=email, full_name=body.full_name.strip(), password_hash=hash_password(body.password), is_active=True)
        db.add(user)
        db.flush()
    if db.query(CompanyMembership).filter(CompanyMembership.company_id == company.id, CompanyMembership.user_id == user.id).first():
        raise HTTPException(status_code=409, detail="Utente già presente in questa azienda.")
    db.add(CompanyMembership(company_id=company.id, user_id=user.id, role=body.role, invited_by=ctx["user"].id))
    log_audit(db, company.id, ctx["user"].id, "invite_user", "user", user.id, {"email": email, "role": body.role})
    db.commit()
    return {"ok": True, "user_id": user.id, "email": email, "role": body.role}


@router.post("/consents")
def add_consent(
    body: ConsentCreate,
    ctx: Dict[str, Any] = Depends(require_role("owner", "manager")),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    company: Company = ctx["company"]
    rec = ConsentRecord(
        company_id=company.id,
        user_id=ctx["user"].id,
        consent_type=body.consent_type,
        granted=body.granted,
        note=body.note,
    )
    db.add(rec)
    log_audit(db, company.id, ctx["user"].id, "consent_update", "consent", None, {"type": body.consent_type, "granted": body.granted})
    db.commit()
    return {"ok": True, "id": rec.id}


@router.get("/audit-logs")
def get_audit_logs(
    limit: int = 100,
    ctx: Dict[str, Any] = Depends(require_role("owner", "manager", "accountant")),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    company: Company = ctx["company"]
    logs = (
        db.query(AuditLog)
        .filter(AuditLog.company_id == company.id)
        .order_by(AuditLog.created_at.desc())
        .limit(min(limit, 300))
        .all()
    )
    users = {u.id: u.email for u in db.query(User).all()}
    return {
        "logs": [
            {
                "id": l.id,
                "action": l.action,
                "entity_type": l.entity_type,
                "entity_id": l.entity_id,
                "user_email": users.get(l.user_id, "Sistema"),
                "details": json.loads(l.details_json or "{}"),
                "ip_address": l.ip_address,
                "created_at": l.created_at.isoformat(),
            }
            for l in logs
        ]
    }


@router.get("/backup")
def download_backup(
    ctx: Dict[str, Any] = Depends(require_role("owner")),
    db: Session = Depends(get_db),
) -> Response:
    company: Company = ctx["company"]
    payload = create_tenant_backup(db, company)
    log_audit(db, company.id, ctx["user"].id, "download_backup", "company", company.id)
    db.commit()
    raw = json.dumps(payload, indent=2, ensure_ascii=False).encode("utf-8")
    return Response(
        content=raw,
        media_type="application/json",
        headers={"Content-Disposition": f'attachment; filename="backup_{company.name.lower().replace(" ", "_")}.json"'},
    )
