from __future__ import annotations

import io
import json
from datetime import date
from typing import Any, Dict

import openpyxl
from openpyxl.styles import Font, PatternFill
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle
from sqlalchemy.orm import Session

from ..models import (
    AlertRecord,
    BusinessUnit,
    CashAccount,
    CashMovement,
    Company,
    CostEntry,
    DecisionRecord,
    Employee,
    Invoice,
    Product,
    ScheduledPayment,
    WorkHourEntry,
)
from .accounting import (
    compute_cashflow_report,
    compute_costs_report,
    compute_dashboard,
    compute_margins_report,
    compute_staff_report,
    compute_store_comparison,
    compute_vat_report,
)


def export_company_excel(db: Session, company: Company, year: int) -> bytes:
    wb = openpyxl.Workbook()
    header_fill = PatternFill("solid", fgColor="0F172A")
    header_font = Font(color="FFFFFF", bold=True)

    def _style_header(ws) -> None:
        for cell in ws[1]:
            cell.fill = header_fill
            cell.font = header_font

    # Sheet 1: Dashboard KPI
    ws = wb.active
    ws.title = "Dashboard KPI"
    dash = compute_dashboard(db, company.id, year)
    ws.append(["Indicatore", "Valore", "Stato", "Variazione %", "Spiegazione"])
    _style_header(ws)
    for k in dash["kpis"]:
        ws.append([
            k["label"],
            k["value"] if k["value"] is not None else "DATO MANCANTE",
            k["status"].upper(),
            k["delta_pct"] if k["delta_pct"] is not None else "",
            k["explanation"],
        ])

    # Sheet 2: Centri Operativi (solo se presenti più unità)
    sc = compute_store_comparison(db, company.id, year)
    if len(sc["units"]) > 1:
        ws_s = wb.create_sheet("Centri Operativi")
        ws_s.append(["Centro Operativo", "Tipo", "Fatturato Netto", "Acquisti", "Costi Fissi", "Costi Variabili", "Margine Operativo", "Cash Flow", "Ricarico Medio %"])
        _style_header(ws_s)
        for u in sc["units"]:
            ws_s.append([u["name"], u["unit_type"], u["revenue_net"], u["purchases_net"], u["fixed_costs"], u["variable_costs"], u["operating_margin"], u["net_cashflow"], u["avg_markup_pct"]])

    # Sheet 3: IVA
    ws_v = wb.create_sheet("Controllo IVA")
    vat = compute_vat_report(db, company.id, year)
    ws_v.append(["Mese", "IVA Vendite", "IVA Acquisti", "Saldo IVA", "Fatturato Netto", "Incassi Effettivi"])
    _style_header(ws_v)
    for m in vat["monthly"]:
        ws_v.append([m["label"], m["vat_sales"], m["vat_purchases"], m["vat_balance"], m["revenue_net"], m["collections"]])

    # Sheet 4: Margini & Prodotti
    ws_p = wb.create_sheet("Prodotti e Margini")
    mr = compute_margins_report(db, company.id, year)
    ws_p.append(["Punto Vendita", "SKU", "Prodotto", "Categoria", "Costo Netto", "Prezzo Netto", "Ricarico %", "Margine %", "Prezzo Consigliato Netto", "Giacenza"])
    _style_header(ws_p)
    for p in mr["products"]:
        ws_p.append([p["business_unit_name"], p["sku"] or "", p["name"], p["category"], p["purchase_cost_net"], p["sale_price_net"], p["markup_pct"], p["margin_pct"], p["suggested_sale_price_net"], p["stock_qty"]])

    # Sheet 5: Costi
    ws_c = wb.create_sheet("Costi")
    cr = compute_costs_report(db, company.id, year)
    ws_c.append(["Data", "Punto Vendita", "Tipo", "Categoria", "Descrizione", "Fornitore", "Netto", "IVA", "Lordo"])
    _style_header(ws_c)
    for e in cr["entries"]:
        ws_c.append([e["entry_date"], e["business_unit_name"], e["cost_type"], e["category"], e["description"], e["supplier"] or "", e["amount_net"], e["vat_amount"], e["amount_gross"]])

    # Sheet 6: Cash Flow
    ws_cf = wb.create_sheet("Cash Flow")
    cf = compute_cashflow_report(db, company.id, year)
    ws_cf.append(["Mese", "Entrate", "Uscite", "Saldo Mese", "Cumulato"])
    _style_header(ws_cf)
    for m in cf["monthly"]:
        ws_cf.append([m["label"], m["inflows"], m["outflows"], m["net"], m["cumulative"]])

    # Sheet 7: Personale
    ws_st = wb.create_sheet("Personale")
    st = compute_staff_report(db, company.id, year)
    ws_st.append(["Dipendente", "Ruolo", "Punto Vendita", "Ore Ord.", "Ore Straord.", "Totale Ore", "Costo Totale", "Costo Medio/h"])
    _style_header(ws_st)
    for e in st["employees"]:
        ws_st.append([e["full_name"], e["role_title"] or "", e["business_unit_name"], e["ordinary_hours"], e["overtime_hours"], e["total_hours"], e["total_cost"], e["avg_cost_per_hour"]])

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def export_company_pdf(db: Session, company: Company, year: int) -> bytes:
    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, rightMargin=32, leftMargin=32, topMargin=32, bottomMargin=32)
    styles = getSampleStyleSheet()
    elements = [
        Paragraph(f"<b>{company.name}</b> — Report Controllo di Gestione {year}", styles["Title"]),
        Paragraph(f"Generato il {date.today().isoformat()} · Dati deterministici verificabili", styles["Normal"]),
        Spacer(1, 14),
    ]

    dash = compute_dashboard(db, company.id, year)
    kpi_data = [["Indicatore", "Valore", "Stato", "Var. %"]]
    for k in dash["kpis"]:
        val_txt = "DATO MANCANTE" if k["status"] == "missing" else f"EUR {k['value']:,.2f}"
        dp = f"{k['delta_pct']:+.2f}%" if k["delta_pct"] is not None else "-"
        kpi_data.append([k["label"], val_txt, k["status"].upper(), dp])

    tbl = Table(kpi_data, colWidths=[230, 110, 90, 75])
    tbl.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#0F172A")),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
        ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#CBD5E1")),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#F8FAFC")]),
        ("FONTSIZE", (0, 0), (-1, -1), 8.5),
        ("ALIGN", (1, 1), (1, -1), "RIGHT"),
    ]))
    elements.append(tbl)
    elements.append(Spacer(1, 16))

    sc = compute_store_comparison(db, company.id, year)
    if len(sc["units"]) > 1:
        elements.append(Paragraph("<b>Ripartizione Centri Operativi</b>", styles["Heading2"]))
        s_data = [["Centro Operativo", "Fatturato", "Costi Fissi", "Costi Var.", "Margine Op."]]
        for u in sc["units"]:
            s_data.append([
                u["name"],
                f"EUR {u['revenue_net']:,.2f}",
                f"EUR {u['fixed_costs']:,.2f}",
                f"EUR {u['variable_costs']:,.2f}",
                f"EUR {u['operating_margin']:,.2f}",
            ])
        stbl = Table(s_data, colWidths=[165, 85, 85, 85, 85])
        stbl.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#2563EB")),
            ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
            ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#CBD5E1")),
            ("FONTSIZE", (0, 0), (-1, -1), 8.5),
        ]))
        elements.append(stbl)
        elements.append(Spacer(1, 12))
    elements.append(Paragraph(
        "Nota: i valori contrassegnati come DATO MANCANTE riflettono l'assenza di documenti contabili caricati; "
        "nessun dato viene stimato o inventato in assenza di evidenza.",
        styles["Italic"],
    ))

    doc.build(elements)
    return buf.getvalue()


def create_tenant_backup(db: Session, company: Company) -> Dict[str, Any]:
    cid = company.id

    def _dump(model_cls):
        rows = db.query(model_cls).filter(model_cls.company_id == cid).all()
        out = []
        for r in rows:
            d = {}
            for col in model_cls.__table__.columns:
                val = getattr(r, col.name)
                d[col.name] = str(val) if val is not None else None
            out.append(d)
        return out

    return {
        "backup_date": date.today().isoformat(),
        "company": {
            "id": company.id,
            "name": company.name,
            "vat_number": company.vat_number,
            "tax_code": company.tax_code,
            "vat_regime": company.vat_regime,
            "obsidian_vault_path": company.obsidian_vault_path,
        },
        "business_units": _dump(BusinessUnit),
        "invoices": _dump(Invoice),
        "costs": _dump(CostEntry),
        "products": _dump(Product),
        "cash_accounts": _dump(CashAccount),
        "cash_movements": _dump(CashMovement),
        "scheduled_payments": _dump(ScheduledPayment),
        "employees": _dump(Employee),
        "work_hours": _dump(WorkHourEntry),
        "alerts": _dump(AlertRecord),
        "decisions": _dump(DecisionRecord),
    }
