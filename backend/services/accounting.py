from __future__ import annotations

import calendar
from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal, ROUND_HALF_UP
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy.orm import Session

from ..models import (
    BusinessUnit,
    CashAccount,
    CashMovement,
    Company,
    CostEntry,
    DailyCashRegister,
    DailyVatEntry,
    Employee,
    Invoice,
    MonthlySnapshot,
    Product,
    ScheduledPayment,
    WorkHourEntry,
)
from .ade_connector import build_vat_deadlines

FIXED_CATEGORIES = [
    "Affitti",
    "Stipendi",
    "Contributi",
    "Assicurazioni",
    "Utenze ricorrenti",
    "Canoni e abbonamenti",
    "Rate e finanziamenti",
]

VARIABLE_CATEGORIES = [
    "Acquisto merci",
    "Materie prime",
    "Trasporti",
    "Spedizioni",
    "Provvigioni",
    "Costi di produzione",
    "Altri costi operativi",
]

TWO_DP = Decimal("0.01")


def D(val: Any) -> Decimal:
    if val is None or val == "":
        return Decimal("0.00")
    if isinstance(val, Decimal):
        return val
    try:
        return Decimal(str(val))
    except Exception:
        return Decimal("0.00")


def r2(val: Decimal) -> Decimal:
    return val.quantize(TWO_DP, rounding=ROUND_HALF_UP)


def to_num(val: Optional[Decimal]) -> Optional[float]:
    if val is None:
        return None
    return float(r2(val))


def pct_delta(current: Optional[Decimal], previous: Optional[Decimal]) -> Optional[float]:
    if current is None or previous is None or previous == 0:
        return None
    return float(r2(((current - previous) / abs(previous)) * Decimal("100")))


def abs_delta(current: Optional[Decimal], previous: Optional[Decimal]) -> Optional[float]:
    if current is None or previous is None:
        return None
    return float(r2(current - previous))


def kpi_obj(
    key: str,
    label: str,
    value: Optional[Decimal],
    status: str,
    explanation: str,
    prev_value: Optional[Decimal] = None,
    unit: str = "eur",
    higher_is_better: bool = True,
    missing_reason: Optional[str] = None,
) -> Dict[str, Any]:
    delta_p = pct_delta(value, prev_value) if status != "missing" and prev_value is not None else None
    delta_a = abs_delta(value, prev_value) if status != "missing" and prev_value is not None else None
    if status == "missing":
        health = "neutral"
    elif delta_p is None:
        if value is not None and value < 0 and higher_is_better:
            health = "bad"
        elif value is not None and value > 0 and higher_is_better:
            health = "good"
        else:
            health = "neutral"
    else:
        if abs(delta_p) < 1.0:
            health = "neutral"
        elif (delta_p > 0 and higher_is_better) or (delta_p < 0 and not higher_is_better):
            health = "good"
        else:
            health = "bad"

    return {
        "key": key,
        "label": label,
        "value": to_num(value) if status != "missing" else None,
        "unit": unit,
        "status": status,  # actual | estimated | forecast | missing
        "delta_pct": delta_p,
        "delta_abs": delta_a,
        "prev_value": to_num(prev_value) if prev_value is not None else None,
        "health": health,
        "explanation": explanation,
        "missing_reason": missing_reason,
    }


def calculate_pricing_metrics(
    purchase_cost_net: Any,
    sale_price_net: Any,
    target_margin_pct: Any = Decimal("45"),
    vat_rate: Any = Decimal("22"),
) -> Dict[str, Any]:
    cost = D(purchase_cost_net)
    price = D(sale_price_net)
    target_m = D(target_margin_pct)
    vat = D(vat_rate)

    gross_profit = price - cost
    markup_pct = (gross_profit / cost * Decimal("100")) if cost > 0 else None
    margin_pct = (gross_profit / price * Decimal("100")) if price > 0 else None
    sale_price_gross = price * (Decimal("1") + vat / Decimal("100"))
    cost_gross = cost * (Decimal("1") + vat / Decimal("100"))

    suggested_price_net: Optional[Decimal] = None
    suggested_price_gross: Optional[Decimal] = None
    suggested_markup_pct: Optional[Decimal] = None
    if cost > 0 and Decimal("0") <= target_m < Decimal("100"):
        suggested_price_net = cost / (Decimal("1") - target_m / Decimal("100"))
        suggested_price_gross = suggested_price_net * (Decimal("1") + vat / Decimal("100"))
        suggested_markup_pct = ((suggested_price_net - cost) / cost) * Decimal("100")

    return {
        "purchase_cost_net": float(r2(cost)),
        "purchase_cost_gross": float(r2(cost_gross)),
        "sale_price_net": float(r2(price)),
        "sale_price_gross": float(r2(sale_price_gross)),
        "vat_rate": float(r2(vat)),
        "gross_profit_unit": float(r2(gross_profit)),
        "markup_pct": float(r2(markup_pct)) if markup_pct is not None else None,
        "margin_pct": float(r2(margin_pct)) if margin_pct is not None else None,
        "target_margin_pct": float(r2(target_m)),
        "suggested_sale_price_net": float(r2(suggested_price_net)) if suggested_price_net is not None else None,
        "suggested_sale_price_gross": float(r2(suggested_price_gross)) if suggested_price_gross is not None else None,
        "suggested_markup_pct": float(r2(suggested_markup_pct)) if suggested_markup_pct is not None else None,
        "formula_note": (
            "Ricarico % = (Prezzo − Costo) / Costo × 100 | "
            "Margine % = (Prezzo − Costo) / Prezzo × 100 (sempre calcolati su imponibile netto IVA)."
        ),
    }


def _date_bounds(year: int, month: Optional[int] = None) -> Tuple[date, date]:
    if month is not None and 1 <= month <= 12:
        last_day = calendar.monthrange(year, month)[1]
        return date(year, month, 1), date(year, month, last_day)
    return date(year, 1, 1), date(year, 12, 31)


def _sum_period_data(
    db: Session,
    company_id: int,
    start: date,
    end: date,
    business_unit_id: Optional[int] = None,
) -> Dict[str, Any]:
    inv_q = db.query(Invoice).filter(
        Invoice.company_id == company_id,
        Invoice.invoice_date >= start,
        Invoice.invoice_date <= end,
    )
    cost_q = db.query(CostEntry).filter(
        CostEntry.company_id == company_id,
        CostEntry.entry_date >= start,
        CostEntry.entry_date <= end,
    )
    cm_q = db.query(CashMovement).filter(
        CashMovement.company_id == company_id,
        CashMovement.movement_date >= start,
        CashMovement.movement_date <= end,
    )
    wh_q = db.query(WorkHourEntry).filter(
        WorkHourEntry.company_id == company_id,
        WorkHourEntry.work_date >= start,
        WorkHourEntry.work_date <= end,
    )
    dv_q = db.query(DailyVatEntry).filter(
        DailyVatEntry.company_id == company_id,
        DailyVatEntry.entry_date >= start,
        DailyVatEntry.entry_date <= end,
    )
    dc_q = db.query(DailyCashRegister).filter(
        DailyCashRegister.company_id == company_id,
        DailyCashRegister.entry_date >= start,
        DailyCashRegister.entry_date <= end,
    )

    if business_unit_id is not None:
        inv_q = inv_q.filter(Invoice.business_unit_id == business_unit_id)
        cost_q = cost_q.filter(CostEntry.business_unit_id == business_unit_id)
        cm_q = cm_q.filter(CashMovement.business_unit_id == business_unit_id)
        wh_q = wh_q.filter(WorkHourEntry.business_unit_id == business_unit_id)
        dv_q = dv_q.filter(DailyVatEntry.business_unit_id == business_unit_id)
        dc_q = dc_q.filter(DailyCashRegister.business_unit_id == business_unit_id)

    invoices = inv_q.all()
    costs = cost_q.all()
    cash_movements = cm_q.all()
    work_hours = wh_q.all()
    daily_vat_rows = dv_q.all()
    daily_cash_rows = dc_q.all()

    sales = [i for i in invoices if i.direction == "sale"]
    purchases = [i for i in invoices if i.direction == "purchase"]

    dv_sales_net = sum((D(r.sales_net) for r in daily_vat_rows), Decimal("0"))
    dv_sales_vat = sum((D(r.sales_vat) for r in daily_vat_rows), Decimal("0"))
    dv_purch_net = sum((D(r.purchases_net) for r in daily_vat_rows), Decimal("0"))
    dv_purch_vat = sum((D(r.purchases_vat) for r in daily_vat_rows), Decimal("0"))

    revenue_net = sum((D(i.taxable_amount) for i in sales), Decimal("0")) + dv_sales_net
    vat_sales = sum((D(i.vat_amount) for i in sales), Decimal("0")) + dv_sales_vat
    revenue_gross = sum((D(i.total_amount) for i in sales), Decimal("0")) + dv_sales_net + dv_sales_vat

    purchases_net = sum((D(i.taxable_amount) for i in purchases), Decimal("0")) + dv_purch_net
    vat_purchases_inv = sum((D(i.vat_amount) for i in purchases), Decimal("0")) + dv_purch_vat
    purchases_gross = sum((D(i.total_amount) for i in purchases), Decimal("0")) + dv_purch_net + dv_purch_vat

    # Avoid double-counting CostEntry rows already linked to an Invoice
    standalone_costs = [c for c in costs if c.invoice_id is None]
    vat_purchases_standalone = sum((D(c.vat_amount) for c in standalone_costs), Decimal("0"))
    vat_purchases_total = vat_purchases_inv + vat_purchases_standalone

    fixed_costs_net = sum((D(c.amount_net) for c in costs if c.cost_type == "fixed"), Decimal("0"))
    variable_costs_net = sum((D(c.amount_net) for c in costs if c.cost_type == "variable"), Decimal("0"))

    # Purchase invoices without a linked CostEntry count as variable purchase costs
    linked_inv_ids = {c.invoice_id for c in costs if c.invoice_id is not None}
    unlinked_purchase_net = sum(
        (D(i.taxable_amount) for i in purchases if i.id not in linked_inv_ids), Decimal("0")
    )
    # Include daily VAT purchases as variable cost only when no separate variable CostEntry/purchase invoice exists for that exact row
    total_variable_net = variable_costs_net + unlinked_purchase_net + dv_purch_net

    total_hours = sum((D(w.ordinary_hours) + D(w.overtime_hours) for w in work_hours), Decimal("0"))
    ordinary_hours = sum((D(w.ordinary_hours) for w in work_hours), Decimal("0"))
    overtime_hours = sum((D(w.overtime_hours) for w in work_hours), Decimal("0"))
    staff_cost_hours = sum((D(w.total_cost) for w in work_hours), Decimal("0"))

    cash_in = sum((D(m.amount) for m in cash_movements if m.direction == "inflow"), Decimal("0"))
    cash_out = sum((D(m.amount) for m in cash_movements if m.direction == "outflow"), Decimal("0"))
    dc_in = sum((D(r.cash_in) + D(r.electronic_in) for r in daily_cash_rows), Decimal("0"))
    dc_out = sum((D(r.cash_out) for r in daily_cash_rows), Decimal("0"))
    collected_from_invoices = sum((D(i.paid_amount) for i in sales), Decimal("0"))
    paid_on_purchases = sum((D(i.paid_amount) for i in purchases), Decimal("0"))

    if cash_movements:
        total_collections = cash_in + dc_in
        total_outflows = cash_out + dc_out
    elif daily_cash_rows:
        total_collections = dc_in
        total_outflows = dc_out
    else:
        total_collections = collected_from_invoices
        total_outflows = paid_on_purchases

    return {
        "counts": {
            "invoices": len(invoices),
            "sales": len(sales) + (1 if dv_sales_net > 0 else 0),
            "purchases": len(purchases) + (1 if dv_purch_net > 0 else 0),
            "costs": len(costs),
            "cash_movements": len(cash_movements) + len(daily_cash_rows),
            "work_hours": len(work_hours),
            "daily_vat": len(daily_vat_rows),
            "daily_cash": len(daily_cash_rows),
        },
        "revenue_net": r2(revenue_net),
        "revenue_gross": r2(revenue_gross),
        "vat_sales": r2(vat_sales),
        "purchases_net": r2(purchases_net),
        "purchases_gross": r2(purchases_gross),
        "vat_purchases": r2(vat_purchases_total),
        "vat_balance": r2(vat_sales - vat_purchases_total),
        "fixed_costs": r2(fixed_costs_net),
        "variable_costs": r2(total_variable_net),
        "total_costs": r2(fixed_costs_net + total_variable_net),
        "contribution_margin": r2(revenue_net - total_variable_net),
        "operating_margin": r2(revenue_net - total_variable_net - fixed_costs_net),
        "collections": r2(total_collections),
        "cash_in": r2(cash_in + dc_in),
        "cash_out": r2(cash_out + dc_out),
        "net_cashflow": r2(total_collections - total_outflows),
        "ordinary_hours": r2(ordinary_hours),
        "overtime_hours": r2(overtime_hours),
        "total_hours": r2(total_hours),
        "staff_cost_hours": r2(staff_cost_hours),
    }


