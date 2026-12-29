from __future__ import annotations

import csv
import hashlib
import io
import json
import re
import zipfile
import xml.etree.ElementTree as ET
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import openpyxl
from docx import Document as DocxDocument
from pypdf import PdfReader
from sqlalchemy.orm import Session

from ..config import UPLOADS_DIR
from ..models import (
    BusinessUnit,
    CashAccount,
    CashMovement,
    Company,
    CostEntry,
    DailyCashRegister,
    DailyVatEntry,
    Employee,
    IngestionItem,
    Invoice,
    InvoiceLine,
    MonthlySnapshot,
    Product,
    ScheduledPayment,
    UploadedDocument,
    WorkHourEntry,
)
from ..security import encrypt_bytes
from .accounting import D, r2

COST_CLASSIFICATION_RULES: List[Tuple[str, str, List[str]]] = [
    ("fixed", "Affitti", ["affitt", "locazion", "canone immobili", "immobile", "negozio", "locale"]),
    ("fixed", "Stipendi", ["stipend", "busta paga", "retribuzion", "salari", "tfr", "dipendent"]),
    ("fixed", "Contributi", ["inps", "inail", "contribut", "previdenz", "f24"]),
    ("fixed", "Assicurazioni", ["assicuraz", "polizz", "rc ", "infortun"]),
    ("fixed", "Utenze ricorrenti", ["enel", "eni", "gas", "luce", "energia", "elettric", "acqua", "acea", "internet", "telefon", "tim", "vodafone", "fastweb", "fibra"]),
    ("fixed", "Canoni e abbonamenti", ["abbonament", "software", "saas", "canone", "pos ", "commercialista", "consulen", "noleggio", "marketing"]),
    ("fixed", "Rate e finanziamenti", ["rata", "mutuo", "finanziament", "leasing", "prestit", "banca rata", "interessi passivi"]),
    ("variable", "Trasporti", ["trasport", "carburant", "benzina", "gasolio", "autostrad", "pedaggi"]),
    ("variable", "Spedizioni", ["spedizion", "corrier", "gls", "dhl", "brt", "bartolini", "ups", "poste", "imballagg"]),
    ("variable", "Provvigioni", ["provvigion", "commission", "marketplace", "stripe", "paypal", "sumup"]),
    ("variable", "Materie prime", ["materia prima", "materie prime", "tessut", "filat", "accessori sartoria"]),
    ("variable", "Costi di produzione", ["produzion", "lavorazion", "confezion", "sartori", "tintori", "stampa capi"]),
    ("variable", "Acquisto merci", ["abbigliament", "capo", "capi", "giacc", "pantalon", "magli", "scarpe", "bambin", "donna", "uomo", "collezion", "stock", "merce", "merci", "fornitura"]),
]


def classify_expense(description: str, supplier: str = "") -> Tuple[str, str, float]:
    hay = f"{description} {supplier}".lower()
    for cost_type, category, keywords in COST_CLASSIFICATION_RULES:
        for kw in keywords:
            if kw in hay:
                return cost_type, category, 0.88
    return "variable", "Altri costi operativi", 0.45


def parse_italian_decimal(raw: Any) -> Decimal:
    if raw is None or raw == "":
        return Decimal("0.00")
    if isinstance(raw, (int, float, Decimal)):
        return D(raw)
    s = str(raw).strip()
    s = re.sub(r"[€\s]", "", s)
    if "," in s and "." in s:
        if s.rfind(",") > s.rfind("."):
            s = s.replace(".", "").replace(",", ".")
        else:
            s = s.replace(",", "")
    elif "," in s:
        s = s.replace(",", ".")
    try:
        return Decimal(s)
    except Exception:
        return Decimal("0.00")


def parse_italian_date(raw: Any) -> Optional[str]:
    if raw is None or str(raw).strip() == "":
        return None
    if isinstance(raw, datetime):
        return raw.date().isoformat()
    if isinstance(raw, date):
        return raw.isoformat()
    s = str(raw).strip()
    for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y", "%d.%m.%Y", "%Y/%m/%d"):
        try:
            return datetime.strptime(s[:10], fmt).date().isoformat()
        except ValueError:
            continue
    return None


def _normalize_vat(vat: Optional[str]) -> str:
    if not vat:
        return ""
    clean = re.sub(r"[^A-Za-z0-9]", "", vat).upper()
    if clean.startswith("IT"):
        clean = clean[2:]
    return clean


def _strip_ns(tag: str) -> str:
    return tag.split("}", 1)[-1] if "}" in tag else tag


def _find_child(elem: Optional[ET.Element], name: str) -> Optional[ET.Element]:
    if elem is None:
        return None
    for child in elem:
        if _strip_ns(child.tag) == name:
            return child
    return None


def _find_children(elem: Optional[ET.Element], name: str) -> List[ET.Element]:
    if elem is None:
        return []
    return [c for c in elem if _strip_ns(c.tag) == name]


def _text_of(elem: Optional[ET.Element], path: List[str]) -> str:
    cur = elem
    for step in path:
        cur = _find_child(cur, step)
        if cur is None:
            return ""
    return (cur.text or "").strip()


def _extract_xml_from_p7m(raw_bytes: bytes) -> bytes:
    start = raw_bytes.find(b"<?xml")
    for tag in (b"<p:FatturaElettronica", b"<FatturaElettronica", b"<p:DatiCorrispettivi", b"<DatiCorrispettivi"):
        if start == -1:
            start = raw_bytes.find(tag)
    if start == -1:
        return raw_bytes
    for end_tag in (
        b"</p:FatturaElettronica>",
        b"</FatturaElettronica>",
        b"</p:DatiCorrispettivi>",
        b"</DatiCorrispettivi>",
    ):
        end = raw_bytes.rfind(end_tag)
        if end != -1:
            return raw_bytes[start : end + len(end_tag)]
    return raw_bytes[start:]


def _is_corrispettivi_xml(raw_bytes: bytes) -> bool:
    try:
        xml_bytes = _extract_xml_from_p7m(raw_bytes)
        root = ET.fromstring(xml_bytes)
        return _strip_ns(root.tag) == "DatiCorrispettivi"
    except Exception:
        return False


