from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session

from ..database import get_db
from ..models import (
    BusinessUnit,
    CashAccount,
    CashMovement,
    CostEntry,
    DailyCashRegister,
    DailyVatEntry,
    Employee,
    InventoryMovement,
    Invoice,
    MonthlySnapshot,
    Product,
    ScheduledPayment,
    WorkHourEntry,
)
from ..security import get_current_context, log_audit, require_role
from ..services.accounting import D, r2
from ..services.ingestion import classify_expense

router = APIRouter(prefix="/api/records", tags=["records"])


def _verify_bu(db: Session, company_id: int, bu_id: Optional[int]) -> Optional[int]:
    if bu_id is None:
        return None
    bu = db.query(BusinessUnit).filter(BusinessUnit.id == bu_id, BusinessUnit.company_id == company_id).first()
    if not bu:
        raise HTTPException(status_code=404, detail="Punto vendita non appartenente a questa azienda.")
    return bu.id


# --- INVOICES ---
class InvoiceCreate(BaseModel):
    business_unit_id: Optional[int] = None
    direction: str  # sale | purchase
    invoice_number: str
    invoice_date: date
    due_date: Optional[date] = None
    counterparty_name: str
    counterparty_vat: Optional[str] = None
    taxable_amount: float
    vat_rate: float = 22.0
    vat_amount: Optional[float] = None
    payment_status: str = "unpaid"
    paid_amount: float = 0.0
    notes: Optional[str] = None


class InvoicePayUpdate(BaseModel):
    payment_status: str  # unpaid | partial | paid
    paid_amount: Optional[float] = None
    paid_date: Optional[date] = None