def _compute_liquidity_snapshot(
    db: Session,
    company_id: int,
    business_unit_id: Optional[int] = None,
) -> Dict[str, Any]:
    acc_q = db.query(CashAccount).filter(CashAccount.company_id == company_id)
    cm_q = db.query(CashMovement).filter(CashMovement.company_id == company_id)
    inv_q = db.query(Invoice).filter(Invoice.company_id == company_id)
    sched_q = db.query(ScheduledPayment).filter(ScheduledPayment.company_id == company_id)
    dc_q = db.query(DailyCashRegister).filter(DailyCashRegister.company_id == company_id)

    if business_unit_id is not None:
        acc_q = acc_q.filter(CashAccount.business_unit_id == business_unit_id)
        cm_q = cm_q.filter(CashMovement.business_unit_id == business_unit_id)
        inv_q = inv_q.filter(Invoice.business_unit_id == business_unit_id)
        sched_q = sched_q.filter(ScheduledPayment.business_unit_id == business_unit_id)
        dc_q = dc_q.filter(DailyCashRegister.business_unit_id == business_unit_id)

    accounts = acc_q.all()
    movements = cm_q.all()
    invoices = inv_q.all()
    scheduled = sched_q.all()
    daily_cash_rows = dc_q.all()

    has_accounts = len(accounts) > 0
    opening_total = sum((D(a.opening_balance) for a in accounts), Decimal("0"))
    bank_opening = sum((D(a.opening_balance) for a in accounts if a.account_type == "bank"), Decimal("0"))
    cash_opening = sum((D(a.opening_balance) for a in accounts if a.account_type == "cash"), Decimal("0"))

    acc_types = {a.id: a.account_type for a in accounts}
    mov_in = sum((D(m.amount) for m in movements if m.direction == "inflow"), Decimal("0"))
    mov_out = sum((D(m.amount) for m in movements if m.direction == "outflow"), Decimal("0"))

    dc_cash_in = sum((D(r.cash_in) for r in daily_cash_rows), Decimal("0"))
    dc_elec_in = sum((D(r.electronic_in) for r in daily_cash_rows), Decimal("0"))
    dc_cash_out = sum((D(r.cash_out) for r in daily_cash_rows), Decimal("0"))

    bank_net = sum(
        (D(m.amount) if m.direction == "inflow" else -D(m.amount) for m in movements if acc_types.get(m.cash_account_id) == "bank"),
        Decimal("0"),
    ) + dc_elec_in
    cash_net = sum(
        (D(m.amount) if m.direction == "inflow" else -D(m.amount) for m in movements if acc_types.get(m.cash_account_id) == "cash"),
        Decimal("0"),
    ) + dc_cash_in - dc_cash_out

    receivables = sum(
        (max(Decimal("0"), D(i.total_amount) - D(i.paid_amount)) for i in invoices if i.direction == "sale" and i.payment_status != "paid"),
        Decimal("0"),
    )
    payables = sum(
        (max(Decimal("0"), D(i.total_amount) - D(i.paid_amount)) for i in invoices if i.direction == "purchase" and i.payment_status != "paid"),
        Decimal("0"),
    )

    sched_in = sum((D(s.amount) for s in scheduled if s.direction == "inflow" and s.status != "paid"), Decimal("0"))
    sched_out = sum((D(s.amount) for s in scheduled if s.direction == "outflow" and s.status != "paid"), Decimal("0"))

    return {
        "has_liquidity_data": has_accounts or len(movements) > 0 or len(daily_cash_rows) > 0,
        "has_accounts": has_accounts,
        "accounts_count": len(accounts),
        "liquidity_available": r2(opening_total + mov_in - mov_out + dc_cash_in + dc_elec_in - dc_cash_out),
        "bank_balance": r2(bank_opening + bank_net),
        "cash_balance": r2(cash_opening + cash_net),
        "receivables": r2(receivables + sched_in if not invoices and scheduled else receivables),
        "payables": r2(payables + sched_out if not invoices and scheduled else payables),
        "receivables_invoices": r2(receivables),
        "payables_invoices": r2(payables),
        "scheduled_inflows": r2(sched_in),
        "scheduled_outflows": r2(sched_out),
        "has_receivables_data": len(invoices) > 0 or len(scheduled) > 0,
    }


def _avg_markup_from_products(db: Session, company_id: int, business_unit_id: Optional[int] = None) -> Optional[Decimal]:
    q = db.query(Product).filter(Product.company_id == company_id, Product.purchase_cost_net > 0)
    if business_unit_id is not None:
        q = q.filter(Product.business_unit_id == business_unit_id)
    prods = q.all()
    if not prods:
        return None
    markups = [((D(p.sale_price_net) - D(p.purchase_cost_net)) / D(p.purchase_cost_net)) * Decimal("100") for p in prods]
    return r2(sum(markups, Decimal("0")) / Decimal(len(markups)))


