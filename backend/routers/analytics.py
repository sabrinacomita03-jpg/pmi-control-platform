from __future__ import annotations

from datetime import date
from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends, Response
from sqlalchemy.orm import Session

from ..database import get_db
from ..models import Company
from ..security import get_current_context
from ..services.accounting import (
    calculate_pricing_metrics,
    compute_breakeven_and_pricing_model,
    compute_cashflow_report,
    compute_costs_report,
    compute_daily_cash_register,
    compute_dashboard,
    compute_margins_report,
    compute_staff_report,
    compute_store_comparison,
    compute_vat_report,
    compute_yoy_comparison,
)
from ..services.ade_connector import get_ade_integration_status
from ..services.exporters import export_company_excel, export_company_pdf

router = APIRouter(prefix="/api/analytics", tags=["analytics"])


@router.get("/dashboard")
def dashboard(
    year: int = date.today().year,
    month: Optional[int] = None,
    business_unit_id: Optional[int] = None,
    ctx: Dict[str, Any] = Depends(get_current_context),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    return compute_dashboard(db, ctx["company"].id, year, month, business_unit_id)


@router.get("/vat")
def vat(
    year: int = date.today().year,
    month: Optional[int] = None,
    business_unit_id: Optional[int] = None,
    ctx: Dict[str, Any] = Depends(get_current_context),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    company: Company = ctx["company"]
    rep = compute_vat_report(db, company.id, year, business_unit_id, month=month)
    rep["ade_integration"] = get_ade_integration_status(company.vat_number or "", company.ade_status)
    return rep


@router.get("/breakeven")
def breakeven(
    year: int = date.today().year,
    target_monthly_profit: Optional[float] = None,
    sample_product_cost: float = 10.0,
    business_unit_id: Optional[int] = None,
    ctx: Dict[str, Any] = Depends(get_current_context),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    from decimal import Decimal
    t_prof = Decimal(str(target_monthly_profit)) if target_monthly_profit is not None else None
    s_cost = Decimal(str(sample_product_cost))
    return compute_breakeven_and_pricing_model(
        db, ctx["company"].id, year, target_monthly_profit=t_prof, sample_product_cost=s_cost, business_unit_id=business_unit_id
    )


@router.get("/daily-cash")
def daily_cash(
    year: int = date.today().year,
    month: int = date.today().month,
    business_unit_id: Optional[int] = None,
    ctx: Dict[str, Any] = Depends(get_current_context),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    return compute_daily_cash_register(db, ctx["company"].id, year, month, business_unit_id)


@router.get("/margins")
def margins(
    year: int = date.today().year,
    business_unit_id: Optional[int] = None,
    ctx: Dict[str, Any] = Depends(get_current_context),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    return compute_margins_report(db, ctx["company"].id, year, business_unit_id)


@router.get("/pricing-calculator")
def pricing_calculator(
    purchase_cost_net: float,
    sale_price_net: float,
    target_margin_pct: float = 45.0,
    vat_rate: float = 22.0,
) -> Dict[str, Any]:
    return calculate_pricing_metrics(purchase_cost_net, sale_price_net, target_margin_pct, vat_rate)


@router.get("/costs")
def costs(
    year: int = date.today().year,
    business_unit_id: Optional[int] = None,
    ctx: Dict[str, Any] = Depends(get_current_context),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    return compute_costs_report(db, ctx["company"].id, year, business_unit_id)


@router.get("/cashflow")
def cashflow(
    year: int = date.today().year,
    business_unit_id: Optional[int] = None,
    ctx: Dict[str, Any] = Depends(get_current_context),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    return compute_cashflow_report(db, ctx["company"].id, year, business_unit_id)


@router.get("/staff")
def staff(
    year: int = date.today().year,
    business_unit_id: Optional[int] = None,
    ctx: Dict[str, Any] = Depends(get_current_context),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    return compute_staff_report(db, ctx["company"].id, year, business_unit_id)


@router.get("/yoy")
def yoy(
    year_a: int = date.today().year - 1,
    year_b: int = date.today().year,
    business_unit_id: Optional[int] = None,
    ctx: Dict[str, Any] = Depends(get_current_context),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    return compute_yoy_comparison(db, ctx["company"].id, year_a, year_b, business_unit_id)


@router.get("/stores")
def stores(
    year: int = date.today().year,
    ctx: Dict[str, Any] = Depends(get_current_context),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    return compute_store_comparison(db, ctx["company"].id, year)


@router.get("/export/excel")
def export_excel(
    year: int = date.today().year,
    ctx: Dict[str, Any] = Depends(get_current_context),
    db: Session = Depends(get_db),
) -> Response:
    company: Company = ctx["company"]
    raw = export_company_excel(db, company, year)
    fname = f"report_{company.name.lower().replace(' ', '_')}_{year}.xlsx"
    return Response(
        content=raw,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{fname}"'},
    )


@router.get("/export/pdf")
def export_pdf(
    year: int = date.today().year,
    ctx: Dict[str, Any] = Depends(get_current_context),
    db: Session = Depends(get_db),
) -> Response:
    company: Company = ctx["company"]
    raw = export_company_pdf(db, company, year)
    fname = f"report_{company.name.lower().replace(' ', '_')}_{year}.pdf"
    return Response(
        content=raw,
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="{fname}"'},
    )