@router.get("/invoices")
def list_invoices(
    year: Optional[int] = None,
    business_unit_id: Optional[int] = None,
    direction: Optional[str] = None,
    ctx: Dict[str, Any] = Depends(get_current_context),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    cid = ctx["company"].id
    q = db.query(Invoice).filter(Invoice.company_id == cid)
    if year:
        q = q.filter(Invoice.invoice_date >= date(year, 1, 1), Invoice.invoice_date <= date(year, 12, 31))
    if business_unit_id:
        q = q.filter(Invoice.business_unit_id == business_unit_id)
    if direction in ("sale", "purchase"):
        q = q.filter(Invoice.direction == direction)
    rows = q.order_by(Invoice.invoice_date.desc(), Invoice.id.desc()).limit(300).all()
    units = {u.id: u.name for u in db.query(BusinessUnit).filter(BusinessUnit.company_id == cid).all()}
    return {
        "invoices": [
            {
                "id": r.id,
                "business_unit_id": r.business_unit_id,
                "business_unit_name": units.get(r.business_unit_id, "Azienda"),
                "direction": r.direction,
                "invoice_number": r.invoice_number,
                "invoice_date": r.invoice_date.isoformat(),
                "due_date": r.due_date.isoformat() if r.due_date else None,
                "counterparty_name": r.counterparty_name,
                "counterparty_vat": r.counterparty_vat,
                "taxable_amount": float(r2(D(r.taxable_amount))),
                "vat_rate": float(r2(D(r.vat_rate))),
                "vat_amount": float(r2(D(r.vat_amount))),
                "total_amount": float(r2(D(r.total_amount))),
                "payment_status": r.payment_status,
                "paid_amount": float(r2(D(r.paid_amount))),
                "data_quality": r.data_quality,
            }
            for r in rows
        ]
    }


@router.post("/invoices")
def create_invoice(
    body: InvoiceCreate,
    ctx: Dict[str, Any] = Depends(require_role("owner", "manager", "accountant")),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    cid = ctx["company"].id
    bu_id = _verify_bu(db, cid, body.business_unit_id)
    taxable = r2(D(body.taxable_amount))
    rate = r2(D(body.vat_rate))
    vat = r2(D(body.vat_amount)) if body.vat_amount is not None else r2(taxable * rate / Decimal("100"))
    total = r2(taxable + vat)
    paid = total if body.payment_status == "paid" else r2(D(body.paid_amount))
    inv = Invoice(
        company_id=cid,
        business_unit_id=bu_id,
        direction=body.direction if body.direction in ("sale", "purchase") else "sale",
        invoice_number=body.invoice_number.strip(),
        invoice_date=body.invoice_date,
        due_date=body.due_date,
        counterparty_name=body.counterparty_name.strip(),
        counterparty_vat=body.counterparty_vat,
        taxable_amount=taxable,
        vat_rate=rate,
        vat_amount=vat,
        total_amount=total,
        payment_status=body.payment_status,
        paid_amount=paid,
        notes=body.notes,
        data_quality="actual",
    )
    db.add(inv)
    db.flush()
    if inv.direction == "purchase":
        ct, cat, _ = classify_expense(body.notes or inv.counterparty_name, inv.counterparty_name)
        db.add(CostEntry(
            company_id=cid,
            business_unit_id=bu_id,
            invoice_id=inv.id,
            cost_type=ct,
            category=cat,
            description=f"Fatt. {inv.invoice_number} — {inv.counterparty_name}",
            supplier=inv.counterparty_name,
            entry_date=inv.invoice_date,
            amount_net=taxable,
            vat_rate=rate,
            vat_amount=vat,
            amount_gross=total,
            classification_source="auto",
        ))
    log_audit(db, cid, ctx["user"].id, "create_invoice", "invoice", inv.id)
    db.commit()
    return {"ok": True, "id": inv.id}


@router.patch("/invoices/{invoice_id}/payment")
def update_invoice_payment(
    invoice_id: int,
    body: InvoicePayUpdate,
    ctx: Dict[str, Any] = Depends(require_role("owner", "manager", "accountant")),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    cid = ctx["company"].id
    inv = db.query(Invoice).filter(Invoice.id == invoice_id, Invoice.company_id == cid).first()
    if not inv:
        raise HTTPException(status_code=404, detail="Fattura non trovata.")
    inv.payment_status = body.payment_status
    if body.payment_status == "paid":
        inv.paid_amount = inv.total_amount
        inv.paid_date = body.paid_date or date.today()
    elif body.paid_amount is not None:
        inv.paid_amount = r2(D(body.paid_amount))
        inv.paid_date = body.paid_date
    db.commit()
    return {"ok": True}


# --- COSTS ---
class CostCreate(BaseModel):
    business_unit_id: Optional[int] = None
    cost_type: Optional[str] = None
    category: Optional[str] = None
    description: str
    supplier: Optional[str] = None
    entry_date: date
    amount_net: float
    vat_rate: float = 22.0
    notes: Optional[str] = None


class CostUpdate(BaseModel):
    cost_type: Optional[str] = None
    category: Optional[str] = None
    business_unit_id: Optional[int] = None


@router.post("/costs")
def create_cost(
    body: CostCreate,
    ctx: Dict[str, Any] = Depends(require_role("owner", "manager", "accountant")),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    cid = ctx["company"].id
    bu_id = _verify_bu(db, cid, body.business_unit_id)
    auto_ct, auto_cat, _ = classify_expense(body.description, body.supplier or "")
    ct = body.cost_type if body.cost_type in ("fixed", "variable") else auto_ct
    cat = (body.category or "").strip() or auto_cat
    src = "manual" if body.category else "auto"
    net = r2(D(body.amount_net))
    rate = r2(D(body.vat_rate))
    vat = r2(net * rate / Decimal("100"))
    cost = CostEntry(
        company_id=cid,
        business_unit_id=bu_id,
        cost_type=ct,
        category=cat,
        description=body.description.strip(),
        supplier=body.supplier,
        entry_date=body.entry_date,
        amount_net=net,
        vat_rate=rate,
        vat_amount=vat,
        amount_gross=r2(net + vat),
        classification_source=src,
        notes=body.notes,
    )
    db.add(cost)
    db.flush()
    log_audit(db, cid, ctx["user"].id, "create_cost", "cost", cost.id)
    db.commit()
    return {"ok": True, "id": cost.id, "cost_type": ct, "category": cat, "classification_source": src}


@router.patch("/costs/{cost_id}")
def update_cost(
    cost_id: int,
    body: CostUpdate,
    ctx: Dict[str, Any] = Depends(require_role("owner", "manager", "accountant")),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    cid = ctx["company"].id
    cost = db.query(CostEntry).filter(CostEntry.id == cost_id, CostEntry.company_id == cid).first()
    if not cost:
        raise HTTPException(status_code=404, detail="Costo non trovato.")
    if body.cost_type in ("fixed", "variable"):
        cost.cost_type = body.cost_type
    if body.category:
        cost.category = body.category.strip()
        cost.classification_source = "manual"
    if body.business_unit_id is not None:
        cost.business_unit_id = _verify_bu(db, cid, body.business_unit_id)
    db.commit()
    return {"ok": True}


# --- PRODUCTS & INVENTORY ---
class ProductCreate(BaseModel):
    business_unit_id: Optional[int] = None
    sku: Optional[str] = None
    name: str
    category: str = "Abbigliamento"
    purchase_cost_net: float
    sale_price_net: float
    vat_rate: float = 22.0
    target_margin_pct: float = 45.0
    stock_qty: float = 0.0
    units_sold: float = 0.0
    supplier: Optional[str] = None


class InventoryMovCreate(BaseModel):
    movement_type: str  # in | out | adjustment
    quantity: float
    unit_cost_net: Optional[float] = None
    movement_date: Optional[date] = None
    reference: Optional[str] = None


@router.post("/products")
def create_product(
    body: ProductCreate,
    ctx: Dict[str, Any] = Depends(require_role("owner", "manager", "accountant", "staff")),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    cid = ctx["company"].id
    bu_id = _verify_bu(db, cid, body.business_unit_id)
    p = Product(
        company_id=cid,
        business_unit_id=bu_id,
        sku=body.sku,
        name=body.name.strip(),
        category=body.category.strip() or "Abbigliamento",
        purchase_cost_net=r2(D(body.purchase_cost_net)),
        sale_price_net=r2(D(body.sale_price_net)),
        vat_rate=r2(D(body.vat_rate)),
        target_margin_pct=r2(D(body.target_margin_pct)),
        stock_qty=r2(D(body.stock_qty)),
        units_sold=r2(D(body.units_sold)),
        supplier=body.supplier,
    )
    db.add(p)
    db.flush()
    log_audit(db, cid, ctx["user"].id, "create_product", "product", p.id)
    db.commit()
    return {"ok": True, "id": p.id}


@router.post("/products/{product_id}/inventory")
def move_inventory(
    product_id: int,
    body: InventoryMovCreate,
    ctx: Dict[str, Any] = Depends(require_role("owner", "manager", "staff")),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    cid = ctx["company"].id
    p = db.query(Product).filter(Product.id == product_id, Product.company_id == cid).first()
    if not p:
        raise HTTPException(status_code=404, detail="Prodotto non trovato.")
    qty = r2(D(body.quantity))
    if body.movement_type == "in":
        p.stock_qty = r2(D(p.stock_qty) + qty)
    elif body.movement_type == "out":
        p.stock_qty = r2(D(p.stock_qty) - qty)
        p.units_sold = r2(D(p.units_sold) + qty)
    else:
        p.stock_qty = qty
    db.add(InventoryMovement(
        company_id=cid,
        business_unit_id=p.business_unit_id,
        product_id=p.id,
        movement_type=body.movement_type,
        quantity=qty,
        unit_cost_net=r2(D(body.unit_cost_net)) if body.unit_cost_net is not None else p.purchase_cost_net,
        movement_date=body.movement_date or date.today(),
        reference=body.reference,
    ))
    db.commit()
    return {"ok": True, "stock_qty": float(p.stock_qty)}


# --- CASH FLOW ---
class CashAccountCreate(BaseModel):
    business_unit_id: Optional[int] = None
    name: str
    account_type: str = "bank"  # bank | cash
    opening_balance: float = 0.0


class CashMovementCreate(BaseModel):
    cash_account_id: Optional[int] = None
    business_unit_id: Optional[int] = None
    direction: str  # inflow | outflow
    movement_date: date
    amount: float
    category: str = "Operativo"
    counterparty: Optional[str] = None
    description: Optional[str] = None


class ScheduledPaymentCreate(BaseModel):
    business_unit_id: Optional[int] = None
    direction: str  # inflow | outflow
    due_date: date
    amount: float
    category: str = "Scadenza"
    counterparty: Optional[str] = None
    description: Optional[str] = None


@router.post("/cash-accounts")
def create_cash_account(
    body: CashAccountCreate,
    ctx: Dict[str, Any] = Depends(require_role("owner", "manager", "accountant")),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    cid = ctx["company"].id
    acc = CashAccount(
        company_id=cid,
        business_unit_id=_verify_bu(db, cid, body.business_unit_id),
        name=body.name.strip(),
        account_type=body.account_type if body.account_type in ("bank", "cash") else "bank",
        opening_balance=r2(D(body.opening_balance)),
    )
    db.add(acc)
    db.commit()
    return {"ok": True, "id": acc.id}


@router.post("/cash-movements")
def create_cash_movement(
    body: CashMovementCreate,
    ctx: Dict[str, Any] = Depends(require_role("owner", "manager", "accountant")),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    cid = ctx["company"].id
    acc_id = body.cash_account_id
    if acc_id is not None:
        acc = db.query(CashAccount).filter(CashAccount.id == acc_id, CashAccount.company_id == cid).first()
        if not acc:
            raise HTTPException(status_code=404, detail="Conto non trovato.")
    cm = CashMovement(
        company_id=cid,
        cash_account_id=acc_id,
        business_unit_id=_verify_bu(db, cid, body.business_unit_id),
        direction=body.direction if body.direction in ("inflow", "outflow") else "inflow",
        movement_date=body.movement_date,
        amount=r2(D(body.amount)),
        category=body.category,
        counterparty=body.counterparty,
        description=body.description,
    )
    db.add(cm)
    db.commit()
    return {"ok": True, "id": cm.id}


@router.post("/scheduled-payments")
def create_scheduled_payment(
    body: ScheduledPaymentCreate,
    ctx: Dict[str, Any] = Depends(require_role("owner", "manager", "accountant")),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    cid = ctx["company"].id
    sp = ScheduledPayment(
        company_id=cid,
        business_unit_id=_verify_bu(db, cid, body.business_unit_id),
        direction=body.direction if body.direction in ("inflow", "outflow") else "outflow",
        due_date=body.due_date,
        amount=r2(D(body.amount)),
        category=body.category,
        counterparty=body.counterparty,
        description=body.description,
        status="pending",
    )
    db.add(sp)
    db.commit()
    return {"ok": True, "id": sp.id}


# --- STAFF & HOURS ---
class EmployeeCreate(BaseModel):
    business_unit_id: Optional[int] = None
    full_name: str
    role_title: Optional[str] = None
    department: Optional[str] = None
    hourly_cost_gross: float
    overtime_multiplier: float = 1.25


class WorkHoursCreate(BaseModel):
    employee_id: int
    business_unit_id: Optional[int] = None
    work_date: date
    ordinary_hours: float = 0.0
    overtime_hours: float = 0.0
    notes: Optional[str] = None


@router.post("/employees")
def create_employee(
    body: EmployeeCreate,
    ctx: Dict[str, Any] = Depends(require_role("owner", "manager")),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    cid = ctx["company"].id
    emp = Employee(
        company_id=cid,
        business_unit_id=_verify_bu(db, cid, body.business_unit_id),
        full_name=body.full_name.strip(),
        role_title=body.role_title,
        department=body.department,
        hourly_cost_gross=r2(D(body.hourly_cost_gross)),
        overtime_multiplier=r2(D(body.overtime_multiplier)),
    )
    db.add(emp)
    db.commit()
    return {"ok": True, "id": emp.id}


@router.post("/work-hours")
def create_work_hours(
    body: WorkHoursCreate,
    ctx: Dict[str, Any] = Depends(require_role("owner", "manager", "staff")),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    cid = ctx["company"].id
    emp = db.query(Employee).filter(Employee.id == body.employee_id, Employee.company_id == cid).first()
    if not emp:
        raise HTTPException(status_code=404, detail="Dipendente non trovato.")
    ord_h = D(body.ordinary_hours)
    ot_h = D(body.overtime_hours)
    tot_cost = r2(ord_h * D(emp.hourly_cost_gross) + ot_h * D(emp.hourly_cost_gross) * D(emp.overtime_multiplier))
    wh = WorkHourEntry(
        company_id=cid,
        business_unit_id=_verify_bu(db, cid, body.business_unit_id) or emp.business_unit_id,
        employee_id=emp.id,
        work_date=body.work_date,
        ordinary_hours=r2(ord_h),
        overtime_hours=r2(ot_h),
        total_cost=tot_cost,
        notes=body.notes,
    )
    db.add(wh)
    db.commit()
    return {"ok": True, "id": wh.id, "total_cost": float(tot_cost)}


# --- DAILY CASH REGISTER (PRIMA NOTA CASSA) ---
class DailyCashCreate(BaseModel):
    business_unit_id: Optional[int] = None
    entry_date: date
    cash_in: float = 0.0
    electronic_in: float = 0.0
    cash_out: float = 0.0
    notes: Optional[str] = None
    is_estimate: bool = False


@router.post("/daily-cash")
def upsert_daily_cash(
    body: DailyCashCreate,
    ctx: Dict[str, Any] = Depends(require_role("owner", "manager", "accountant", "staff")),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    cid = ctx["company"].id
    bu_id = _verify_bu(db, cid, body.business_unit_id)
    existing = (
        db.query(DailyCashRegister)
        .filter(
            DailyCashRegister.company_id == cid,
            DailyCashRegister.business_unit_id == bu_id,
            DailyCashRegister.entry_date == body.entry_date,
        )
        .first()
    )
    if existing:
        existing.cash_in = r2(D(body.cash_in))
        existing.electronic_in = r2(D(body.electronic_in))
        existing.cash_out = r2(D(body.cash_out))
        existing.notes = body.notes
        existing.is_estimate = body.is_estimate
        rec = existing
    else:
        rec = DailyCashRegister(
            company_id=cid,
            business_unit_id=bu_id,
            entry_date=body.entry_date,
            cash_in=r2(D(body.cash_in)),
            electronic_in=r2(D(body.electronic_in)),
            cash_out=r2(D(body.cash_out)),
            notes=body.notes,
            is_estimate=body.is_estimate,
        )
        db.add(rec)
    db.flush()
    log_audit(db, cid, ctx["user"].id, "upsert_daily_cash", "daily_cash", rec.id, {"date": body.entry_date.isoformat()})
    db.commit()
    return {"ok": True, "id": rec.id}


# --- DAILY VAT REGISTER (REGISTRO IVA GIORNALIERO) ---
class DailyVatCreate(BaseModel):
    business_unit_id: Optional[int] = None
    entry_date: date
    sales_net: float = 0.0
    sales_gross_input: Optional[float] = None
    sales_vat_rate: float = 22.0
    sales_vat: Optional[float] = None
    purchases_net: float = 0.0
    purchases_vat_rate: float = 22.0
    purchases_vat: Optional[float] = None
    notes: Optional[str] = None
    is_estimate: bool = False


@router.post("/daily-vat")
def upsert_daily_vat(
    body: DailyVatCreate,
    ctx: Dict[str, Any] = Depends(require_role("owner", "manager", "accountant")),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    cid = ctx["company"].id
    bu_id = _verify_bu(db, cid, body.business_unit_id)
    s_rate = r2(D(body.sales_vat_rate))
    p_rate = r2(D(body.purchases_vat_rate))

    if body.sales_gross_input is not None:
        gross = D(body.sales_gross_input)
        divisor = Decimal("1") + (s_rate / Decimal("100"))
        s_net = r2(gross / divisor)
        s_vat = r2(gross - s_net)
    else:
        s_net = r2(D(body.sales_net))
        s_vat = r2(D(body.sales_vat)) if body.sales_vat is not None else r2(s_net * s_rate / Decimal("100"))

    p_net = r2(D(body.purchases_net))
    p_vat = r2(D(body.purchases_vat)) if body.purchases_vat is not None else r2(p_net * p_rate / Decimal("100"))

    existing = (
        db.query(DailyVatEntry)
        .filter(
            DailyVatEntry.company_id == cid,
            DailyVatEntry.business_unit_id == bu_id,
            DailyVatEntry.entry_date == body.entry_date,
        )
        .first()
    )
    if existing:
        existing.sales_net = s_net
        existing.sales_vat_rate = s_rate
        existing.sales_vat = s_vat
        existing.purchases_net = p_net
        existing.purchases_vat_rate = p_rate
        existing.purchases_vat = p_vat
        existing.notes = body.notes
        existing.is_estimate = body.is_estimate
        rec = existing
    else:
        rec = DailyVatEntry(
            company_id=cid,
            business_unit_id=bu_id,
            entry_date=body.entry_date,
            sales_net=s_net,
            sales_vat_rate=s_rate,
            sales_vat=s_vat,
            purchases_net=p_net,
            purchases_vat_rate=p_rate,
            purchases_vat=p_vat,
            notes=body.notes,
            is_estimate=body.is_estimate,
        )
        db.add(rec)
    db.flush()
    log_audit(db, cid, ctx["user"].id, "upsert_daily_vat", "daily_vat", rec.id, {"date": body.entry_date.isoformat()})
    db.commit()
    return {"ok": True, "id": rec.id, "sales_net": float(s_net), "sales_vat": float(s_vat), "purchases_vat": float(p_vat)}


# --- MONTHLY SNAPSHOT (MAGAZZINO, AMMORTAMENTI, TFM, RIPORTO CASSA) ---
class MonthlySnapshotCreate(BaseModel):
    business_unit_id: Optional[int] = None
    year: int
    month: int
    inventory_value: Optional[float] = None
    depreciation_monthly: Optional[float] = None
    tfm_monthly: Optional[float] = None
    cash_carryover: Optional[float] = None
    is_estimate: bool = False
    notes: Optional[str] = None


@router.post("/monthly-snapshot")
def upsert_monthly_snapshot(
    body: MonthlySnapshotCreate,
    ctx: Dict[str, Any] = Depends(require_role("owner", "manager", "accountant")),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    cid = ctx["company"].id
    bu_id = _verify_bu(db, cid, body.business_unit_id)
    if not (1 <= body.month <= 12):
        raise HTTPException(status_code=400, detail="Mese non valido (1–12).")

    snap = (
        db.query(MonthlySnapshot)
        .filter(
            MonthlySnapshot.company_id == cid,
            MonthlySnapshot.business_unit_id == bu_id,
            MonthlySnapshot.year == body.year,
            MonthlySnapshot.month == body.month,
        )
        .first()
    )
    if not snap:
        snap = MonthlySnapshot(company_id=cid, business_unit_id=bu_id, year=body.year, month=body.month)
        db.add(snap)

    if body.inventory_value is not None:
        snap.inventory_value = r2(D(body.inventory_value))
    if body.depreciation_monthly is not None:
        snap.depreciation_monthly = r2(D(body.depreciation_monthly))
    if body.tfm_monthly is not None:
        snap.tfm_monthly = r2(D(body.tfm_monthly))
    if body.cash_carryover is not None:
        snap.cash_carryover = r2(D(body.cash_carryover))
    snap.is_estimate = body.is_estimate
    if body.notes is not None:
        snap.notes = body.notes
    db.flush()
    log_audit(db, cid, ctx["user"].id, "upsert_monthly_snapshot", "monthly_snapshot", snap.id, {"year": body.year, "month": body.month})
    db.commit()
    return {"ok": True, "id": snap.id}