def compute_dashboard(
    db: Session,
    company_id: int,
    year: int,
    month: Optional[int] = None,
    business_unit_id: Optional[int] = None,
) -> Dict[str, Any]:
    active_month = month if month is not None and 1 <= month <= 12 else date.today().month if year == date.today().year else 12
    y_start, y_end = _date_bounds(year)
    py_start, py_end = _date_bounds(year - 1)
    m_start, m_end = _date_bounds(year, active_month)
    pm_year = year if active_month > 1 else year - 1
    pm_month = active_month - 1 if active_month > 1 else 12
    pm_start, pm_end = _date_bounds(pm_year, pm_month)
    py_m_start, py_m_end = _date_bounds(year - 1, active_month)

    yr = _sum_period_data(db, company_id, y_start, y_end, business_unit_id)
    pyr = _sum_period_data(db, company_id, py_start, py_end, business_unit_id)
    mo = _sum_period_data(db, company_id, m_start, m_end, business_unit_id)
    pmo = _sum_period_data(db, company_id, pm_start, pm_end, business_unit_id)
    py_mo = _sum_period_data(db, company_id, py_m_start, py_m_end, business_unit_id)
    liq = _compute_liquidity_snapshot(db, company_id, business_unit_id)

    has_sales_yr = yr["counts"]["sales"] > 0
    has_sales_mo = mo["counts"]["sales"] > 0
    has_purch_yr = yr["counts"]["purchases"] > 0
    has_costs_yr = yr["counts"]["costs"] > 0 or has_purch_yr
    has_any_econ = has_sales_yr or has_costs_yr
    has_cash = yr["counts"]["cash_movements"] > 0 or any([yr["collections"] > 0, yr["cash_out"] > 0])

    kpis = [
        kpi_obj(
            "revenue_month",
            f"Fatturato Mese ({active_month:02d}/{year})",
            mo["revenue_net"] if has_sales_mo else None,
            "actual" if has_sales_mo else "missing",
            "Imponibile delle fatture di vendita emesse nel mese selezionato (al netto IVA).",
            prev_value=pmo["revenue_net"] if pmo["counts"]["sales"] > 0 else None,
            missing_reason="Carica le fatture di vendita XML/CSV del mese o registrali nella sezione IVA.",
        ),
        kpi_obj(
            "revenue_year",
            f"Fatturato Anno {year}",
            yr["revenue_net"] if has_sales_yr else None,
            "actual" if has_sales_yr else "missing",
            "Somma dell'imponibile di tutte le fatture di vendita emesse nell'anno.",
            prev_value=pyr["revenue_net"] if pyr["counts"]["sales"] > 0 else None,
            missing_reason="Nessuna fattura di vendita registrata per l'anno selezionato.",
        ),
        kpi_obj(
            "revenue_yoy",
            f"Fatturato vs {year - 1}",
            yr["revenue_net"] if (has_sales_yr and pyr["counts"]["sales"] > 0) else None,
            "actual" if (has_sales_yr and pyr["counts"]["sales"] > 0) else "missing",
            f"Confronto diretto del fatturato {year} rispetto allo stesso periodo del {year - 1}.",
            prev_value=pyr["revenue_net"] if pyr["counts"]["sales"] > 0 else None,
            missing_reason=f"Servono sia i dati {year} sia i dati storici {year - 1} per il confronto.",
        ),
        kpi_obj(
            "collections",
            "Totale Incassi Effettivi",
            yr["collections"] if has_cash else None,
            "actual" if has_cash else "missing",
            "Denaro realmente entrato in cassa o banca (distinto dal semplice fatturato emesso).",
            prev_value=pyr["collections"] if pyr["counts"]["cash_movements"] > 0 else None,
            missing_reason="Registra i movimenti bancari/cassa o segna le fatture come incassate.",
        ),
        kpi_obj(
            "purchases",
            "Totale Acquisti (Netto)",
            yr["purchases_net"] if has_purch_yr else None,
            "actual" if has_purch_yr else "missing",
            "Imponibile delle fatture di acquisto registrate nel periodo.",
            prev_value=pyr["purchases_net"] if pyr["counts"]["purchases"] > 0 else None,
            higher_is_better=False,
            missing_reason="Carica le fatture di acquisto fornitori (XML/ZIP/CSV).",
        ),
        kpi_obj(
            "vat_sales",
            "IVA sulle Vendite (Debito)",
            yr["vat_sales"] if has_sales_yr else None,
            "actual" if has_sales_yr else "missing",
            "IVA incassata o esigibile sulle fatture emesse verso i clienti.",
            prev_value=pyr["vat_sales"] if pyr["counts"]["sales"] > 0 else None,
            higher_is_better=False,
            missing_reason="Carica le fatture attive con aliquota e imposta IVA.",
        ),
        kpi_obj(
            "vat_purchases",
            "IVA sugli Acquisti (Credito)",
            yr["vat_purchases"] if has_costs_yr else None,
            "actual" if has_costs_yr else "missing",
            "IVA detraibile presente sulle fatture di acquisto e sulle spese documentate.",
            prev_value=pyr["vat_purchases"] if (pyr["counts"]["purchases"] > 0 or pyr["counts"]["costs"] > 0) else None,
            missing_reason="Carica le fatture passive o i costi documentati con IVA.",
        ),
        kpi_obj(
            "vat_balance",
            "Saldo IVA Stimato",
            yr["vat_balance"] if has_any_econ else None,
            "estimated" if has_any_econ else "missing",
            "Differenza tra IVA a debito e IVA a credito. Valore positivo = IVA da versare; negativo = credito.",
            higher_is_better=False,
            missing_reason="Servono fatture di vendita e/o acquisto per stimare il saldo IVA.",
        ),
        kpi_obj(
            "fixed_costs",
            "Costi Fissi",
            yr["fixed_costs"] if yr["counts"]["costs"] > 0 else None,
            "actual" if yr["counts"]["costs"] > 0 else "missing",
            "Spese ricorrenti che non dipendono dalle vendite (affitti, stipendi, utenze, rate, canoni).",
            prev_value=pyr["fixed_costs"] if pyr["counts"]["costs"] > 0 else None,
            higher_is_better=False,
            missing_reason="Inserisci o importa i costi fissi nella sezione Costi.",
        ),
        kpi_obj(
            "variable_costs",
            "Costi Variabili",
            yr["variable_costs"] if has_costs_yr else None,
            "actual" if has_costs_yr else "missing",
            "Spese proporzionali all'attività (acquisto merci, spedizioni, provvigioni, produzione).",
            prev_value=pyr["variable_costs"] if (pyr["counts"]["costs"] > 0 or pyr["counts"]["purchases"] > 0) else None,
            higher_is_better=False,
            missing_reason="Carica gli acquisti merce o i costi variabili.",
        ),
        kpi_obj(
            "contribution_margin",
            "Margine di Contribuzione",
            yr["contribution_margin"] if (has_sales_yr and has_costs_yr) else None,
            "actual" if (has_sales_yr and has_costs_yr) else "missing",
            "Fatturato netto meno costi variabili: mostra quanto resta per coprire i costi fissi e creare utile.",
            prev_value=pyr["contribution_margin"] if (pyr["counts"]["sales"] > 0 and (pyr["counts"]["costs"] > 0 or pyr["counts"]["purchases"] > 0)) else None,
            missing_reason="Servono sia fatturato di vendita sia costi variabili.",
        ),
        kpi_obj(
            "operating_margin",
            "Margine Operativo (EBIT)",
            yr["operating_margin"] if (has_sales_yr and has_costs_yr) else None,
            "actual" if (has_sales_yr and has_costs_yr) else "missing",
            "Risultato economico della gestione caratteristica: Fatturato − Costi Variabili − Costi Fissi.",
            prev_value=pyr["operating_margin"] if (pyr["counts"]["sales"] > 0 and (pyr["counts"]["costs"] > 0 or pyr["counts"]["purchases"] > 0)) else None,
            missing_reason="Servono fatturato, costi variabili e costi fissi completi.",
        ),
        kpi_obj(
            "profit_loss",
            "Utile / Perdita Operativa",
            yr["operating_margin"] if (has_sales_yr and yr["counts"]["costs"] > 0 and has_purch_yr) else None,
            "estimated" if (has_sales_yr and yr["counts"]["costs"] > 0 and has_purch_yr) else "missing",
            "Stima dell'utile o perdita ante-imposte sui dati caricati (da confermare col commercialista per ammortamenti e imposte).",
            prev_value=pyr["operating_margin"] if (pyr["counts"]["sales"] > 0 and pyr["counts"]["costs"] > 0) else None,
            missing_reason="Per stimare l'utile servono fatturato, acquisti e costi fissi/variabili completi.",
        ),
        kpi_obj(
            "liquidity",
            "Liquidità Disponibile",
            liq["liquidity_available"] if liq["has_liquidity_data"] else None,
            "actual" if liq["has_liquidity_data"] else "missing",
            "Somma dei saldi banca + cassa aggiornati con i movimenti effettivi.",
            missing_reason="Configura almeno un conto bancario o di cassa in Cash Flow.",
        ),
        kpi_obj(
            "cashflow_net",
            "Flusso di Cassa Netto",
            yr["net_cashflow"] if has_cash else None,
            "actual" if has_cash else "missing",
            "Differenza tra entrate effettive e uscite effettive nel periodo.",
            prev_value=pyr["net_cashflow"] if pyr["counts"]["cash_movements"] > 0 else None,
            missing_reason="Importa o registra i movimenti di entrata e uscita effettiva.",
        ),
        kpi_obj(
            "receivables",
            "Crediti da Incassare",
            liq["receivables"] if liq["has_receivables_data"] else None,
            "actual" if liq["has_receivables_data"] else "missing",
            "Totale lordo ancora dovuto dai clienti su fatture emesse non ancora incassate.",
            missing_reason="Nessuna fattura attiva o scadenza di incasso presente.",
        ),
        kpi_obj(
            "payables",
            "Debiti da Pagare",
            liq["payables"] if liq["has_receivables_data"] else None,
            "actual" if liq["has_receivables_data"] else "missing",
            "Totale lordo ancora dovuto ai fornitori su fatture passive non ancora pagate.",
            higher_is_better=False,
            missing_reason="Nessuna fattura passiva o scadenza di pagamento presente.",
        ),
    ]

    monthly_series = []
    for m in range(1, 13):
        ms, me = _date_bounds(year, m)
        md = _sum_period_data(db, company_id, ms, me, business_unit_id)
        monthly_series.append({
            "month": m,
            "label": calendar.month_abbr[m],
            "revenue": float(md["revenue_net"]),
            "purchases": float(md["purchases_net"]),
            "fixed_costs": float(md["fixed_costs"]),
            "variable_costs": float(md["variable_costs"]),
            "operating_margin": float(md["operating_margin"]),
            "cash_in": float(md["collections"]),
            "cash_out": float(md["cash_out"]),
        })

    store_breakdown = compute_store_comparison(db, company_id, year)["units"]
    breakeven_summary = compute_breakeven_and_pricing_model(
        db, company_id, year, business_unit_id=business_unit_id
    )
    has_any_data = (
        has_any_econ
        or liq["has_liquidity_data"]
        or db.query(Product).filter(Product.company_id == company_id).count() > 0
        or db.query(Employee).filter(Employee.company_id == company_id).count() > 0
        or db.query(DailyCashRegister).filter(DailyCashRegister.company_id == company_id).count() > 0
        or db.query(DailyVatEntry).filter(DailyVatEntry.company_id == company_id).count() > 0
        or db.query(MonthlySnapshot).filter(MonthlySnapshot.company_id == company_id).count() > 0
    )

    return {
        "year": year,
        "month": active_month,
        "business_unit_id": business_unit_id,
        "has_any_data": has_any_data,
        "kpis": kpis,
        "monthly_series": monthly_series,
        "cash_snapshot": {
            "cash_in": float(yr["collections"]),
            "cash_out": float(yr["cash_out"]),
            "bank_balance": float(liq["bank_balance"]) if liq["has_liquidity_data"] else None,
            "cash_balance": float(liq["cash_balance"]) if liq["has_liquidity_data"] else None,
        },
        "breakeven_summary": breakeven_summary,
        "store_breakdown": store_breakdown,
    }