def parse_corrispettivi_xml(raw_bytes: bytes) -> List[Dict[str, Any]]:
    xml_bytes = _extract_xml_from_p7m(raw_bytes)
    root = ET.fromstring(xml_bytes)
    if _strip_ns(root.tag) != "DatiCorrispettivi":
        raise ValueError("Il file XML non segue lo schema DatiCorrispettivi (Registratore Telematico AdE).")

    data_ora = _text_of(root, ["DataOraRilevazione"])
    entry_date = parse_italian_date(data_ora[:10]) if data_ora else date.today().isoformat()

    dati_rt = _find_child(root, "DatiRT")
    if dati_rt is None:
        dati_rt = root

    sales_net = Decimal("0.00")
    sales_vat = Decimal("0.00")
    weighted_rate_num = Decimal("0.00")
    weighted_rate_den = Decimal("0.00")

    for riep in _find_children(dati_rt, "Riepilogo"):
        amm = parse_italian_decimal(_text_of(riep, ["Ammontare"]) or "0")
        imp = parse_italian_decimal(_text_of(riep, ["Imposta"]) or "0")
        iva_el = _find_child(riep, "IVA")
        if iva_el is not None:
            if imp == 0:
                imp = parse_italian_decimal(_text_of(iva_el, ["Imposta"]) or "0")
            rate = parse_italian_decimal(_text_of(iva_el, ["AliquotaIVA"]) or "22")
        else:
            rate = parse_italian_decimal(_text_of(riep, ["AliquotaIVA"]) or "22")
        sales_net += amm
        sales_vat += imp
        if amm > 0:
            weighted_rate_num += amm * rate
            weighted_rate_den += amm

    sales_net = r2(sales_net)
    sales_vat = r2(sales_vat)
    avg_rate = r2(weighted_rate_num / weighted_rate_den) if weighted_rate_den > 0 else Decimal("22.00")

    items: List[Dict[str, Any]] = [
        {
            "item_type": "daily_vat",
            "confidence": 0.95,
            "ambiguity_reason": None,
            "payload": {
                "entry_date": entry_date,
                "sales_net": float(sales_net),
                "sales_vat_rate": float(avg_rate),
                "sales_vat": float(sales_vat),
                "purchases_net": 0.0,
                "purchases_vat_rate": 22.0,
                "purchases_vat": 0.0,
                "notes": "Importato da XML DatiCorrispettivi (Registratore Telematico AdE)",
            },
        }
    ]

    totali = _find_child(dati_rt, "Totali")
    cash_in = parse_italian_decimal(_text_of(dati_rt, ["PagatoContanti"]) or (_text_of(totali, ["PagatoContanti"]) if totali is not None else "0") or "0")
    elec_in = parse_italian_decimal(_text_of(dati_rt, ["PagatoElettronico"]) or (_text_of(totali, ["PagatoElettronico"]) if totali is not None else "0") or "0")
    if cash_in > 0 or elec_in > 0:
        items.append({
            "item_type": "daily_cash",
            "confidence": 0.95,
            "ambiguity_reason": None,
            "payload": {
                "entry_date": entry_date,
                "cash_in": float(r2(cash_in)),
                "electronic_in": float(r2(elec_in)),
                "cash_out": 0.0,
                "notes": "Importato da XML DatiCorrispettivi (Registratore Telematico AdE)",
            },
        })
    return items


def parse_fatturapa_xml(raw_bytes: bytes, company_vat: str = "") -> Dict[str, Any]:
    xml_bytes = _extract_xml_from_p7m(raw_bytes)
    root = ET.fromstring(xml_bytes)

    header = _find_child(root, "FatturaElettronicaHeader")
    body = _find_child(root, "FatturaElettronicaBody")
    if header is None or body is None:
        raise ValueError("Il file XML non segue lo schema FatturaPA (manca Header o Body).")

    cedente = _find_child(header, "CedentePrestatore")
    cessionario = _find_child(header, "CessionarioCommittente")

    ced_vat = _text_of(cedente, ["DatiAnagrafici", "IdFiscaleIVA", "IdCodice"]) or _text_of(
        cedente, ["DatiAnagrafici", "CodiceFiscale"]
    )
    ces_vat = _text_of(cessionario, ["DatiAnagrafici", "IdFiscaleIVA", "IdCodice"]) or _text_of(
        cessionario, ["DatiAnagrafici", "CodiceFiscale"]
    )
    ced_name = (
        _text_of(cedente, ["DatiAnagrafici", "Anagrafica", "Denominazione"])
        or f"{_text_of(cedente, ['DatiAnagrafici', 'Anagrafica', 'Nome'])} {_text_of(cedente, ['DatiAnagrafici', 'Anagrafica', 'Cognome'])}".strip()
        or "Fornitore"
    )
    ces_name = (
        _text_of(cessionario, ["DatiAnagrafici", "Anagrafica", "Denominazione"])
        or f"{_text_of(cessionario, ['DatiAnagrafici', 'Anagrafica', 'Nome'])} {_text_of(cessionario, ['DatiAnagrafici', 'Anagrafica', 'Cognome'])}".strip()
        or "Cliente"
    )

    dg = _find_child(_find_child(body, "DatiGenerali"), "DatiGeneraliDocumento")
    doc_type = _text_of(dg, ["TipoDocumento"]) or "TD01"
    inv_number = _text_of(dg, ["Numero"])
    inv_date = parse_italian_date(_text_of(dg, ["Data"])) or date.today().isoformat()
    doc_total_raw = _text_of(dg, ["ImportoTotaleDocumento"])

    dati_beni = _find_child(body, "DatiBeniServizi")
    lines = []
    for line_el in _find_children(dati_beni, "DettaglioLinee"):
        desc = _text_of(line_el, ["Descrizione"]) or "Articolo"
        qty = parse_italian_decimal(_text_of(line_el, ["Quantita"]) or "1")
        unit_p = parse_italian_decimal(_text_of(line_el, ["PrezzoUnitario"]) or "0")
        tot_p = parse_italian_decimal(_text_of(line_el, ["PrezzoTotale"]) or "0")
        rate = parse_italian_decimal(_text_of(line_el, ["AliquotaIVA"]) or "22")
        lines.append({
            "description": desc,
            "quantity": float(qty),
            "unit_price": float(unit_p),
            "taxable_amount": float(r2(tot_p)),
            "vat_rate": float(r2(rate)),
            "vat_amount": float(r2(tot_p * rate / Decimal("100"))),
        })

    riepilogo = _find_children(dati_beni, "DatiRiepilogo")
    taxable = Decimal("0.00")
    vat_amount = Decimal("0.00")
    main_rate = Decimal("22.00")
    vat_nature = ""
    if riepilogo:
        for r_el in riepilogo:
            imp = parse_italian_decimal(_text_of(r_el, ["ImponibileImporto"]))
            iva = parse_italian_decimal(_text_of(r_el, ["Imposta"]))
            rate = parse_italian_decimal(_text_of(r_el, ["AliquotaIVA"]))
            nat = _text_of(r_el, ["Natura"])
            taxable += imp
            vat_amount += iva
            main_rate = rate
            if nat and not vat_nature:
                vat_nature = nat
    elif lines:
        taxable = sum((D(l["taxable_amount"]) for l in lines), Decimal("0"))
        vat_amount = sum((D(l["vat_amount"]) for l in lines), Decimal("0"))
        main_rate = D(lines[0]["vat_rate"])

    total = parse_italian_decimal(doc_total_raw) if doc_total_raw else (taxable + vat_amount)
    if total == 0:
        total = taxable + vat_amount

    # Credit notes negative sign
    sign = Decimal("-1") if doc_type == "TD04" else Decimal("1")
    taxable *= sign
    vat_amount *= sign
    total *= sign

    due_date = _text_of(_find_child(_find_child(body, "DatiPagamento"), "DettaglioPagamento"), ["DataScadenzaPagamento"])
    due_date_iso = parse_italian_date(due_date)

    comp_v = _normalize_vat(company_vat)
    c_v = _normalize_vat(ced_vat)
    s_v = _normalize_vat(ces_vat)
    ambiguity = None
    confidence = 0.96
    if comp_v and c_v == comp_v:
        direction = "sale"
        counterparty_name, counterparty_vat = ces_name, ces_vat
    elif comp_v and s_v == comp_v:
        direction = "purchase"
        counterparty_name, counterparty_vat = ced_name, ced_vat
    else:
        direction = "purchase"
        counterparty_name, counterparty_vat = ced_name, ced_vat
        confidence = 0.65
        ambiguity = (
            "P.IVA aziendale non trovata né nel Cedente né nel Cessionario: verifica se la fattura è di "
            "vendita o acquisto e conferma il punto vendita."
        )

    first_desc = lines[0]["description"] if lines else counterparty_name
    cost_type, category, _ = classify_expense(first_desc, counterparty_name)

    return {
        "item_type": "invoice",
        "confidence": confidence,
        "ambiguity_reason": ambiguity,
        "payload": {
            "direction": direction,
            "doc_type": doc_type,
            "invoice_number": inv_number or "N/D",
            "invoice_date": inv_date,
            "due_date": due_date_iso,
            "counterparty_name": counterparty_name,
            "counterparty_vat": counterparty_vat,
            "taxable_amount": float(r2(taxable)),
            "vat_rate": float(r2(main_rate)),
            "vat_amount": float(r2(vat_amount)),
            "total_amount": float(r2(total)),
            "vat_nature": vat_nature or None,
            "suggested_cost_type": cost_type if direction == "purchase" else None,
            "suggested_category": category if direction == "purchase" else None,
            "lines": lines,
        },
    }


