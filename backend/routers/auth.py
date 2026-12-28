from __future__ import annotations

from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from ..config import SESSION_COOKIE_NAME
from ..database import get_db
from ..models import BusinessUnit, Company, CompanyMembership, ConsentRecord, User
from ..security import (
    create_access_token,
    get_current_context,
    hash_password,
    log_audit,
    verify_password,
)

router = APIRouter(prefix="/api/auth", tags=["auth"])


class LoginRequest(BaseModel):
    email: str
    password: str
    company_id: Optional[int] = None


class BusinessUnitSeed(BaseModel):
    name: str
    code: Optional[str] = None
    unit_type: str = "store"
    category_focus: Optional[str] = None
    color: str = "#2563EB"


class RegisterCompanyRequest(BaseModel):
    full_name: str = Field(..., min_length=2)
    email: str = Field(..., min_length=5)
    password: str = Field(..., min_length=8)
    company_name: str = Field(..., min_length=2)
    vat_number: Optional[str] = None
    tax_code: Optional[str] = None
    vat_regime: str = "quarterly"
    sector: Optional[str] = None
    obsidian_vault_path: Optional[str] = None
    gdpr_consent: bool = True
    business_units: Optional[List[BusinessUnitSeed]] = None


def _build_session_payload(db: Session, user: User, company: Company, membership: CompanyMembership) -> Dict[str, Any]:
    units = (
        db.query(BusinessUnit)
        .filter(BusinessUnit.company_id == company.id, BusinessUnit.is_active == True)
        .order_by(BusinessUnit.id.asc())
        .all()
    )
    memberships = (
        db.query(CompanyMembership, Company)
        .join(Company, CompanyMembership.company_id == Company.id)
        .filter(CompanyMembership.user_id == user.id)
        .all()
    )
    return {
        "user": {
            "id": user.id,
            "email": user.email,
            "full_name": user.full_name,
        },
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
        "role": membership.role,
        "business_units": [
            {
                "id": u.id,
                "code": u.code,
                "name": u.name,
                "unit_type": u.unit_type,
                "category_focus": u.category_focus,
                "color": u.color,
            }
            for u in units
        ],
        "companies": [
            {"id": c.id, "name": c.name, "role": m.role}
            for m, c in memberships
        ],
    }


def _set_cookie(response: Response, token: str) -> None:
    response.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=token,
        httponly=True,
        samesite="lax",
        max_age=60 * 60 * 24 * 7,
        path="/",
    )


@router.post("/login")
def login(body: LoginRequest, request: Request, response: Response, db: Session = Depends(get_db)) -> Dict[str, Any]:
    email = body.email.strip().lower()
    user = db.query(User).filter(User.email == email, User.is_active == True).first()
    if not user or not verify_password(body.password, user.password_hash):
        raise HTTPException(status_code=401, detail="Credenziali non valide.")

    m_query = db.query(CompanyMembership).filter(CompanyMembership.user_id == user.id)
    if body.company_id:
        m_query = m_query.filter(CompanyMembership.company_id == body.company_id)
    membership = m_query.first()
    if not membership:
        raise HTTPException(status_code=403, detail="Nessuna azienda associata a questo utente.")

    company = db.query(Company).filter(Company.id == membership.company_id).first()
    token = create_access_token(user.id, company.id, membership.role)
    _set_cookie(response, token)
    log_audit(db, company.id, user.id, "login", "user", user.id, ip_address=request.client.host if request.client else None)
    db.commit()

    return {"ok": True, "access_token": token, **_build_session_payload(db, user, company, membership)}


@router.post("/register-company")
def register_company(body: RegisterCompanyRequest, request: Request, response: Response, db: Session = Depends(get_db)) -> Dict[str, Any]:
    if not body.gdpr_consent:
        raise HTTPException(status_code=400, detail="Il consenso GDPR al trattamento dei dati è necessario per creare l'account.")

    email = body.email.strip().lower()
    if db.query(User).filter(User.email == email).first():
        raise HTTPException(status_code=409, detail="Esiste già un account con questa email.")

    company = Company(
        name=body.company_name.strip(),
        vat_number=(body.vat_number or "").strip() or None,
        tax_code=(body.tax_code or "").strip() or None,
        vat_regime=body.vat_regime if body.vat_regime in ("monthly", "quarterly") else "quarterly",
        sector=(body.sector or "").strip() or "Commercio / PMI",
        obsidian_vault_path=(body.obsidian_vault_path or "").strip() or None,
    )
    db.add(company)
    db.flush()

    user = User(
        email=email,
        full_name=body.full_name.strip(),
        password_hash=hash_password(body.password),
        is_active=True,
    )
    db.add(user)
    db.flush()

    membership = CompanyMembership(
        company_id=company.id,
        user_id=user.id,
        role="owner",
    )
    db.add(membership)

    if body.business_units:
        for idx, bu in enumerate(body.business_units):
            code = (bu.code or f"UNIT_{idx + 1}").upper().replace(" ", "_")[:32]
            db.add(BusinessUnit(
                company_id=company.id,
                code=code,
                name=bu.name.strip(),
                unit_type=bu.unit_type if bu.unit_type in ("store", "headquarters") else "store",
                category_focus=bu.category_focus,
                color=bu.color or "#2563EB",
            ))

    db.add(ConsentRecord(
        company_id=company.id,
        user_id=user.id,
        consent_type="gdpr_data_processing",
        granted=True,
        note="Consenso espresso durante la registrazione aziendale.",
    ))
    log_audit(db, company.id, user.id, "register_company", "company", company.id, {"name": company.name}, request.client.host if request.client else None)
    db.commit()

    token = create_access_token(user.id, company.id, membership.role)
    _set_cookie(response, token)
    return {"ok": True, "access_token": token, **_build_session_payload(db, user, company, membership)}


@router.post("/logout")
def logout(response: Response) -> Dict[str, Any]:
    response.delete_cookie(SESSION_COOKIE_NAME, path="/")
    return {"ok": True}


@router.get("/me")
def me(ctx: Dict[str, Any] = Depends(get_current_context), db: Session = Depends(get_db)) -> Dict[str, Any]:
    return {"ok": True, **_build_session_payload(db, ctx["user"], ctx["company"], ctx["membership"])}