def compute_vat_report(
    db: Session,
    company_id: int,
    year: int,
    business_unit_id: Optional[int] = None,
    month: Optional[int] = None,
) -> Dict[str, Any]:
    company = db.query(Company).filter(Company.id == company_id).first()
    regime = company.vat_regime if company else "quarterly"
    y_start, y_end = _date_bounds(year)
    yr = _sum_period_data(db, company_id, y_start, y_end, business_unit_id)

    monthly = []
    for m in range(1, 13):
        ms, me = _date_bounds(year, m)
        md = _sum_period_data(db, company_id, ms, me, business_unit_id)
        monthly.append({
            "month": m,
            "label": calendar.month_abbr[m],
            "vat_sales": float(md["vat_sales"]),
            "vat_purchases": float(md["vat_purchases"]),
            "vat_balance": float(md["vat_balance"]),
            "revenue_net": float(md["revenue_net"]),
            "revenue_gross": float(md["revenue_gross"]),
            "collections": float(md["collections"]),
        })

    quarterly = []
    for q in range(1, 5):
        slice_m = monthly[(q - 1) * 3 : q * 3]
        vs = sum(x["vat_sales"] for x in slice_m)
        vp = sum(x["vat_purchases"] for x in slice_m)
        quarterly.append({
            "quarter": f"T{q}",
            "vat_sales": round(vs, 2),
            "vat_purchases": round(vp, 2),
            "vat_balance": round(vs - vp, 2),
        })

    active_month = month if month is not None and 1 <= month <= 12 else date.today().month
    dm_start, dm_end = _date_bounds(year, active_month)
    dv_q = db.query(DailyVatEntry).filter(
        DailyVatEntry.company_id == company_id,
        DailyVatEntry.entry_date >= dm_start,
        DailyVatEntry.entry_date <= dm_end,
    )
    if business_unit_id is not None:
        dv_q = dv_q.filter(DailyVatEntry.business_unit_id == business_unit_id)
    dv_rows = dv_q.order_by(DailyVatEntry.entry_date.asc()).all()

    has_data = yr["counts"]["invoices"] > 0 or yr["counts"]["costs"] > 0 or yr["counts"]["daily_vat"] > 0
    annual_suggestion = (
        "IVA complessiva da pagare"
        if yr["vat_balance"] > 0
        else ("IVA sotto controllo" if has_data else "Dato mancante")
    )
    return {
        "year": year,
        "month": active_month,
        "vat_regime": regime,
        "has_data": has_data,
        "annual_suggestion": annual_suggestion,
        "summary": {
            "vat_sales": float(yr["vat_sales"]) if has_data else None,
            "vat_purchases": float(yr["vat_purchases"]) if has_data else None,
            "vat_debit": float(yr["vat_sales"]) if has_data else None,
            "vat_credit": float(yr["vat_purchases"]) if has_data else None,
            "vat_balance_estimated": float(yr["vat_balance"]) if has_data else None,
            "status": "estimated" if has_data else "missing",
        },
        "reconciliation": {
            "fatturato_imponibile": float(yr["revenue_net"]),
            "fatture_emesse_lordo": float(yr["revenue_gross"]),
            "incassi_effettivi": float(yr["collections"]),
            "differenza_emesso_vs_incassato": float(r2(yr["revenue_gross"] - yr["collections"])),
        },
        "monthly": monthly,
        "quarterly": quarterly,
        "daily_entries": [
            {
                "id": r.id,
                "entry_date": r.entry_date.isoformat(),
                "sales_net": float(r2(D(r.sales_net))),
                "sales_vat_rate": float(r2(D(r.sales_vat_rate))),
                "sales_vat": float(r2(D(r.sales_vat))),
                "purchases_net": float(r2(D(r.purchases_net))),
                "purchases_vat_rate": float(r2(D(r.purchases_vat_rate))),
                "purchases_vat": float(r2(D(r.purchases_vat))),
                "is_estimate": bool(r.is_estimate),
                "notes": r.notes,
            }
            for r in dv_rows
        ],
        "deadlines": build_vat_deadlines(year, regime),
    }


def compute_margins_report(
    db: Session,
    company_id: int,
    year: int,
    business_unit_id: Optional[int] = None,
) -> Dict[str, Any]:
    company = db.query(Company).filter(Company.id == company_id).first()
    threshold = D(company.low_margin_threshold_pct if company else 30)

    y_start, y_end = _date_bounds(year)
    yr = _sum_period_data(db, company_id, y_start, y_end, business_unit_id)

    prod_q = db.query(Product).filter(Product.company_id == company_id)
    inv_q = db.query(Invoice).filter(
        Invoice.company_id == company_id,
        Invoice.direction == "sale",
        Invoice.invoice_date >= y_start,
        Invoice.invoice_date <= y_end,
    )
    if business_unit_id is not None:
        prod_q = prod_q.filter(Product.business_unit_id == business_unit_id)
        inv_q = inv_q.filter(Invoice.business_unit_id == business_unit_id)

    products = prod_q.all()
    sales_invoices = inv_q.all()
    units = {u.id: u.name for u in db.query(BusinessUnit).filter(BusinessUnit.company_id == company_id).all()}

    product_rows = []
    cat_agg: Dict[str, Dict[str, Decimal]] = defaultdict(lambda: {
        "cost_total": Decimal("0"),
        "rev_total": Decimal("0"),
        "stock_value": Decimal("0"),
        "units_sold": Decimal("0"),
        "count": Decimal("0"),
    })
    low_margin_products = []

    for p in products:
        metrics = calculate_pricing_metrics(
            p.purchase_cost_net,
            p.sale_price_net,
            target_margin_pct=p.target_margin_pct or threshold,
            vat_rate=p.vat_rate,
        )
        m_pct = metrics["margin_pct"]
        is_low = m_pct is not None and Decimal(str(m_pct)) < threshold
        row = {
            "id": p.id,
            "business_unit_id": p.business_unit_id,
            "business_unit_name": units.get(p.business_unit_id, "Non assegnato"),
            "sku": p.sku,
            "name": p.name,
            "category": p.category,
            "supplier": p.supplier,
            "stock_qty": float(r2(D(p.stock_qty))),
            "units_sold": float(r2(D(p.units_sold))),
            "stock_value_cost": float(r2(D(p.stock_qty) * D(p.purchase_cost_net))),
            "is_low_margin": is_low,
            **metrics,
        }
        product_rows.append(row)
        if is_low:
            low_margin_products.append(row)

        qty_weight = D(p.units_sold) if D(p.units_sold) > 0 else Decimal("1")
        cat_agg[p.category]["cost_total"] += D(p.purchase_cost_net) * qty_weight
        cat_agg[p.category]["rev_total"] += D(p.sale_price_net) * qty_weight
        cat_agg[p.category]["stock_value"] += D(p.stock_qty) * D(p.purchase_cost_net)
        cat_agg[p.category]["units_sold"] += D(p.units_sold)
        cat_agg[p.category]["count"] += Decimal("1")

    by_category = []
    for cat_name, vals in sorted(cat_agg.items(), key=lambda kv: kv[1]["rev_total"], reverse=True):
        c_tot = vals["cost_total"]
        r_tot = vals["rev_total"]
        profit = r_tot - c_tot
        by_category.append({
            "category": cat_name,
            "products_count": int(vals["count"]),
            "units_sold": float(r2(vals["units_sold"])),
            "stock_value_cost": float(r2(vals["stock_value"])),
            "cost_total": float(r2(c_tot)),
            "revenue_potential": float(r2(r_tot)),
            "markup_pct": float(r2((profit / c_tot) * Decimal("100"))) if c_tot > 0 else None,
            "margin_pct": float(r2((profit / r_tot) * Decimal("100"))) if r_tot > 0 else None,
        })

    # Customer marginality view from active sales invoices (with explicit note if COGS per customer is missing)
    cust_agg: Dict[str, Dict[str, Decimal]] = defaultdict(lambda: {"revenue": Decimal("0"), "count": Decimal("0")})
    for inv in sales_invoices:
        cust_agg[inv.counterparty_name]["revenue"] += D(inv.taxable_amount)
        cust_agg[inv.counterparty_name]["count"] += Decimal("1")

    avg_margin_ratio = (yr["contribution_margin"] / yr["revenue_net"]) if yr["revenue_net"] > 0 else None
    by_customer = []
    for cust_name, vals in sorted(cust_agg.items(), key=lambda kv: kv[1]["revenue"], reverse=True):
        est_margin = (vals["revenue"] * avg_margin_ratio) if avg_margin_ratio is not None else None
        by_customer.append({
            "customer": cust_name,
            "invoices_count": int(vals["count"]),
            "revenue_net": float(r2(vals["revenue"])),
            "share_pct": float(r2((vals["revenue"] / yr["revenue_net"]) * Decimal("100"))) if yr["revenue_net"] > 0 else None,
            "estimated_contribution_margin": float(r2(est_margin)) if est_margin is not None else None,
            "margin_status": "estimated" if est_margin is not None else "missing",
        })

    gross_margin = yr["revenue_net"] - yr["purchases_net"]
    rev = yr["revenue_net"]
    cost_incidence_pct = ((yr["total_costs"] / rev) * Decimal("100")) if rev > 0 else None
    fixed_incidence_pct = ((yr["fixed_costs"] / rev) * Decimal("100")) if rev > 0 else None
    variable_incidence_pct = ((yr["variable_costs"] / rev) * Decimal("100")) if rev > 0 else None

    monthly_profitability = []
    for m in range(1, 13):
        ms, me = _date_bounds(year, m)
        md = _sum_period_data(db, company_id, ms, me, business_unit_id)
        m_pct = ((md["operating_margin"] / md["revenue_net"]) * Decimal("100")) if md["revenue_net"] > 0 else None
        c_pct = ((md["contribution_margin"] / md["revenue_net"]) * Decimal("100")) if md["revenue_net"] > 0 else None
        monthly_profitability.append({
            "month": m,
            "label": calendar.month_abbr[m],
            "revenue": float(md["revenue_net"]),
            "contribution_margin": float(md["contribution_margin"]),
            "operating_margin": float(md["operating_margin"]),
            "contribution_margin_pct": float(r2(c_pct)) if c_pct is not None else None,
            "operating_margin_pct": float(r2(m_pct)) if m_pct is not None else None,
        })

    return {
        "year": year,
        "low_margin_threshold_pct": float(r2(threshold)),
        "summary": {
            "gross_margin": float(r2(gross_margin)) if rev > 0 else None,
            "gross_margin_pct": float(r2((gross_margin / rev) * Decimal("100"))) if rev > 0 else None,
            "contribution_margin": float(yr["contribution_margin"]) if rev > 0 else None,
            "contribution_margin_pct": float(r2((yr["contribution_margin"] / rev) * Decimal("100"))) if rev > 0 else None,
            "operating_margin": float(yr["operating_margin"]) if rev > 0 else None,
            "operating_margin_pct": float(r2((yr["operating_margin"] / rev) * Decimal("100"))) if rev > 0 else None,
            "cost_incidence_pct": float(r2(cost_incidence_pct)) if cost_incidence_pct is not None else None,
            "fixed_incidence_pct": float(r2(fixed_incidence_pct)) if fixed_incidence_pct is not None else None,
            "variable_incidence_pct": float(r2(variable_incidence_pct)) if variable_incidence_pct is not None else None,
            "avg_markup_pct": to_num(_avg_markup_from_products(db, company_id, business_unit_id)),
            "status": "actual" if rev > 0 else "missing",
        },
        "products": product_rows,
        "low_margin_products": low_margin_products,
        "by_category": by_category,
        "by_customer": by_customer,
        "monthly_profitability": monthly_profitability,
    }