def _detect_csv_schema(headers: List[str]) -> str:
    hs = " ".join(h.lower() for h in headers)
    if any(k in hs for k in ("prezzo_acquisto", "costo_acquisto", "prezzo_vendita", "ricarico", "giacenza", "sku")):
        return "product"
    if any(k in hs for k in ("dipendente", "ore_ordinarie", "ore_straordinarie", "costo_orario")):
        return "hours"
    if any(k in hs for k in ("direzione", "numero_fattura", "controparte", "imponibile", "p_iva", "partita_iva")):
        return "invoice"
    if any(k in hs for k in ("tipo_costo", "categoria", "fornitore", "importo_netto", "descrizione")):
        return "cost"
    if any(k in hs for k in ("entrata", "uscita", "saldo", "movimento", "conto")):
        return "cash"
    return "unknown"


def _row_get(row: Dict[str, Any], candidates: List[str], default: Any = "") -> Any:
    lower_map = {str(k).strip().lower(): v for k, v in row.items()}
    for c in candidates:
        if c in lower_map and lower_map[c] not in (None, ""):
            return lower_map[c]
    for k, v in lower_map.items():
        for c in candidates:
            if c in k and v not in (None, ""):
                return v
    return default


def _parse_tabular_rows(headers: List[str], rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    schema = _detect_csv_schema(headers)
    items: List[Dict[str, Any]] = []
    for row in rows:
        if not any(str(v).strip() for v in row.values() if v is not None):
            continue
        if schema == "product":
            name = str(_row_get(row, ["nome", "prodotto", "articolo", "name", "descrizione"])).strip()
            if not name:
                continue
            cost = parse_italian_decimal(_row_get(row, ["costo_acquisto", "prezzo_acquisto", "costo", "purchase_cost"], 0))
            price = parse_italian_decimal(_row_get(row, ["prezzo_vendita", "vendita", "prezzo", "sale_price"], 0))
            items.append({
                "item_type": "product",
                "confidence": 0.90 if (cost > 0 and price > 0) else 0.60,
                "ambiguity_reason": None if (cost > 0 and price > 0) else "Costo acquisto o prezzo vendita mancante: verifica prima della conferma.",
                "payload": {
                    "sku": str(_row_get(row, ["sku", "codice"], "")).strip() or None,
                    "name": name,
                    "category": str(_row_get(row, ["categoria", "category"], "Abbigliamento")).strip() or "Abbigliamento",
                    "purchase_cost_net": float(r2(cost)),
                    "sale_price_net": float(r2(price)),
                    "vat_rate": float(r2(parse_italian_decimal(_row_get(row, ["iva", "aliquota", "vat_rate"], 22)))),
                    "stock_qty": float(r2(parse_italian_decimal(_row_get(row, ["giacenza", "quantita", "stock"], 0)))),
                    "units_sold": float(r2(parse_italian_decimal(_row_get(row, ["venduti", "pz_venduti", "units_sold"], 0)))),
                    "supplier": str(_row_get(row, ["fornitore", "supplier"], "")).strip() or None,
                    "store_hint": str(_row_get(row, ["punto_vendita", "negozio", "store", "sede"], "")).strip() or None,
                },
            })
        elif schema == "hours":
            emp = str(_row_get(row, ["dipendente", "nome", "employee"])).strip()
            if not emp:
                continue
            ord_h = parse_italian_decimal(_row_get(row, ["ore_ordinarie", "ordinarie", "ore"], 0))
            ot_h = parse_italian_decimal(_row_get(row, ["ore_straordinarie", "straordinarie", "straordinario"], 0))
            hc = parse_italian_decimal(_row_get(row, ["costo_orario", "paga_oraria"], 0))
            w_date = parse_italian_date(_row_get(row, ["data", "date"])) or date.today().isoformat()
            items.append({
                "item_type": "hours",
                "confidence": 0.85 if hc > 0 else 0.60,
                "ambiguity_reason": None if hc > 0 else "Costo orario mancante: verrà usato quello in anagrafica dipendente se presente.",
                "payload": {
                    "employee_name": emp,
                    "work_date": w_date,
                    "ordinary_hours": float(r2(ord_h)),
                    "overtime_hours": float(r2(ot_h)),
                    "hourly_cost_gross": float(r2(hc)),
                    "store_hint": str(_row_get(row, ["punto_vendita", "negozio", "reparto", "store"], "")).strip() or None,
                },
            })
        elif schema == "invoice":
            raw_dir = str(_row_get(row, ["direzione", "tipo", "direction"], "")).lower()
            direction = "sale" if any(k in raw_dir for k in ("vend", "attiv", "sale", "emess")) else "purchase"
            inv_num = str(_row_get(row, ["numero_fattura", "numero", "n_fattura"], "N/D")).strip()
            inv_date = parse_italian_date(_row_get(row, ["data_fattura", "data", "date"])) or date.today().isoformat()
            due_date = parse_italian_date(_row_get(row, ["scadenza", "data_scadenza", "due_date"]))
            taxable = parse_italian_decimal(_row_get(row, ["imponibile", "netto", "taxable"], 0))
            rate = parse_italian_decimal(_row_get(row, ["aliquota", "iva_pct", "vat_rate"], 22))
            vat_amt = parse_italian_decimal(_row_get(row, ["iva", "imposta", "vat_amount"], ""))
            if vat_amt == 0 and taxable > 0 and rate > 0:
                vat_amt = r2(taxable * rate / Decimal("100"))
            total = parse_italian_decimal(_row_get(row, ["totale", "lordo", "total"], "")) or (taxable + vat_amt)
            cp_name = str(_row_get(row, ["controparte", "cliente", "fornitore", "ragione_sociale"], "Non indicato")).strip()
            cp_vat = str(_row_get(row, ["p_iva", "partita_iva", "vat"], "")).strip() or None
            ct, cat, _ = classify_expense(str(_row_get(row, ["descrizione", "categoria"], cp_name)), cp_name)
            items.append({
                "item_type": "invoice",
                "confidence": 0.90 if raw_dir else 0.60,
                "ambiguity_reason": None if raw_dir else "Colonna direzione (vendita/acquisto) mancante: conferma manualmente.",
                "payload": {
                    "direction": direction,
                    "doc_type": "TD01",
                    "invoice_number": inv_num,
                    "invoice_date": inv_date,
                    "due_date": due_date,
                    "counterparty_name": cp_name,
                    "counterparty_vat": cp_vat,
                    "taxable_amount": float(r2(taxable)),
                    "vat_rate": float(r2(rate)),
                    "vat_amount": float(r2(vat_amt)),
                    "total_amount": float(r2(total)),
                    "suggested_cost_type": ct if direction == "purchase" else None,
                    "suggested_category": cat if direction == "purchase" else None,
                    "store_hint": str(_row_get(row, ["punto_vendita", "negozio", "store", "sede"], "")).strip() or None,
                    "lines": [],
                },
            })
        elif schema == "cost":
            desc = str(_row_get(row, ["descrizione", "voce", "causale", "description"], "")).strip()
            if not desc:
                continue
            sup = str(_row_get(row, ["fornitore", "supplier"], "")).strip()
            net = parse_italian_decimal(_row_get(row, ["importo_netto", "imponibile", "importo", "netto", "amount"], 0))
            rate = parse_italian_decimal(_row_get(row, ["aliquota", "iva_pct", "vat_rate"], 22))
            vat_amt = parse_italian_decimal(_row_get(row, ["iva", "imposta"], "")) or r2(net * rate / Decimal("100"))
            raw_type = str(_row_get(row, ["tipo_costo", "tipo", "cost_type"], "")).lower()
            raw_cat = str(_row_get(row, ["categoria", "category"], "")).strip()
            auto_ct, auto_cat, conf = classify_expense(desc, sup)
            ct = "fixed" if "fiss" in raw_type else ("variable" if "var" in raw_type else auto_ct)
            cat = raw_cat or auto_cat
            items.append({
                "item_type": "cost",
                "confidence": 0.92 if raw_cat else conf,
                "ambiguity_reason": None if (raw_cat and net > 0) else "Categoria o importo classificato automaticamente: verifica prima di salvare.",
                "payload": {
                    "cost_type": ct,
                    "category": cat,
                    "description": desc,
                    "supplier": sup or None,
                    "entry_date": parse_italian_date(_row_get(row, ["data", "date"])) or date.today().isoformat(),
                    "amount_net": float(r2(net)),
                    "vat_rate": float(r2(rate)),
                    "vat_amount": float(r2(vat_amt)),
                    "amount_gross": float(r2(net + vat_amt)),
                    "classification_source": "manual" if raw_cat else "auto",
                    "store_hint": str(_row_get(row, ["punto_vendita", "negozio", "store", "sede"], "")).strip() or None,
                },
            })
        elif schema == "cash":
            desc = str(_row_get(row, ["descrizione", "causale", "description"], "Movimento")).strip()
            in_amt = parse_italian_decimal(_row_get(row, ["entrata", "entrate", "inflow"], 0))
            out_amt = parse_italian_decimal(_row_get(row, ["uscita", "uscite", "outflow"], 0))
            amt = in_amt if in_amt > 0 else out_amt
            direction = "inflow" if in_amt > 0 else "outflow"
            if amt == 0:
                raw_amt = parse_italian_decimal(_row_get(row, ["importo", "amount"], 0))
                direction = "inflow" if raw_amt >= 0 else "outflow"
                amt = abs(raw_amt)
            if amt == 0:
                continue
            items.append({
                "item_type": "cash",
                "confidence": 0.85,
                "ambiguity_reason": None,
                "payload": {
                    "direction": direction,
                    "movement_date": parse_italian_date(_row_get(row, ["data", "date"])) or date.today().isoformat(),
                    "amount": float(r2(amt)),
                    "category": str(_row_get(row, ["categoria", "category"], "Operativo")).strip() or "Operativo",
                    "counterparty": str(_row_get(row, ["controparte", "fornitore", "cliente"], "")).strip() or None,
                    "description": desc,
                    "store_hint": str(_row_get(row, ["punto_vendita", "negozio", "store", "sede"], "")).strip() or None,
                },
            })
        else:
            # Unknown layout -> present raw row for review without inventing meaning
            items.append({
                "item_type": "cost",
                "confidence": 0.30,
                "ambiguity_reason": "Intestazioni CSV/Excel non riconosciute automaticamente: assegna categoria, tipo e importi.",
                "payload": {
                    "cost_type": "variable",
                    "category": "Altri costi operativi",
                    "description": str(row)[:240],
                    "entry_date": date.today().isoformat(),
                    "amount_net": 0.0,
                    "vat_rate": 22.0,
                    "vat_amount": 0.0,
                    "amount_gross": 0.0,
                    "raw_row": {str(k): str(v) for k, v in row.items()},
                },
            })
    return items


def parse_csv_bytes(raw_bytes: bytes) -> List[Dict[str, Any]]:
    text = raw_bytes.decode("utf-8-sig", errors="replace")
    sample = text[:2048]
    delim = ";" if sample.count(";") >= sample.count(",") else ","
    reader = csv.DictReader(io.StringIO(text), delimiter=delim)
    headers = list(reader.fieldnames or [])
    rows = list(reader)
    return _parse_tabular_rows(headers, rows)


ITALIAN_MONTHS = {
    "gen": 1, "gennaio": 1,
    "feb": 2, "febbraio": 2,
    "mar": 3, "marzo": 3,
    "apr": 4, "aprile": 4,
    "mag": 5, "maggio": 5,
    "giu": 6, "giugno": 6,
    "lug": 7, "luglio": 7,
    "ago": 8, "agosto": 8,
    "set": 9, "settembre": 9,
    "ott": 10, "ottobre": 10,
    "nov": 11, "novembre": 11,
    "dic": 12, "dicembre": 12,
}


def _extract_day_number(raw: Any) -> Optional[int]:
    if raw is None:
        return None
    s = str(raw).strip()
    if not s or "total" in s.lower() or "media" in s.lower():
        return None
    m = re.search(r"(\d{1,2})", s)
    if not m:
        return None
    d = int(m.group(1))
    return d if 1 <= d <= 31 else None


def parse_xlsx_bytes(raw_bytes: bytes, default_year: Optional[int] = None) -> List[Dict[str, Any]]:
    wb = openpyxl.load_workbook(io.BytesIO(raw_bytes), data_only=True)
    year = default_year or date.today().year
    sheet_names_lower = {name.strip().lower(): name for name in wb.sheetnames}

    # Format 1: Controllo di Gestione / "Input Dati" (Mese | Ricavi | Costi Variabili | Costi Fissi | Magazzino)
    if "input dati" in sheet_names_lower:
        ws = wb[sheet_names_lower["input dati"]]
        raw_rows = list(ws.iter_rows(values_only=True))
        if raw_rows:
            items: List[Dict[str, Any]] = []
            for r in raw_rows[1:]:
                if not r or r[0] is None:
                    continue
                m_key = str(r[0]).strip().lower()
                if m_key in ("totali", "totale", "media") or m_key not in ITALIAN_MONTHS:
                    continue
                m_num = ITALIAN_MONTHS[m_key]
                rev = parse_italian_decimal(r[1] if len(r) > 1 else 0)
                var_c = parse_italian_decimal(r[2] if len(r) > 2 else 0)
                fix_c = parse_italian_decimal(r[3] if len(r) > 3 else 0)
                inv_v = parse_italian_decimal(r[4] if len(r) > 4 else 0) if len(r) > 4 and r[4] not in (None, "") else None
                note = " ".join(str(x).strip() for x in r[5:] if x not in (None, "")).strip() or None
                if rev == 0 and var_c == 0 and fix_c == 0 and inv_v is None:
                    continue
                is_est = bool(note and "stima" in note.lower())
                items.append({
                    "item_type": "monthly_control",
                    "confidence": 0.78 if is_est else 0.90,
                    "ambiguity_reason": "Riga marcata come STIMA nel foglio originale: verifica prima di confermare." if is_est else None,
                    "payload": {
                        "year": year,
                        "month": m_num,
                        "revenue_net": float(r2(rev)),
                        "variable_costs": float(r2(var_c)),
                        "fixed_costs": float(r2(fix_c)),
                        "inventory_value": float(r2(inv_v)) if inv_v is not None else None,
                        "is_estimate": is_est,
                        "notes": note,
                    },
                })
            if items:
                return items

    # Detect monthly multi-sheet workbooks (Prima Nota Cassa or Registro IVA giornaliero)
    month_sheets = [(ITALIAN_MONTHS[k], name) for k, name in sheet_names_lower.items() if k in ITALIAN_MONTHS]
    if month_sheets:
        first_ws = wb[month_sheets[0][1]]
        first_headers = [str(c or "").strip().lower() for c in next(first_ws.iter_rows(min_row=1, max_row=1, values_only=True), [])]
        hdr_joined = " ".join(first_headers)

        # Format 2: Prima Nota Cassa (Incassi Contanti | Incassi Elettronici | Pagamenti Contanti)
        if "incassi contanti" in hdr_joined or "incassi elettronici" in hdr_joined:
            items = []
            for m_num, s_name in sorted(month_sheets):
                ws = wb[s_name]
                for r in ws.iter_rows(min_row=2, values_only=True):
                    if not r:
                        continue
                    d_num = _extract_day_number(r[0])
                    if not d_num:
                        continue
                    c_in = parse_italian_decimal(r[1] if len(r) > 1 else 0)
                    e_in = parse_italian_decimal(r[2] if len(r) > 2 else 0)
                    c_out = parse_italian_decimal(r[4] if len(r) > 4 else 0)
                    if c_in == 0 and e_in == 0 and c_out == 0:
                        continue
                    try:
                        entry_d = date(year, m_num, d_num).isoformat()
                    except ValueError:
                        continue
                    items.append({
                        "item_type": "daily_cash",
                        "confidence": 0.94,
                        "ambiguity_reason": None,
                        "payload": {
                            "entry_date": entry_d,
                            "cash_in": float(r2(c_in)),
                            "electronic_in": float(r2(e_in)),
                            "cash_out": float(r2(c_out)),
                        },
                    })
            return items

        # Format 3: Registro IVA Giornaliero (Vendite/Iponibile Vendite | IVA vendite | Acquisti | IVA acquisti)
        if "iva vendite" in hdr_joined or "iva acquisti" in hdr_joined:
            items = []
            for m_num, s_name in sorted(month_sheets):
                ws = wb[s_name]
                for r in ws.iter_rows(min_row=2, values_only=True):
                    if not r:
                        continue
                    d_num = _extract_day_number(r[0])
                    if not d_num:
                        continue
                    s_net = parse_italian_decimal(r[1] if len(r) > 1 else 0)
                    s_vat = parse_italian_decimal(r[2] if len(r) > 2 else 0)
                    p_net = parse_italian_decimal(r[3] if len(r) > 3 else 0)
                    p_vat = parse_italian_decimal(r[4] if len(r) > 4 else 0)
                    if s_net == 0 and s_vat == 0 and p_net == 0 and p_vat == 0:
                        continue
                    try:
                        entry_d = date(year, m_num, d_num).isoformat()
                    except ValueError:
                        continue
                    items.append({
                        "item_type": "daily_vat",
                        "confidence": 0.93,
                        "ambiguity_reason": None,
                        "payload": {
                            "entry_date": entry_d,
                            "sales_net": float(r2(s_net)),
                            "sales_vat_rate": 22.0,
                            "sales_vat": float(r2(s_vat if s_vat != 0 else r2(s_net * Decimal("0.22")))),
                            "purchases_net": float(r2(p_net)),
                            "purchases_vat_rate": 22.0,
                            "purchases_vat": float(r2(p_vat)),
                        },
                    })
            return items

    # Generic single-sheet fallback
    ws = wb.active
    raw_rows = list(ws.iter_rows(values_only=True))
    if not raw_rows:
        return []
    headers = [str(h or "").strip() for h in raw_rows[0]]
    rows = []
    for r in raw_rows[1:]:
        rows.append({headers[i]: r[i] if i < len(r) else None for i in range(len(headers))})
    return _parse_tabular_rows(headers, rows)


def _extract_doc_hints_from_text(text: str, filename: str) -> Dict[str, Any]:
    vat_match = re.search(r"\b(?:IT)?(\d{11})\b", text)
    date_match = re.search(r"\b(\d{2}[/-]\d{2}[/-]\d{4}|\d{4}-\d{2}-\d{2})\b", text)
    total_match = re.search(r"(?:totale(?:\s+documento|\s+fattura)?|importo\s+totale)[:\s€]*([0-9\.]+,[0-9]{2}|[0-9]+\.[0-9]{2})", text, re.I)
    taxable_match = re.search(r"(?:imponibile)[:\s€]*([0-9\.]+,[0-9]{2}|[0-9]+\.[0-9]{2})", text, re.I)
    vat_amt_match = re.search(r"(?:totale\s+iva|imposta|\biva\b(?:\s+22%|\s+10%|\s+4%)?)[:\s€]*([0-9\.]+,[0-9]{2}|[0-9]+\.[0-9]{2})", text, re.I)
    inv_no_match = re.search(r"(?:fattura\s*(?:n\.?|nr\.?|num\.?)|n\.?\s*doc)[:\s]*([A-Za-z0-9/\-_]+)", text, re.I)

    taxable = parse_italian_decimal(taxable_match.group(1)) if taxable_match else Decimal("0.00")
    vat_amt = parse_italian_decimal(vat_amt_match.group(1)) if vat_amt_match else Decimal("0.00")
    total = parse_italian_decimal(total_match.group(1)) if total_match else (taxable + vat_amt)
    inv_date = parse_italian_date(date_match.group(1)) if date_match else date.today().isoformat()
    ct, cat, _ = classify_expense(text[:600], filename)

    missing = []
    if taxable == 0:
        missing.append("imponibile")
    if not vat_match:
        missing.append("partita IVA")
    if not inv_no_match:
        missing.append("numero fattura")

    return {
        "item_type": "invoice",
        "confidence": 0.55 if not missing else 0.35,
        "ambiguity_reason": (
            f"Estrazione testuale da documento non strutturato ({filename}). "
            f"Verifica manualmente tutti gli importi"
            + (f" — campi incerti/mancanti: {', '.join(missing)}." if missing else ".")
        ),
        "payload": {
            "direction": "purchase",
            "doc_type": "TD01",
            "invoice_number": inv_no_match.group(1) if inv_no_match else "DA_VERIFICARE",
            "invoice_date": inv_date,
            "due_date": None,
            "counterparty_name": Path(filename).stem[:120],
            "counterparty_vat": vat_match.group(1) if vat_match else None,
            "taxable_amount": float(r2(taxable)),
            "vat_rate": 22.0,
            "vat_amount": float(r2(vat_amt)),
            "total_amount": float(r2(total)),
            "suggested_cost_type": ct,
            "suggested_category": cat,
            "text_excerpt": text[:800],
            "lines": [],
        },
    }


def parse_pdf_bytes(raw_bytes: bytes, filename: str) -> List[Dict[str, Any]]:
    reader = PdfReader(io.BytesIO(raw_bytes))
    chunks = []
    for page in reader.pages[:10]:
        chunks.append(page.extract_text() or "")
    text = "\n".join(chunks).strip()
    if not text:
        return [{
            "item_type": "invoice",
            "confidence": 0.15,
            "ambiguity_reason": (
                "PDF scansionato come immagine (nessun testo selezionabile trovato). "
                "Inserisci manualmente gli importi o carica il corrispondente file XML FatturaPA."
            ),
            "payload": {
                "direction": "purchase",
                "invoice_number": "DA_VERIFICARE",
                "invoice_date": date.today().isoformat(),
                "counterparty_name": Path(filename).stem[:120],
                "taxable_amount": 0.0,
                "vat_rate": 22.0,
                "vat_amount": 0.0,
                "total_amount": 0.0,
                "lines": [],
            },
        }]
    return [_extract_doc_hints_from_text(text, filename)]


def parse_docx_bytes(raw_bytes: bytes, filename: str) -> List[Dict[str, Any]]:
    doc = DocxDocument(io.BytesIO(raw_bytes))
    parts = [p.text for p in doc.paragraphs if p.text.strip()]
    for tbl in doc.tables:
        for row in tbl.rows:
            parts.append(" | ".join(cell.text.strip() for cell in row.cells))
    text = "\n".join(parts).strip()
    return [_extract_doc_hints_from_text(text, filename)]


def _resolve_store_unit_id(db: Session, company_id: int, default_bu_id: Optional[int], hint: Optional[str]) -> Optional[int]:
    if hint:
        h = hint.lower()
        units = db.query(BusinessUnit).filter(BusinessUnit.company_id == company_id).all()
        for u in units:
            if u.name.lower() in h or u.code.lower() in h or h in u.name.lower():
                return u.id
    return default_bu_id


def _is_duplicate_invoice(db: Session, company_id: int, payload: Dict[str, Any]) -> bool:
    inv_no = str(payload.get("invoice_number") or "").strip()
    inv_d = parse_italian_date(payload.get("invoice_date"))
    if not inv_no or inv_no in ("N/D", "DA_VERIFICARE") or not inv_d:
        return False
    existing = (
        db.query(Invoice)
        .filter(
            Invoice.company_id == company_id,
            Invoice.direction == payload.get("direction", "purchase"),
            Invoice.invoice_number == inv_no,
            Invoice.invoice_date == date.fromisoformat(inv_d),
        )
        .first()
    )
    return existing is not None


def _apply_item_to_db(db: Session, company: Company, doc: UploadedDocument, item: IngestionItem) -> Optional[int]:
    payload = json.loads(item.payload_json or "{}")
    bu_id = _resolve_store_unit_id(db, company.id, item.business_unit_id or doc.business_unit_id, payload.get("store_hint"))

    if item.item_type == "invoice":
        if _is_duplicate_invoice(db, company.id, payload):
            item.status = "duplicate"
            item.ambiguity_reason = "Fattura già presente in archivio (stesso numero, data e direzione)."
            return None
        inv_date = date.fromisoformat(parse_italian_date(payload.get("invoice_date")) or date.today().isoformat())
        due_iso = parse_italian_date(payload.get("due_date"))
        due_d = date.fromisoformat(due_iso) if due_iso else None
        inv = Invoice(
            company_id=company.id,
            business_unit_id=bu_id,
            document_id=doc.id,
            direction=payload.get("direction", "purchase"),
            doc_type=payload.get("doc_type", "TD01"),
            invoice_number=str(payload.get("invoice_number") or "N/D"),
            invoice_date=inv_date,
            due_date=due_d,
            counterparty_name=str(payload.get("counterparty_name") or "Non indicato"),
            counterparty_vat=payload.get("counterparty_vat"),
            taxable_amount=r2(D(payload.get("taxable_amount"))),
            vat_rate=r2(D(payload.get("vat_rate", 22))),
            vat_amount=r2(D(payload.get("vat_amount"))),
            total_amount=r2(D(payload.get("total_amount"))),
            vat_nature=payload.get("vat_nature"),
            payment_status="unpaid",
            paid_amount=Decimal("0.00"),
            data_quality="actual",
        )
        db.add(inv)
        db.flush()

        for ln in payload.get("lines") or []:
            db.add(InvoiceLine(
                company_id=company.id,
                invoice_id=inv.id,
                description=str(ln.get("description") or "Voce")[:300],
                quantity=D(ln.get("quantity", 1)),
                unit_price=D(ln.get("unit_price", 0)),
                taxable_amount=r2(D(ln.get("taxable_amount", 0))),
                vat_rate=r2(D(ln.get("vat_rate", 22))),
                vat_amount=r2(D(ln.get("vat_amount", 0))),
            ))

        if inv.direction == "purchase":
            ct = payload.get("suggested_cost_type") or "variable"
            cat = payload.get("suggested_category") or "Acquisto merci"
            db.add(CostEntry(
                company_id=company.id,
                business_unit_id=bu_id,
                document_id=doc.id,
                invoice_id=inv.id,
                cost_type=ct,
                category=cat,
                description=f"Fatt. {inv.invoice_number} — {inv.counterparty_name}",
                supplier=inv.counterparty_name,
                entry_date=inv.invoice_date,
                amount_net=inv.taxable_amount,
                vat_rate=inv.vat_rate,
                vat_amount=inv.vat_amount,
                amount_gross=inv.total_amount,
                classification_source="auto",
                data_quality="actual",
            ))

        if inv.due_date:
            db.add(ScheduledPayment(
                company_id=company.id,
                business_unit_id=bu_id,
                invoice_id=inv.id,
                direction="inflow" if inv.direction == "sale" else "outflow",
                due_date=inv.due_date,
                amount=inv.total_amount,
                category="Incasso fattura" if inv.direction == "sale" else "Pagamento fornitore",
                counterparty=inv.counterparty_name,
                description=f"Scadenza Fatt. {inv.invoice_number}",
                status="pending",
            ))

        item.status = "confirmed"
        return inv.id

    if item.item_type == "cost":
        net = r2(D(payload.get("amount_net")))
        rate = r2(D(payload.get("vat_rate", 22)))
        vat = r2(D(payload.get("vat_amount")))
        gross = r2(D(payload.get("amount_gross"))) or (net + vat)
        cost = CostEntry(
            company_id=company.id,
            business_unit_id=bu_id,
            document_id=doc.id,
            cost_type=payload.get("cost_type", "variable"),
            category=payload.get("category", "Altri costi operativi"),
            description=str(payload.get("description") or "Costo")[:300],
            supplier=payload.get("supplier"),
            entry_date=date.fromisoformat(parse_italian_date(payload.get("entry_date")) or date.today().isoformat()),
            amount_net=net,
            vat_rate=rate,
            vat_amount=vat,
            amount_gross=gross,
            classification_source=payload.get("classification_source", "auto"),
            data_quality="actual",
        )
        db.add(cost)
        db.flush()
        item.status = "confirmed"
        return cost.id

    if item.item_type == "product":
        prod = Product(
            company_id=company.id,
            business_unit_id=bu_id,
            sku=payload.get("sku"),
            name=str(payload.get("name") or "Articolo")[:200],
            category=str(payload.get("category") or "Abbigliamento")[:100],
            purchase_cost_net=r2(D(payload.get("purchase_cost_net"))),
            sale_price_net=r2(D(payload.get("sale_price_net"))),
            vat_rate=r2(D(payload.get("vat_rate", 22))),
            target_margin_pct=r2(company.low_margin_threshold_pct if company.low_margin_threshold_pct else Decimal("45.00")),
            stock_qty=r2(D(payload.get("stock_qty"))),
            units_sold=r2(D(payload.get("units_sold"))),
            supplier=payload.get("supplier"),
        )
        db.add(prod)
        db.flush()
        item.status = "confirmed"
        return prod.id

    if item.item_type == "cash":
        acc = db.query(CashAccount).filter(CashAccount.company_id == company.id).first()
        cm = CashMovement(
            company_id=company.id,
            cash_account_id=acc.id if acc else None,
            business_unit_id=bu_id,
            direction=payload.get("direction", "inflow"),
            movement_date=date.fromisoformat(parse_italian_date(payload.get("movement_date")) or date.today().isoformat()),
            amount=r2(D(payload.get("amount"))),
            category=str(payload.get("category") or "Operativo"),
            counterparty=payload.get("counterparty"),
            description=payload.get("description"),
        )
        db.add(cm)
        db.flush()
        item.status = "confirmed"
        return cm.id

    if item.item_type == "hours":
        emp_name = str(payload.get("employee_name") or "").strip()
        emp = db.query(Employee).filter(Employee.company_id == company.id, Employee.full_name.ilike(emp_name)).first()
        if not emp:
            emp = Employee(
                company_id=company.id,
                business_unit_id=bu_id,
                full_name=emp_name or "Dipendente",
                role_title="Addetto vendite",
                hourly_cost_gross=r2(D(payload.get("hourly_cost_gross"))),
                overtime_multiplier=Decimal("1.25"),
            )
            db.add(emp)
            db.flush()
        ord_h = D(payload.get("ordinary_hours"))
        ot_h = D(payload.get("overtime_hours"))
        rate = D(payload.get("hourly_cost_gross")) if D(payload.get("hourly_cost_gross")) > 0 else D(emp.hourly_cost_gross)
        cost = r2(ord_h * rate + ot_h * rate * D(emp.overtime_multiplier))
        wh = WorkHourEntry(
            company_id=company.id,
            business_unit_id=bu_id or emp.business_unit_id,
            employee_id=emp.id,
            work_date=date.fromisoformat(parse_italian_date(payload.get("work_date")) or date.today().isoformat()),
            ordinary_hours=r2(ord_h),
            overtime_hours=r2(ot_h),
            total_cost=cost,
        )
        db.add(wh)
        db.flush()
        if cost > 0:
            db.add(CostEntry(
                company_id=company.id,
                business_unit_id=wh.business_unit_id,
                document_id=doc.id,
                cost_type="fixed",
                category="Stipendi",
                description=f"Ore lavorate — {emp.full_name} ({r2(ord_h)}h ord., {r2(ot_h)}h straord.)",
                supplier=emp.full_name,
                entry_date=wh.work_date,
                amount_net=cost,
                vat_rate=Decimal("0.00"),
                vat_amount=Decimal("0.00"),
                amount_gross=cost,
                classification_source="auto",
                notes=f"__work_hour_id:{wh.id}",
            ))
        item.status = "confirmed"
        return wh.id

    if item.item_type == "daily_cash":
        e_date = date.fromisoformat(parse_italian_date(payload.get("entry_date")) or date.today().isoformat())
        existing = (
            db.query(DailyCashRegister)
            .filter(
                DailyCashRegister.company_id == company.id,
                DailyCashRegister.business_unit_id == bu_id,
                DailyCashRegister.entry_date == e_date,
            )
            .first()
        )
        if existing:
            existing.cash_in = r2(D(payload.get("cash_in")))
            existing.electronic_in = r2(D(payload.get("electronic_in")))
            existing.cash_out = r2(D(payload.get("cash_out")))
            existing.notes = payload.get("notes")
            rec_id = existing.id
        else:
            rec = DailyCashRegister(
                company_id=company.id,
                business_unit_id=bu_id,
                entry_date=e_date,
                cash_in=r2(D(payload.get("cash_in"))),
                electronic_in=r2(D(payload.get("electronic_in"))),
                cash_out=r2(D(payload.get("cash_out"))),
                notes=payload.get("notes"),
            )
            db.add(rec)
            db.flush()
            rec_id = rec.id
        item.status = "confirmed"
        return rec_id

    if item.item_type == "daily_vat":
        e_date = date.fromisoformat(parse_italian_date(payload.get("entry_date")) or date.today().isoformat())
        existing = (
            db.query(DailyVatEntry)
            .filter(
                DailyVatEntry.company_id == company.id,
                DailyVatEntry.business_unit_id == bu_id,
                DailyVatEntry.entry_date == e_date,
            )
            .first()
        )
        if existing:
            existing.sales_net = r2(D(payload.get("sales_net")))
            existing.sales_vat = r2(D(payload.get("sales_vat")))
            existing.purchases_net = r2(D(payload.get("purchases_net")))
            existing.purchases_vat = r2(D(payload.get("purchases_vat")))
            existing.notes = payload.get("notes")
            rec_id = existing.id
        else:
            rec = DailyVatEntry(
                company_id=company.id,
                business_unit_id=bu_id,
                entry_date=e_date,
                sales_net=r2(D(payload.get("sales_net"))),
                sales_vat_rate=r2(D(payload.get("sales_vat_rate", 22))),
                sales_vat=r2(D(payload.get("sales_vat"))),
                purchases_net=r2(D(payload.get("purchases_net"))),
                purchases_vat_rate=r2(D(payload.get("purchases_vat_rate", 22))),
                purchases_vat=r2(D(payload.get("purchases_vat"))),
                notes=payload.get("notes"),
            )
            db.add(rec)
            db.flush()
            rec_id = rec.id
        item.status = "confirmed"
        return rec_id

    if item.item_type == "monthly_control":
        y_val = int(payload.get("year") or date.today().year)
        m_val = int(payload.get("month") or 1)
        m_date = date(y_val, m_val, 1)
        is_est = bool(payload.get("is_estimate", False))
        rev = r2(D(payload.get("revenue_net")))
        var_c = r2(D(payload.get("variable_costs")))
        fix_c = r2(D(payload.get("fixed_costs")))
        inv_v = r2(D(payload.get("inventory_value"))) if payload.get("inventory_value") is not None else None
        note = payload.get("notes")

        if rev > 0:
            db.add(DailyVatEntry(
                company_id=company.id,
                business_unit_id=bu_id,
                entry_date=m_date,
                sales_net=rev,
                sales_vat_rate=Decimal("22.00"),
                sales_vat=r2(rev * Decimal("0.22")),
                is_estimate=is_est,
                notes=note or f"Import mensile Input Dati {m_val:02d}/{y_val}",
            ))
        if var_c > 0:
            db.add(CostEntry(
                company_id=company.id,
                business_unit_id=bu_id,
                document_id=doc.id,
                cost_type="variable",
                category="Acquisto merci",
                description=f"Costi variabili mensili {m_val:02d}/{y_val}",
                entry_date=m_date,
                amount_net=var_c,
                vat_rate=Decimal("22.00"),
                vat_amount=r2(var_c * Decimal("0.22")),
                amount_gross=r2(var_c * Decimal("1.22")),
                classification_source="auto",
                data_quality="estimated" if is_est else "actual",
                notes=note,
            ))
        if fix_c > 0:
            db.add(CostEntry(
                company_id=company.id,
                business_unit_id=bu_id,
                document_id=doc.id,
                cost_type="fixed",
                category="Altri costi operativi",
                description=f"Costi fissi mensili {m_val:02d}/{y_val}",
                entry_date=m_date,
                amount_net=fix_c,
                vat_rate=Decimal("0.00"),
                vat_amount=Decimal("0.00"),
                amount_gross=fix_c,
                classification_source="auto",
                data_quality="estimated" if is_est else "actual",
                notes=note,
            ))
        snap = (
            db.query(MonthlySnapshot)
            .filter(
                MonthlySnapshot.company_id == company.id,
                MonthlySnapshot.business_unit_id == bu_id,
                MonthlySnapshot.year == y_val,
                MonthlySnapshot.month == m_val,
            )
            .first()
        )
        if not snap:
            snap = MonthlySnapshot(company_id=company.id, business_unit_id=bu_id, year=y_val, month=m_val)
            db.add(snap)
        snap.inventory_value = inv_v
        snap.is_estimate = is_est
        snap.notes = note
        db.flush()
        item.status = "confirmed"
        return snap.id

    return None


def ingest_document(
    db: Session,
    company: Company,
    user_id: Optional[int],
    filename: str,
    raw_bytes: bytes,
    business_unit_id: Optional[int] = None,
    auto_confirm_high_confidence: bool = False,
) -> Dict[str, Any]:
    sha = hashlib.sha256(raw_bytes).hexdigest()
    existing_doc = (
        db.query(UploadedDocument)
        .filter(UploadedDocument.company_id == company.id, UploadedDocument.sha256_hash == sha)
        .first()
    )
    if existing_doc:
        return {
            "ok": True,
            "duplicate_file": True,
            "document_id": existing_doc.id,
            "message": f"File duplicato già caricato in precedenza: {existing_doc.filename}.",
            "extracted_count": 0,
            "auto_confirmed": 0,
            "pending_review": 0,
            "duplicates": 1,
            "missing_fields": [],
        }

    ext = Path(filename).suffix.lower().lstrip(".")
    if filename.lower().endswith(".xml.p7m"):
        ext = "xml.p7m"

    company_upload_dir = UPLOADS_DIR / f"company_{company.id}"
    company_upload_dir.mkdir(parents=True, exist_ok=True)
    enc_path = company_upload_dir / f"{sha[:16]}_{Path(filename).name}.enc"
    enc_path.write_bytes(encrypt_bytes(raw_bytes))

    doc = UploadedDocument(
        company_id=company.id,
        business_unit_id=business_unit_id,
        uploaded_by=user_id,
        filename=filename,
        file_ext=ext,
        sha256_hash=sha,
        file_size_bytes=len(raw_bytes),
        encrypted_path=str(enc_path),
        status="parsed",
    )
    db.add(doc)
    db.flush()

    parsed_items: List[Dict[str, Any]] = []
    missing_fields: List[str] = []
    parse_error: Optional[str] = None

    try:
        if ext in ("xml", "xml.p7m"):
            if _is_corrispettivi_xml(raw_bytes):
                parsed_items.extend(parse_corrispettivi_xml(raw_bytes))
            else:
                parsed_items.append(parse_fatturapa_xml(raw_bytes, company.vat_number or ""))
        elif ext == "zip":
            with zipfile.ZipFile(io.BytesIO(raw_bytes)) as zf:
                for member in zf.namelist():
                    if member.lower().endswith((".xml", ".xml.p7m")) and not member.startswith("__MACOSX"):
                        try:
                            mb = zf.read(member)
                            if _is_corrispettivi_xml(mb):
                                parsed_items.extend(parse_corrispettivi_xml(mb))
                            else:
                                parsed_items.append(parse_fatturapa_xml(mb, company.vat_number or ""))
                        except Exception as exc:
                            missing_fields.append(f"{member}: {exc}")
        elif ext == "csv":
            parsed_items.extend(parse_csv_bytes(raw_bytes))
        elif ext in ("xlsx", "xlsm"):
            parsed_items.extend(parse_xlsx_bytes(raw_bytes))
        elif ext == "pdf":
            parsed_items.extend(parse_pdf_bytes(raw_bytes, filename))
        elif ext == "docx":
            parsed_items.extend(parse_docx_bytes(raw_bytes, filename))
        else:
            missing_fields.append(f"Formato .{ext} archiviato in modo cifrato ma richiede revisione manuale.")
    except Exception as exc:
        parse_error = str(exc)
        doc.status = "error"
        missing_fields.append(f"Errore lettura documento: {parse_error}")

    auto_confirmed = 0
    pending_review = 0
    duplicates = 0

    for pi in parsed_items:
        item_type = pi["item_type"]
        payload = pi["payload"]
        conf = Decimal(str(pi.get("confidence", 0.7)))
        ambig = pi.get("ambiguity_reason")

        if item_type == "invoice" and _is_duplicate_invoice(db, company.id, payload):
            status_val = "duplicate"
            duplicates += 1
            ambig = "Fattura già registrata con stesso numero, data e direzione."
        else:
            status_val = "pending_review"

        ing_item = IngestionItem(
            company_id=company.id,
            document_id=doc.id,
            business_unit_id=_resolve_store_unit_id(db, company.id, business_unit_id, payload.get("store_hint")),
            item_type=item_type,
            status=status_val,
            confidence=conf,
            ambiguity_reason=ambig,
            payload_json=json.dumps(payload, ensure_ascii=False, default=str),
        )
        db.add(ing_item)
        db.flush()

        if auto_confirm_high_confidence and status_val == "pending_review" and conf >= Decimal("0.88") and not ambig:
            _apply_item_to_db(db, company, doc, ing_item)
            if ing_item.status == "confirmed":
                auto_confirmed += 1
            elif ing_item.status == "duplicate":
                duplicates += 1
        elif status_val == "pending_review":
            pending_review += 1

    if parse_error:
        doc.status = "error"
    elif pending_review > 0:
        doc.status = "needs_review"
    else:
        doc.status = "applied"

    summary = {
        "extracted_count": len(parsed_items),
        "auto_confirmed": auto_confirmed,
        "pending_review": pending_review,
        "duplicates": duplicates,
        "parse_error": parse_error,
    }
    doc.summary_json = json.dumps(summary, ensure_ascii=False)
    doc.missing_fields_json = json.dumps(missing_fields, ensure_ascii=False)
    db.commit()

    return {
        "ok": True,
        "duplicate_file": False,
        "document_id": doc.id,
        "filename": doc.filename,
        "status": doc.status,
        **summary,
        "missing_fields": missing_fields,
    }


def confirm_ingestion_item(
    db: Session,
    company: Company,
    item_id: int,
    override_payload: Optional[Dict[str, Any]] = None,
    override_bu_id: Optional[int] = None,
) -> Dict[str, Any]:
    item = (
        db.query(IngestionItem)
        .filter(IngestionItem.id == item_id, IngestionItem.company_id == company.id)
        .first()
    )
    if not item:
        raise ValueError("Elemento non trovato.")
    doc = db.query(UploadedDocument).filter(UploadedDocument.id == item.document_id).first()
    if override_payload is not None:
        item.payload_json = json.dumps(override_payload, ensure_ascii=False, default=str)
    if override_bu_id is not None:
        item.business_unit_id = override_bu_id

    created_id = _apply_item_to_db(db, company, doc, item)

    remaining = (
        db.query(IngestionItem)
        .filter(IngestionItem.document_id == doc.id, IngestionItem.status == "pending_review")
        .count()
    )
    if remaining == 0 and doc.status == "needs_review":
        doc.status = "applied"
    db.commit()
    return {"ok": True, "status": item.status, "created_record_id": created_id, "remaining_pending": remaining}