def compute_costs_report(
    db: Session,
    company_id: int,
    year: int,
    business_unit_id: Optional[int] = None,
) -> Dict[str, Any]:
    y_start, y_end = _date_bounds(year)
    yr = _sum_period_data(db, company_id, y_start, y_end, business_unit_id)

    cost_q = db.query(CostEntry).filter(
        CostEntry.company_id == company_id,
        CostEntry.entry_date >= y_start,
        CostEntry.entry_date <= y_end,
    )
    if business_unit_id is not None:
        cost_q = cost_q.filter(CostEntry.business_unit_id == business_unit_id)
    entries = cost_q.order_by(CostEntry.entry_date.desc()).all()

    cat_totals: Dict[Tuple[str, str], Decimal] = defaultdict(lambda: Decimal("0"))
    cat_monthly: Dict[str, Dict[int, Decimal]] = defaultdict(lambda: defaultdict(lambda: Decimal("0")))

    for c in entries:
        cat_totals[(c.cost_type, c.category)] += D(c.amount_net)
        cat_monthly[c.category][c.entry_date.month] += D(c.amount_net)

    def _build_rows(cost_type: str, standard_cats: List[str]) -> List[Dict[str, Any]]:
        seen = set(standard_cats)
        all_cats = list(standard_cats)
        for ct, cname in cat_totals.keys():
            if ct == cost_type and cname not in seen:
                all_cats.append(cname)
                seen.add(cname)
        rows = []
        for cname in all_cats:
            amt = cat_totals.get((cost_type, cname), Decimal("0"))
            months_map = cat_monthly.get(cname, {})
            anomalous = False
            anomaly_note = None
            non_zero_months = sorted((m, v) for m, v in months_map.items() if v > 0)
            if len(non_zero_months) >= 2:
                last_m, last_v = non_zero_months[-1]
                prev_vals = [v for _, v in non_zero_months[:-1]]
                prev_avg = sum(prev_vals, Decimal("0")) / Decimal(len(prev_vals))
                if prev_avg > 0 and last_v > prev_avg * Decimal("1.25"):
                    anomalous = True
                    diff_p = r2(((last_v - prev_avg) / prev_avg) * Decimal("100"))
                    anomaly_note = f"Mese {last_m:02d}: +{diff_p}% rispetto alla media dei mesi precedenti."
            rows.append({
                "cost_type": cost_type,
                "category": cname,
                "amount_net": float(r2(amt)),
                "incidence_on_revenue_pct": float(r2((amt / yr["revenue_net"]) * Decimal("100"))) if yr["revenue_net"] > 0 else None,
                "share_of_total_costs_pct": float(r2((amt / yr["total_costs"]) * Decimal("100"))) if yr["total_costs"] > 0 else None,
                "anomalous": anomalous,
                "anomaly_note": anomaly_note,
            })
        return rows

    units = {u.id: u.name for u in db.query(BusinessUnit).filter(BusinessUnit.company_id == company_id).all()}
    return {
        "year": year,
        "summary": {
            "fixed_total": float(yr["fixed_costs"]),
            "variable_total": float(yr["variable_costs"]),
            "total_costs": float(yr["total_costs"]),
            "revenue_net": float(yr["revenue_net"]),
            "fixed_incidence_pct": float(r2((yr["fixed_costs"] / yr["revenue_net"]) * Decimal("100"))) if yr["revenue_net"] > 0 else None,
            "variable_incidence_pct": float(r2((yr["variable_costs"] / yr["revenue_net"]) * Decimal("100"))) if yr["revenue_net"] > 0 else None,
        },
        "fixed_categories": _build_rows("fixed", FIXED_CATEGORIES),
        "variable_categories": _build_rows("variable", VARIABLE_CATEGORIES),
        "entries": [
            {
                "id": c.id,
                "business_unit_id": c.business_unit_id,
                "business_unit_name": units.get(c.business_unit_id, "Azienda"),
                "cost_type": c.cost_type,
                "category": c.category,
                "description": c.description,
                "supplier": c.supplier,
                "entry_date": c.entry_date.isoformat(),
                "amount_net": float(r2(D(c.amount_net))),
                "vat_rate": float(r2(D(c.vat_rate))),
                "vat_amount": float(r2(D(c.vat_amount))),
                "amount_gross": float(r2(D(c.amount_gross))),
                "classification_source": c.classification_source,
                "data_quality": c.data_quality,
                "linked_to_staff": "__work_hour_id:" in (c.notes or ""),
                "linked_to_cash": "__cm_id:" in (c.notes or ""),
                "linked_to_invoice": c.invoice_id is not None,
            }
            for c in entries[:200]
        ],
    }


def compute_cashflow_report(
    db: Session,
    company_id: int,
    year: int,
    business_unit_id: Optional[int] = None,
) -> Dict[str, Any]:
    y_start, y_end = _date_bounds(year)
    yr = _sum_period_data(db, company_id, y_start, y_end, business_unit_id)
    liq = _compute_liquidity_snapshot(db, company_id, business_unit_id)

    acc_q = db.query(CashAccount).filter(CashAccount.company_id == company_id)
    sched_q = db.query(ScheduledPayment).filter(ScheduledPayment.company_id == company_id)
    inv_q = db.query(Invoice).filter(Invoice.company_id == company_id)
    mov_q = db.query(CashMovement).filter(
        CashMovement.company_id == company_id,
        CashMovement.movement_date >= y_start,
        CashMovement.movement_date <= y_end,
    )
    if business_unit_id is not None:
        acc_q = acc_q.filter(CashAccount.business_unit_id == business_unit_id)
        sched_q = sched_q.filter(ScheduledPayment.business_unit_id == business_unit_id)
        inv_q = inv_q.filter(Invoice.business_unit_id == business_unit_id)
        mov_q = mov_q.filter(CashMovement.business_unit_id == business_unit_id)

    accounts = acc_q.all()
    scheduled = sched_q.order_by(ScheduledPayment.due_date.asc()).all()
    invoices = inv_q.all()
    movements = mov_q.order_by(CashMovement.movement_date.desc()).all()

    monthly = []
    running = Decimal("0")
    for m in range(1, 13):
        ms, me = _date_bounds(year, m)
        md = _sum_period_data(db, company_id, ms, me, business_unit_id)
        net = md["collections"] - md["cash_out"]
        running += net
        monthly.append({
            "month": m,
            "label": calendar.month_abbr[m],
            "inflows": float(md["collections"]),
            "outflows": float(md["cash_out"]),
            "net": float(r2(net)),
            "cumulative": float(r2(running)),
        })

    # 90-day forecast built strictly on current liquidity + scheduled payments + unpaid invoices with due dates
    today = date.today()
    horizon_events: Dict[date, Decimal] = defaultdict(lambda: Decimal("0"))
    for s in scheduled:
        if s.status != "paid" and s.due_date <= today + timedelta(days=90):
            ev_date = max(today, s.due_date)
            horizon_events[ev_date] += D(s.amount) if s.direction == "inflow" else -D(s.amount)

    linked_sched_inv_ids = {s.invoice_id for s in scheduled if s.invoice_id is not None}
    for inv in invoices:
        if inv.id in linked_sched_inv_ids:
            continue
        if inv.payment_status != "paid" and inv.due_date and inv.due_date <= today + timedelta(days=90):
            rem = max(Decimal("0"), D(inv.total_amount) - D(inv.paid_amount))
            if rem > 0:
                ev_date = max(today, inv.due_date)
                horizon_events[ev_date] += rem if inv.direction == "sale" else -rem

    forecast_points = []
    balance = liq["liquidity_available"]
    critical_periods = []
    for step_days in [0, 15, 30, 45, 60, 75, 90]:
        target_d = today + timedelta(days=step_days)
        if step_days > 0:
            prev_d = today + timedelta(days=step_days - 15)
            delta_bucket = sum((v for d, v in horizon_events.items() if prev_d < d <= target_d), Decimal("0"))
        else:
            delta_bucket = horizon_events.get(today, Decimal("0"))
        balance += delta_bucket
        is_negative = balance < 0
        if is_negative:
            critical_periods.append({
                "date": target_d.isoformat(),
                "projected_balance": float(r2(balance)),
                "note": "Possibile tensione di liquidità in base alle scadenze registrate.",
            })
        forecast_points.append({
            "label": "Oggi" if step_days == 0 else f"+{step_days} gg",
            "date": target_d.isoformat(),
            "projected_balance": float(r2(balance)),
            "bucket_delta": float(r2(delta_bucket)),
            "status": "forecast",
            "critical": is_negative,
        })

    emitted_total = yr["revenue_gross"]
    paid_invoices_total = sum((D(i.total_amount) for i in invoices if i.direction == "sale" and i.payment_status == "paid" and i.invoice_date.year == year), Decimal("0"))

    return {
        "year": year,
        "summary": {
            "inflows_actual": float(yr["collections"]),
            "outflows_actual": float(yr["cash_out"]),
            "net_cashflow": float(yr["net_cashflow"]),
            "liquidity_available": float(liq["liquidity_available"]) if liq["has_liquidity_data"] else None,
            "bank_balance": float(liq["bank_balance"]) if liq["has_liquidity_data"] else None,
            "cash_balance": float(liq["cash_balance"]) if liq["has_liquidity_data"] else None,
            "receivables": float(liq["receivables"]),
            "payables": float(liq["payables"]),
            "status": "actual" if liq["has_liquidity_data"] else "missing",
        },
        "distinction": {
            "fatture_emesse_lordo": float(r2(emitted_total)),
            "fatture_saldate": float(r2(paid_invoices_total)),
            "incassi_effettivi": float(yr["collections"]),
        },
        "monthly": monthly,
        "forecast_90d": forecast_points,
        "critical_periods": critical_periods,
        "accounts": [
            {
                "id": a.id,
                "name": a.name,
                "account_type": a.account_type,
                "opening_balance": float(r2(D(a.opening_balance))),
                "business_unit_id": a.business_unit_id,
            }
            for a in accounts
        ],
        "movements": [
            {
                "id": m.id,
                "direction": m.direction,
                "movement_date": m.movement_date.isoformat(),
                "amount": float(r2(D(m.amount))),
                "category": m.category,
                "counterparty": m.counterparty,
                "description": m.description,
                "business_unit_id": m.business_unit_id,
                "cash_account_id": m.cash_account_id,
            }
            for m in movements[:150]
        ],
        "scheduled_payments": [
            {
                "id": s.id,
                "direction": s.direction,
                "due_date": s.due_date.isoformat(),
                "amount": float(r2(D(s.amount))),
                "category": s.category,
                "counterparty": s.counterparty,
                "description": s.description,
                "status": s.status,
                "business_unit_id": s.business_unit_id,
            }
            for s in scheduled[:150]
        ],
    }


def compute_staff_report(
    db: Session,
    company_id: int,
    year: int,
    business_unit_id: Optional[int] = None,
) -> Dict[str, Any]:
    y_start, y_end = _date_bounds(year)
    yr = _sum_period_data(db, company_id, y_start, y_end, business_unit_id)

    emp_q = db.query(Employee).filter(Employee.company_id == company_id)
    wh_q = db.query(WorkHourEntry).filter(
        WorkHourEntry.company_id == company_id,
        WorkHourEntry.work_date >= y_start,
        WorkHourEntry.work_date <= y_end,
    )
    payroll_cost_q = db.query(CostEntry).filter(
        CostEntry.company_id == company_id,
        CostEntry.entry_date >= y_start,
        CostEntry.entry_date <= y_end,
        CostEntry.category.in_(("Stipendi", "Contributi")),
    )
    if business_unit_id is not None:
        emp_q = emp_q.filter(Employee.business_unit_id == business_unit_id)
        wh_q = wh_q.filter(WorkHourEntry.business_unit_id == business_unit_id)
        payroll_cost_q = payroll_cost_q.filter(CostEntry.business_unit_id == business_unit_id)

    employees = emp_q.all()
    emp_names = {e.id: e.full_name for e in employees}
    hours_entries = wh_q.order_by(WorkHourEntry.work_date.desc()).all()
    manual_payroll_costs = sum(
        (D(c.amount_net) for c in payroll_cost_q.all() if "__work_hour_id:" not in (c.notes or "")),
        Decimal("0"),
    )
    units = {u.id: u.name for u in db.query(BusinessUnit).filter(BusinessUnit.company_id == company_id).all()}

    by_emp: Dict[int, Dict[str, Decimal]] = defaultdict(lambda: {"ord": Decimal("0"), "ot": Decimal("0"), "cost": Decimal("0")})
    for h in hours_entries:
        by_emp[h.employee_id]["ord"] += D(h.ordinary_hours)
        by_emp[h.employee_id]["ot"] += D(h.overtime_hours)
        by_emp[h.employee_id]["cost"] += D(h.total_cost)

    total_hours = yr["total_hours"]
    hours_cost = yr["staff_cost_hours"]
    total_cost = r2(hours_cost + manual_payroll_costs)
    avg_hourly_cost = (hours_cost / total_hours) if total_hours > 0 else None
    personnel_pct_rev = ((total_cost / yr["revenue_net"]) * Decimal("100")) if yr["revenue_net"] > 0 and total_cost > 0 else None
    rev_per_hour = (yr["revenue_net"] / total_hours) if total_hours > 0 and yr["revenue_net"] > 0 else None
    margin_per_hour = (yr["operating_margin"] / total_hours) if total_hours > 0 and yr["revenue_net"] > 0 else None

    emp_rows = []
    for e in employees:
        agg = by_emp[e.id]
        tot_h = agg["ord"] + agg["ot"]
        emp_rows.append({
            "id": e.id,
            "full_name": e.full_name,
            "role_title": e.role_title,
            "department": e.department,
            "business_unit_id": e.business_unit_id,
            "business_unit_name": units.get(e.business_unit_id, "Azienda"),
            "hourly_cost_gross": float(r2(D(e.hourly_cost_gross))),
            "overtime_multiplier": float(r2(D(e.overtime_multiplier))),
            "ordinary_hours": float(r2(agg["ord"])),
            "overtime_hours": float(r2(agg["ot"])),
            "total_hours": float(r2(tot_h)),
            "total_cost": float(r2(agg["cost"])),
            "avg_cost_per_hour": float(r2(agg["cost"] / tot_h)) if tot_h > 0 else float(r2(D(e.hourly_cost_gross))),
            "is_active": e.is_active,
        })

    return {
        "year": year,
        "summary": {
            "employees_count": len(employees),
            "ordinary_hours": float(yr["ordinary_hours"]),
            "overtime_hours": float(yr["overtime_hours"]),
            "total_hours": float(total_hours),
            "personnel_cost": float(total_cost),
            "hours_cost": float(r2(hours_cost)),
            "manual_payroll_costs": float(r2(manual_payroll_costs)),
            "avg_hourly_cost": to_num(avg_hourly_cost),
            "personnel_incidence_pct": to_num(personnel_pct_rev),
            "revenue_per_hour": to_num(rev_per_hour),
            "operating_margin_per_hour": to_num(margin_per_hour),
            "status": "actual" if (hours_entries or manual_payroll_costs > 0) else "missing",
        },
        "employees": emp_rows,
        "recent_entries": [
            {
                "id": h.id,
                "employee_id": h.employee_id,
                "employee_name": emp_names.get(h.employee_id, "Dipendente"),
                "work_date": h.work_date.isoformat(),
                "ordinary_hours": float(r2(D(h.ordinary_hours))),
                "overtime_hours": float(r2(D(h.overtime_hours))),
                "total_cost": float(r2(D(h.total_cost))),
                "notes": h.notes,
            }
            for h in hours_entries[:100]
        ],
    }


def compute_store_comparison(db: Session, company_id: int, year: int) -> Dict[str, Any]:
    y_start, y_end = _date_bounds(year)
    units = db.query(BusinessUnit).filter(BusinessUnit.company_id == company_id).order_by(BusinessUnit.id.asc()).all()
    consolidated = _sum_period_data(db, company_id, y_start, y_end, None)

    rows = []
    for u in units:
        d = _sum_period_data(db, company_id, y_start, y_end, u.id)
        prods = db.query(Product).filter(Product.company_id == company_id, Product.business_unit_id == u.id).all()
        stock_val = sum((D(p.stock_qty) * D(p.purchase_cost_net) for p in prods), Decimal("0"))
        markup = _avg_markup_from_products(db, company_id, u.id)
        rev_share = ((d["revenue_net"] / consolidated["revenue_net"]) * Decimal("100")) if consolidated["revenue_net"] > 0 else None
        op_pct = ((d["operating_margin"] / d["revenue_net"]) * Decimal("100")) if d["revenue_net"] > 0 else None
        pers_pct = ((d["staff_cost_hours"] / d["revenue_net"]) * Decimal("100")) if d["revenue_net"] > 0 and d["staff_cost_hours"] > 0 else None

        rows.append({
            "id": u.id,
            "code": u.code,
            "name": u.name,
            "unit_type": u.unit_type,
            "category_focus": u.category_focus,
            "color": u.color,
            "revenue_net": float(d["revenue_net"]),
            "revenue_share_pct": to_num(rev_share),
            "purchases_net": float(d["purchases_net"]),
            "fixed_costs": float(d["fixed_costs"]),
            "variable_costs": float(d["variable_costs"]),
            "contribution_margin": float(d["contribution_margin"]),
            "operating_margin": float(d["operating_margin"]),
            "operating_margin_pct": to_num(op_pct),
            "net_cashflow": float(d["net_cashflow"]),
            "staff_cost": float(d["staff_cost_hours"]),
            "staff_incidence_pct": to_num(pers_pct),
            "total_hours": float(d["total_hours"]),
            "avg_markup_pct": to_num(markup),
            "stock_value_cost": float(r2(stock_val)),
            "products_count": len(prods),
        })

    return {
        "year": year,
        "units": rows,
        "consolidated": {
            "revenue_net": float(consolidated["revenue_net"]),
            "purchases_net": float(consolidated["purchases_net"]),
            "fixed_costs": float(consolidated["fixed_costs"]),
            "variable_costs": float(consolidated["variable_costs"]),
            "contribution_margin": float(consolidated["contribution_margin"]),
            "operating_margin": float(consolidated["operating_margin"]),
            "net_cashflow": float(consolidated["net_cashflow"]),
            "total_hours": float(consolidated["total_hours"]),
        },
    }


def compute_yoy_comparison(
    db: Session,
    company_id: int,
    year_a: int,
    year_b: int,
    business_unit_id: Optional[int] = None,
) -> Dict[str, Any]:
    a = _sum_period_data(db, company_id, *_date_bounds(year_a), business_unit_id)
    b = _sum_period_data(db, company_id, *_date_bounds(year_b), business_unit_id)
    markup_a = _avg_markup_from_products(db, company_id, business_unit_id)
    markup_b = markup_a  # catalog markup snapshot

    def _row(key: str, label: str, va: Optional[Decimal], vb: Optional[Decimal], unit: str = "eur", higher_is_better: bool = True) -> Dict[str, Any]:
        dp = pct_delta(vb, va)
        da = abs_delta(vb, va)
        if dp is None:
            trend = "neutral"
        elif (dp > 0 and higher_is_better) or (dp < 0 and not higher_is_better):
            trend = "positive"
        elif dp == 0:
            trend = "neutral"
        else:
            trend = "negative"
        return {
            "key": key,
            "label": label,
            "year_a": to_num(va),
            "year_b": to_num(vb),
            "delta_abs": da,
            "delta_pct": dp,
            "unit": unit,
            "trend": trend,
        }

    metrics = [
        _row("revenue", "Fatturato (Netto)", a["revenue_net"], b["revenue_net"]),
        _row("collections", "Incassi Effettivi", a["collections"], b["collections"]),
        _row("purchases", "Acquisti (Netto)", a["purchases_net"], b["purchases_net"], higher_is_better=False),
        _row("fixed_costs", "Costi Fissi", a["fixed_costs"], b["fixed_costs"], higher_is_better=False),
        _row("variable_costs", "Costi Variabili", a["variable_costs"], b["variable_costs"], higher_is_better=False),
        _row("vat_balance", "Saldo IVA Stimato", a["vat_balance"], b["vat_balance"], higher_is_better=False),
        _row("contribution_margin", "Margine di Contribuzione", a["contribution_margin"], b["contribution_margin"]),
        _row("operating_margin", "Utile / Margine Operativo", a["operating_margin"], b["operating_margin"]),
        _row("net_cashflow", "Cash Flow Netto", a["net_cashflow"], b["net_cashflow"]),
        _row("total_hours", "Ore Lavorate", a["total_hours"], b["total_hours"], unit="hours", higher_is_better=False),
        _row("avg_markup", "Ricarico Medio Listino (snapshot attuale)", markup_a, markup_b, unit="pct"),
    ]

    monthly = []
    for m in range(1, 13):
        ma = _sum_period_data(db, company_id, *_date_bounds(year_a, m), business_unit_id)
        mb = _sum_period_data(db, company_id, *_date_bounds(year_b, m), business_unit_id)
        monthly.append({
            "month": m,
            "label": calendar.month_abbr[m],
            "revenue_a": float(ma["revenue_net"]),
            "revenue_b": float(mb["revenue_net"]),
            "margin_a": float(ma["operating_margin"]),
            "margin_b": float(mb["operating_margin"]),
        })

    quarterly = []
    for q in range(1, 5):
        sl = monthly[(q - 1) * 3 : q * 3]
        quarterly.append({
            "quarter": f"Q{q}",
            "revenue_a": round(sum(x["revenue_a"] for x in sl), 2),
            "revenue_b": round(sum(x["revenue_b"] for x in sl), 2),
            "margin_a": round(sum(x["margin_a"] for x in sl), 2),
            "margin_b": round(sum(x["margin_b"] for x in sl), 2),
        })

    # Plain-Italian explanation of biggest variations
    explanations: List[str] = []
    if a["revenue_net"] == 0 and b["revenue_net"] == 0:
        explanations.append(
            f"Non risultano ancora dati di fatturato per {year_a} e {year_b}. Carica fatture o registri storici per attivare il confronto."
        )
    elif a["revenue_net"] == 0:
        explanations.append(
            f"Per il {year_a} mancano dati storici: nel {year_b} il fatturato registrato è €{r2(b['revenue_net']):,}."
        )
    else:
        rev_dp = pct_delta(b["revenue_net"], a["revenue_net"])
        purch_dp = pct_delta(b["purchases_net"], a["purchases_net"])
        fix_dp = pct_delta(b["fixed_costs"], a["fixed_costs"])
        op_diff = r2(b["operating_margin"] - a["operating_margin"])
        if rev_dp is not None:
            verb = "cresciuto" if rev_dp >= 0 else "diminuito"
            explanations.append(f"Il fatturato {year_b} è {verb} del {abs(rev_dp):.2f}% rispetto al {year_a}.")
        if purch_dp is not None and rev_dp is not None and purch_dp > rev_dp + 3:
            explanations.append(
                f"Attenzione ai costi diretti: gli acquisti sono saliti del {purch_dp:.2f}%, più velocemente del fatturato ({rev_dp:.2f}%), comprimendo la marginalità."
            )
        if fix_dp is not None and fix_dp > 5:
            explanations.append(f"I costi fissi sono aumentati del {fix_dp:.2f}% rispetto al {year_a}: verifica affitti, utenze e canoni.")
        explanations.append(
            f"Il risultato operativo passa da €{a['operating_margin']} ({year_a}) a €{b['operating_margin']} ({year_b}), con una variazione assoluta di €{op_diff}."
        )

    return {
        "year_a": year_a,
        "year_b": year_b,
        "metrics": metrics,
        "monthly": monthly,
        "quarterly": quarterly,
        "explanations": explanations,
    }


def compute_breakeven_and_pricing_model(
    db: Session,
    company_id: int,
    year: int,
    target_monthly_profit: Optional[Decimal] = None,
    sample_product_cost: Decimal = Decimal("10.00"),
    business_unit_id: Optional[int] = None,
) -> Dict[str, Any]:
    company = db.query(Company).filter(Company.id == company_id).first()
    threshold = D(company.low_margin_threshold_pct if company and company.low_margin_threshold_pct is not None else Decimal("35.00"))
    target_profit = D(target_monthly_profit) if target_monthly_profit is not None else D(
        company.target_monthly_operating_profit if company and getattr(company, "target_monthly_operating_profit", None) is not None else Decimal("1500.00")
    )
    sample_cost = D(sample_product_cost) if D(sample_product_cost) > 0 else Decimal("10.00")

    snap_q = db.query(MonthlySnapshot).filter(MonthlySnapshot.company_id == company_id, MonthlySnapshot.year == year)
    if business_unit_id is not None:
        snap_q = snap_q.filter(MonthlySnapshot.business_unit_id == business_unit_id)
    snapshots_by_month: Dict[int, List[MonthlySnapshot]] = defaultdict(list)
    for s in snap_q.all():
        snapshots_by_month[s.month].append(s)

    months = []
    rev_months = []
    var_months = []
    fix_months = []
    inv_months = []
    dep_total = Decimal("0")
    tfm_total = Decimal("0")

    for m in range(1, 13):
        ms, me = _date_bounds(year, m)
        md = _sum_period_data(db, company_id, ms, me, business_unit_id)
        snaps = snapshots_by_month.get(m, [])
        inv_val_list = [D(s.inventory_value) for s in snaps if s.inventory_value is not None]
        inv_val = sum(inv_val_list, Decimal("0")) if inv_val_list else None
        dep_m = sum((D(s.depreciation_monthly) for s in snaps), Decimal("0"))
        tfm_m = sum((D(s.tfm_monthly) for s in snaps), Decimal("0"))
        dep_total += dep_m
        tfm_total += tfm_m

        is_est = any(bool(s.is_estimate) for s in snaps)
        notes = " | ".join(s.notes for s in snaps if s.notes) or None

        rev_m = md["revenue_net"]
        var_m = md["variable_costs"]
        fix_m = md["fixed_costs"]

        if rev_m > 0:
            rev_months.append(rev_m)
        if var_m > 0:
            var_months.append(var_m)
        if fix_m > 0:
            fix_months.append(fix_m)
        if inv_val is not None:
            inv_months.append(inv_val)

        months.append({
            "month": m,
            "label": calendar.month_abbr[m],
            "revenue": float(rev_m),
            "variable_costs": float(var_m),
            "fixed_costs": float(fix_m),
            "inventory_value": float(r2(inv_val)) if inv_val is not None else None,
            "depreciation": float(r2(dep_m)),
            "tfm": float(r2(tfm_m)),
            "is_estimate": is_est,
            "notes": notes,
        })

    rev_total = sum(rev_months, Decimal("0"))
    var_total = sum(var_months, Decimal("0"))
    fix_total = sum(fix_months, Decimal("0"))
    has_data = rev_total > 0 or var_total > 0 or fix_total > 0

    if not has_data:
        return {
            "year": year,
            "status": "missing",
            "low_margin_threshold_pct": float(r2(threshold)),
            "target_monthly_profit": float(r2(target_profit)),
            "sample_product_cost": float(r2(sample_cost)),
            "annual": None,
            "monthly_avg": None,
            "indices_per_100": None,
            "pricing": None,
            "months": months,
            "depreciation_total": float(r2(dep_total)),
            "tfm_total": float(r2(tfm_total)),
        }

    avg_rev = (rev_total / Decimal(len(rev_months))) if rev_months else Decimal("0")
    avg_var = (var_total / Decimal(len(var_months))) if var_months else Decimal("0")
    avg_fix = (fix_total / Decimal(len(fix_months))) if fix_months else Decimal("0")
    avg_inv = (sum(inv_months, Decimal("0")) / Decimal(len(inv_months))) if inv_months else None

    gross_margin = rev_total - var_total
    operating_profit = gross_margin - fix_total
    margin_pct = (gross_margin / rev_total * Decimal("100")) if rev_total > 0 else None
    margin_control = (
        "OK" if (margin_pct is not None and margin_pct >= threshold)
        else ("MARGINE BASSO" if margin_pct is not None else "DATO MANCANTE")
    )

    denom = (Decimal("1") - (var_total / rev_total)) if rev_total > 0 else Decimal("0")
    breakeven_revenue = (fix_total / denom) if denom > 0 else None
    annual_forecast = avg_rev * Decimal("12")

    avg_contrib = avg_rev - avg_var
    avg_op_result = avg_contrib - avg_fix

    var_inc = (avg_var / avg_rev * Decimal("100")) if avg_rev > 0 else None
    fix_inc = (avg_fix / avg_rev * Decimal("100")) if avg_rev > 0 else None
    contrib_inc = (avg_contrib / avg_rev * Decimal("100")) if avg_rev > 0 else None
    ros_pct = (avg_op_result / avg_rev * Decimal("100")) if avg_rev > 0 else None

    current_markup = ((avg_rev - avg_var) / avg_var * Decimal("100")) if avg_var > 0 else None
    breakeven_markup = (avg_fix / avg_var * Decimal("100")) if avg_var > 0 else None
    needed_margin = avg_fix + target_profit
    needed_revenue = avg_var + needed_margin
    target_markup = ((needed_revenue - avg_var) / avg_var * Decimal("100")) if avg_var > 0 else None

    be_price_net = sample_cost * (Decimal("1") + (breakeven_markup or Decimal("0")) / Decimal("100")) if breakeven_markup is not None else None
    tg_price_net = sample_cost * (Decimal("1") + (target_markup or Decimal("0")) / Decimal("100")) if target_markup is not None else None

    return {
        "year": year,
        "status": "actual" if rev_total > 0 else "estimated",
        "low_margin_threshold_pct": float(r2(threshold)),
        "target_monthly_profit": float(r2(target_profit)),
        "sample_product_cost": float(r2(sample_cost)),
        "depreciation_total": float(r2(dep_total)),
        "tfm_total": float(r2(tfm_total)),
        "annual": {
            "revenue_total": float(r2(rev_total)),
            "variable_costs_total": float(r2(var_total)),
            "fixed_costs_total": float(r2(fix_total)),
            "gross_margin": float(r2(gross_margin)),
            "operating_profit": float(r2(operating_profit)),
            "margin_pct": to_num(margin_pct),
            "margin_control": margin_control,
            "breakeven_revenue": to_num(breakeven_revenue),
            "annual_revenue_forecast": float(r2(annual_forecast)),
            "avg_inventory_value": to_num(avg_inv),
        },
        "monthly_avg": {
            "revenue": float(r2(avg_rev)),
            "variable_costs": float(r2(avg_var)),
            "contribution_margin": float(r2(avg_contrib)),
            "fixed_costs": float(r2(avg_fix)),
            "operating_result": float(r2(avg_op_result)),
        },
        "indices_per_100": {
            "variable_costs_pct": to_num(var_inc),
            "fixed_costs_pct": to_num(fix_inc),
            "contribution_margin_pct": to_num(contrib_inc),
            "ros_pct": to_num(ros_pct),
        },
        "pricing": {
            "current_markup_pct": to_num(current_markup),
            "breakeven_markup_pct": to_num(breakeven_markup),
            "target_markup_pct": to_num(target_markup),
            "needed_monthly_margin": float(r2(needed_margin)),
            "needed_monthly_revenue": float(r2(needed_revenue)),
            "breakeven_price_net": to_num(be_price_net),
            "breakeven_price_gross_22": to_num(be_price_net * Decimal("1.22")) if be_price_net is not None else None,
            "target_price_net": to_num(tg_price_net),
            "target_price_gross_22": to_num(tg_price_net * Decimal("1.22")) if tg_price_net is not None else None,
        },
        "months": months,
    }


def compute_daily_cash_register(
    db: Session,
    company_id: int,
    year: int,
    month: int,
    business_unit_id: Optional[int] = None,
) -> Dict[str, Any]:
    active_month = month if 1 <= month <= 12 else date.today().month
    ms, me = _date_bounds(year, active_month)
    days_in_month = calendar.monthrange(year, active_month)[1]

    dc_q = db.query(DailyCashRegister).filter(
        DailyCashRegister.company_id == company_id,
        DailyCashRegister.entry_date >= ms,
        DailyCashRegister.entry_date <= me,
    )
    snap_q = db.query(MonthlySnapshot).filter(
        MonthlySnapshot.company_id == company_id,
        MonthlySnapshot.year == year,
        MonthlySnapshot.month == active_month,
    )
    if business_unit_id is not None:
        dc_q = dc_q.filter(DailyCashRegister.business_unit_id == business_unit_id)
        snap_q = snap_q.filter(MonthlySnapshot.business_unit_id == business_unit_id)

    by_day: Dict[int, Dict[str, Any]] = defaultdict(lambda: {"cash_in": Decimal("0"), "electronic_in": Decimal("0"), "cash_out": Decimal("0"), "notes": [], "ids": []})
    for r in dc_q.all():
        d_num = r.entry_date.day
        by_day[d_num]["cash_in"] += D(r.cash_in)
        by_day[d_num]["electronic_in"] += D(r.electronic_in)
        by_day[d_num]["cash_out"] += D(r.cash_out)
        by_day[d_num]["ids"].append(r.id)
        if r.notes:
            by_day[d_num]["notes"].append(r.notes)

    carryover = sum((D(s.cash_carryover) for s in snap_q.all()), Decimal("0"))
    progressive = carryover
    rows = []
    tot_cash_in = Decimal("0")
    tot_elec_in = Decimal("0")
    tot_cash_out = Decimal("0")
    neg_days = 0

    for d_num in range(1, days_in_month + 1):
        entry = by_day.get(d_num, {"cash_in": Decimal("0"), "electronic_in": Decimal("0"), "cash_out": Decimal("0"), "notes": [], "ids": []})
        c_in = r2(entry["cash_in"])
        e_in = r2(entry["electronic_in"])
        c_out = r2(entry["cash_out"])
        tot_in = r2(c_in + e_in)
        net_day = r2(c_in - c_out)
        progressive = r2(progressive + net_day)
        is_neg = progressive < 0
        if is_neg:
            neg_days += 1

        tot_cash_in += c_in
        tot_elec_in += e_in
        tot_cash_out += c_out

        rows.append({
            "day": d_num,
            "date": date(year, active_month, d_num).isoformat(),
            "cash_in": float(c_in),
            "electronic_in": float(e_in),
            "total_in": float(tot_in),
            "cash_out": float(c_out),
            "daily_net_cash": float(net_day),
            "progressive_cash": float(progressive),
            "control_status": "ATTENZIONE CASSA NEGATIVA" if is_neg else "OK",
            "is_negative": is_neg,
            "notes": " | ".join(entry["notes"]) if entry["notes"] else None,
            "entry_ids": entry["ids"],
        })

    # Annual summary across 12 months
    y_start, y_end = _date_bounds(year)
    yr_q = db.query(DailyCashRegister).filter(
        DailyCashRegister.company_id == company_id,
        DailyCashRegister.entry_date >= y_start,
        DailyCashRegister.entry_date <= y_end,
    )
    if business_unit_id is not None:
        yr_q = yr_q.filter(DailyCashRegister.business_unit_id == business_unit_id)
    yr_rows = yr_q.all()
    m_agg: Dict[int, Dict[str, Decimal]] = defaultdict(lambda: {"cash_in": Decimal("0"), "electronic_in": Decimal("0"), "cash_out": Decimal("0")})
    for r in yr_rows:
        m_agg[r.entry_date.month]["cash_in"] += D(r.cash_in)
        m_agg[r.entry_date.month]["electronic_in"] += D(r.electronic_in)
        m_agg[r.entry_date.month]["cash_out"] += D(r.cash_out)

    yr_cash = sum((v["cash_in"] for v in m_agg.values()), Decimal("0"))
    yr_pos = sum((v["electronic_in"] for v in m_agg.values()), Decimal("0"))
    yr_out = sum((v["cash_out"] for v in m_agg.values()), Decimal("0"))
    total_month_in = tot_cash_in + tot_elec_in
    elec_share = (tot_elec_in / total_month_in * Decimal("100")) if total_month_in > 0 else None

    return {
        "year": year,
        "month": active_month,
        "month_name": calendar.month_name[active_month],
        "carryover": float(r2(carryover)),
        "days": rows,
        "monthly_totals": {
            "total_cash_in": float(r2(tot_cash_in)),
            "total_electronic_in": float(r2(tot_elec_in)),
            "total_in": float(r2(total_month_in)),
            "total_cash_out": float(r2(tot_cash_out)),
            "net_cash_month": float(r2(tot_cash_in - tot_cash_out)),
            "cash_to_deposit": float(r2(carryover + tot_cash_in - tot_cash_out)),
            "negative_days_count": neg_days,
            "electronic_share_pct": to_num(elec_share),
        },
        "annual_summary": {
            "total_cash_year": float(r2(yr_cash)),
            "total_pos_year": float(r2(yr_pos)),
            "total_cash_expenses_year": float(r2(yr_out)),
            "net_cash_year": float(r2(yr_cash - yr_out)),
            "monthly_totals": [
                {
                    "month": m,
                    "label": calendar.month_abbr[m],
                    "cash_in": float(r2(m_agg[m]["cash_in"])),
                    "electronic_in": float(r2(m_agg[m]["electronic_in"])),
                    "cash_out": float(r2(m_agg[m]["cash_out"])),
                }
                for m in range(1, 13)
            ],
        },
    }
