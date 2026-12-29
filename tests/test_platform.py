from __future__ import annotations

import io
import os
import shutil
import sys
import tempfile
from pathlib import Path

# Isolated temp dirs BEFORE importing backend modules
TMP_ROOT = Path(tempfile.mkdtemp(prefix="pmi_test_"))
TMP_DATA = TMP_ROOT / "data"
TMP_VAULT = TMP_ROOT / "vault"
TMP_DATA.mkdir(parents=True, exist_ok=True)
TMP_VAULT.mkdir(parents=True, exist_ok=True)
(TMP_VAULT / "Home.md").write_text("# Test Vault\n", encoding="utf-8")
(TMP_VAULT / "index.md").write_text("# Index\n\n## 📊 Report Economici (`01-Report-Economici/`)\n\n## ⚠️ Analisi & Alert (`02-Analisi-e-Alert/`)\n\n## 🧭 Decisioni Aziendali (`03-Decisioni-Aziendali/`)\n", encoding="utf-8")

os.environ["PMI_DATA_DIR"] = str(TMP_DATA)
os.environ["DATABASE_URL"] = f"sqlite:///{TMP_DATA / 'test.db'}"
os.environ["PMI_DEFAULT_VAULT_PATH"] = str(TMP_VAULT)
os.environ["PMI_DISABLE_SCHEDULER"] = "1"
os.environ["PMI_SKIP_EXTERNAL_MACRO"] = "1"

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

import openpyxl
from docx import Document as DocxDocument
from fastapi.testclient import TestClient

from backend.main import app


def make_fatturapa_xml(inv_num: str, inv_date: str, ced_vat: str, ces_vat: str, taxable: str, vat: str, due_date: str = "2027-01-15") -> bytes:
    total = f"{float(taxable) + float(vat):.2f}"
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<p:FatturaElettronica versione="FPR12" xmlns:p="http://ivaservizi.agenziaentrate.gov.it/docs/xsd/fatture/v1.2">
  <FatturaElettronicaHeader>
    <CedentePrestatore>
      <DatiAnagrafici>
        <IdFiscaleIVA><IdPaese>IT</IdPaese><IdCodice>{ced_vat}</IdCodice></IdFiscaleIVA>
        <Anagrafica><Denominazione>Cedente Test Srl</Denominazione></Anagrafica>
      </DatiAnagrafici>
    </CedentePrestatore>
    <CessionarioCommittente>
      <DatiAnagrafici>
        <IdFiscaleIVA><IdPaese>IT</IdPaese><IdCodice>{ces_vat}</IdCodice></IdFiscaleIVA>
        <Anagrafica><Denominazione>Cliente Test Srl</Denominazione></Anagrafica>
      </DatiAnagrafici>
    </CessionarioCommittente>
  </FatturaElettronicaHeader>
  <FatturaElettronicaBody>
    <DatiGenerali>
      <DatiGeneraliDocumento>
        <TipoDocumento>TD01</TipoDocumento>
        <Divisa>EUR</Divisa>
        <Data>{inv_date}</Data>
        <Numero>{inv_num}</Numero>
        <ImportoTotaleDocumento>{total}</ImportoTotaleDocumento>
      </DatiGeneraliDocumento>
    </DatiGenerali>
    <DatiBeniServizi>
      <DettaglioLinee>
        <NumeroLinea>1</NumeroLinea>
        <Descrizione>Capi abbigliamento bambini</Descrizione>
        <Quantita>10.00</Quantita>
        <PrezzoUnitario>{float(taxable)/10:.2f}</PrezzoUnitario>
        <PrezzoTotale>{taxable}</PrezzoTotale>
        <AliquotaIVA>22.00</AliquotaIVA>
      </DettaglioLinee>
      <DatiRiepilogo>
        <AliquotaIVA>22.00</AliquotaIVA>
        <ImponibileImporto>{taxable}</ImponibileImporto>
        <Imposta>{vat}</Imposta>
      </DatiRiepilogo>
    </DatiBeniServizi>
    <DatiPagamento>
      <DettaglioPagamento>
        <DataScadenzaPagamento>{due_date}</DataScadenzaPagamento>
        <ImportoPagamento>{total}</ImportoPagamento>
      </DettaglioPagamento>
    </DatiPagamento>
  </FatturaElettronicaBody>
</p:FatturaElettronica>""".encode("utf-8")


def run_tests() -> None:
    try:
        with TestClient(app) as client:
            # 1. Health check
            r = client.get("/api/health")
            assert r.status_code == 200 and r.json()["ok"] is True

            # 2. Login to seeded POSELLA WORLD S.r.l. (single S.r.l., ZERO business units, ZERO fake data)
            r = client.post("/api/auth/login", json={"email": "admin@posellaworld.it", "password": "Posella2026!"})
            assert r.status_code == 200, r.text
            data_a = r.json()
            token_a = data_a["access_token"]
            hdr_a = {"Authorization": f"Bearer {token_a}"}
            assert data_a["company"]["name"] == "POSELLA WORLD S.r.l."
            assert len(data_a["business_units"]) == 0

            dash_empty = client.get("/api/analytics/dashboard?year=2026", headers=hdr_a).json()
            assert dash_empty["has_any_data"] is False
            rev_kpi = next(k for k in dash_empty["kpis"] if k["key"] == "revenue_year")
            assert rev_kpi["status"] == "missing" and rev_kpi["value"] is None

            # Set POSELLA WORLD VAT number so XML detects sale vs purchase automatically
            r = client.put("/api/company/profile", json={"vat_number": "11122233344"}, headers=hdr_a)
            assert r.status_code == 200

            # 3. Multi-tenant isolation: register Company B
            r_b = client.post("/api/auth/register-company", json={
                "full_name": "B Owner",
                "email": "owner@companyb.it",
                "password": "Password123!",
                "company_name": "Company B Srl",
                "vat_number": "55566677788",
                "gdpr_consent": True,
            })
            assert r_b.status_code == 200, r_b.text
            hdr_b = {"Authorization": f"Bearer {r_b.json()['access_token']}"}

            # 4. Upload FatturaPA XML (sale and purchase for single S.r.l., no business_unit_id) + duplicate check
            xml_sale = make_fatturapa_xml("V-01", "2026-06-10", "11122233344", "99988877766", "1000.00", "220.00")
            up1 = client.post(
                "/api/documents/upload",
                headers=hdr_a,
                data={"auto_confirm": "true"},
                files={"file": ("fatt_vendita_1.xml", xml_sale, "application/xml")},
            ).json()
            assert up1["auto_confirmed"] == 1 and up1["duplicates"] == 0

            # Duplicate file hash blocked
            up_dup = client.post(
                "/api/documents/upload",
                headers=hdr_a,
                data={"auto_confirm": "true"},
                files={"file": ("fatt_vendita_1_copy.xml", xml_sale, "application/xml")},
            ).json()
            assert up_dup["duplicate_file"] is True

            xml_purch = make_fatturapa_xml("A-01", "2026-06-12", "88877766655", "11122233344", "400.00", "88.00")
            up2 = client.post(
                "/api/documents/upload",
                headers=hdr_a,
                data={"auto_confirm": "true"},
                files={"file": ("fatt_acq_1.xml", xml_purch, "application/xml")},
            ).json()
            assert up2["auto_confirmed"] == 1

            # Ensure Company B CANNOT see Company A's invoices or dashboard data
            b_invs = client.get("/api/records/invoices", headers=hdr_b).json()["invoices"]
            assert len(b_invs) == 0
            b_dash = client.get("/api/analytics/dashboard?year=2026", headers=hdr_b).json()
            assert b_dash["has_any_data"] is False

            # 5. CSV & XLSX & DOCX import checks (no business unit column)
            csv_products = "sku;nome;categoria;costo_acquisto;prezzo_vendita;iva;giacenza;venduti\nART1;Giacca Invernale;Capospalla;50,00;100,00;22;10;5\nART2;Tshirt Basic;Maglie;20,00;25,00;22;30;12\n".encode("utf-8")
            up_csv = client.post("/api/documents/upload", headers=hdr_a, data={"auto_confirm": "true"}, files={"file": ("prodotti.csv", csv_products, "text/csv")}).json()
            assert up_csv["auto_confirmed"] == 2

            # Excel upload (costs)
            wb = openpyxl.Workbook()
            ws = wb.active
            ws.append(["data", "descrizione", "fornitore", "importo_netto", "aliquota"])
            ws.append(["2026-06-01", "Bolletta Enel energia", "Enel", 200, 22])
            ws.append(["2026-06-15", "Bolletta Enel energia extra", "Enel", 350, 22])
            xb = io.BytesIO()
            wb.save(xb)
            up_xl = client.post("/api/documents/upload", headers=hdr_a, data={"auto_confirm": "true"}, files={"file": ("costi.xlsx", xb.getvalue(), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")}).json()
            assert up_xl["extracted_count"] == 2

            # DOCX upload (routes to review queue)
            docx_io = io.BytesIO()
            d = DocxDocument()
            d.add_paragraph("Fattura n. DOCX-99 del 10/06/2026 Imponibile 150,00 IVA 33,00 Totale 183,00 P.IVA 01234567890")
            d.save(docx_io)
            up_docx = client.post("/api/documents/upload", headers=hdr_a, data={"auto_confirm": "false"}, files={"file": ("doc_fornitore.docx", docx_io.getvalue(), "application/vnd.openxmlformats-officedocument.wordprocessingml.document")}).json()
            assert up_docx["pending_review"] == 1

            # 6. Verify Markup vs Margin exact math (Cost=50, Price=100 => Markup=100%, Margin=50%)
            calc = client.get("/api/analytics/pricing-calculator?purchase_cost_net=50&sale_price_net=100&target_margin_pct=50").json()
            assert calc["markup_pct"] == 100.0
            assert calc["margin_pct"] == 50.0
            assert calc["suggested_sale_price_net"] == 100.0

            # 7. VAT exact math (Sale VAT 220, Purchase VAT 88 => balance = 132 if no extra standalone costs)
            vat = client.get("/api/analytics/vat?year=2026", headers=hdr_a).json()
            assert vat["summary"]["vat_sales"] == 220.0
            assert vat["summary"]["vat_purchases"] == 88.0
            assert vat["summary"]["vat_balance_estimated"] == 132.0
            assert vat["ade_integration"]["direct_api_connected"] is False

            # 8. Single S.r.l. has no business units; optional multi-unit still works on Company B
            sc_a = client.get("/api/analytics/stores?year=2026", headers=hdr_a).json()
            assert len(sc_a["units"]) == 0
            assert sc_a["consolidated"]["revenue_net"] == 1000.0
            bu_b1 = client.post("/api/company/business-units", headers=hdr_b, json={"code": "UNIT_A", "name": "Unità A"}).json()
            bu_b2 = client.post("/api/company/business-units", headers=hdr_b, json={"code": "UNIT_B", "name": "Unità B"}).json()
            assert bu_b1["ok"] is True and bu_b2["ok"] is True
            sc_b = client.get("/api/analytics/stores?year=2026", headers=hdr_b).json()
            assert len(sc_b["units"]) == 2

            # 9. Cash flow forecast detects crunch when large scheduled outflow exceeds balance
            client.post("/api/records/cash-accounts", headers=hdr_a, json={"name": "Banca Principale", "account_type": "bank", "opening_balance": 500})
            client.post("/api/records/scheduled-payments", headers=hdr_a, json={"direction": "outflow", "due_date": "2027-01-10", "amount": 1500, "description": "Fornitore urgente"})
            cf = client.get("/api/analytics/cashflow?year=2026", headers=hdr_a).json()
            assert len(cf["critical_periods"]) >= 1

            # 10. Staff & hours calculation (single S.r.l., no business_unit_id)
            emp_r = client.post("/api/records/employees", headers=hdr_a, json={"full_name": "Giulia Bianchi", "hourly_cost_gross": 15.0, "overtime_multiplier": 1.25}).json()
            wh_r = client.post("/api/records/work-hours", headers=hdr_a, json={"employee_id": emp_r["id"], "work_date": "2026-06-15", "ordinary_hours": 8, "overtime_hours": 2}).json()
            # 8*15 + 2*15*1.25 = 120 + 37.50 = 157.50
            assert wh_r["total_cost"] == 157.5

            # 11. Alerts engine (low margin + cash crunch)
            al_res = client.post("/api/intelligence/alerts/analyze?year=2026", headers=hdr_a).json()
            assert al_res["new_alerts"] >= 2
            alerts = client.get("/api/intelligence/alerts", headers=hdr_a).json()["alerts"]
            assert any("liquidità" in a["title"].lower() for a in alerts)
            assert any("margine" in a["title"].lower() for a in alerts)

            # 12. YoY comparison with historical 2025 invoice
            client.post("/api/records/invoices", headers=hdr_a, json={"direction": "sale", "invoice_number": "V-2025-1", "invoice_date": "2025-06-10", "counterparty_name": "Cliente Storico", "taxable_amount": 800, "vat_rate": 22})
            yoy = client.get("/api/analytics/yoy?year_a=2025&year_b=2026", headers=hdr_a).json()
            rev_row = next(m for m in yoy["metrics"] if m["key"] == "revenue")
            assert rev_row["year_a"] == 800.0 and rev_row["year_b"] == 1000.0 and rev_row["delta_pct"] == 25.0

            # 13. Obsidian vault write/search in isolated temp vault
            rep_obs = client.post("/api/intelligence/obsidian/export-report", headers=hdr_a, json={"year": 2026}).json()
            assert rep_obs["ok"] is True and rep_obs["rel_path"].startswith("01-Report-Economici/") and (TMP_VAULT / rep_obs["rel_path"]).exists()
            dec_obs = client.post("/api/intelligence/decisions", headers=hdr_a, json={"title": "Rialzo listino base", "context": "Margine basso su categoria base"}).json()
            assert dec_obs["ok"] is True and (TMP_VAULT / dec_obs["obsidian_note_rel_path"]).exists()
            srch = client.get("/api/intelligence/obsidian/search?q=categoria", headers=hdr_a).json()
            assert len(srch["results"]) >= 1

            # 14. Export Excel & PDF & JSON backup (single S.r.l. Excel omits Punti Vendita / Centri Operativi sheet)
            rx = client.get("/api/analytics/export/excel?year=2026", headers=hdr_a)
            assert rx.status_code == 200 and rx.content[:2] == b"PK"
            wb_check = openpyxl.load_workbook(io.BytesIO(rx.content))
            assert "Punti Vendita" not in wb_check.sheetnames and "Centri Operativi" not in wb_check.sheetnames
            rp = client.get("/api/analytics/export/pdf?year=2026", headers=hdr_a)
            assert rp.status_code == 200 and rp.content[:4] == b"%PDF"
            rb = client.get("/api/company/backup", headers=hdr_a)
            assert rb.status_code == 200 and rb.json()["company"]["name"] == "POSELLA WORLD S.r.l."

            # 15. RBAC enforcement: staff cannot invite users or download backup
            client.post("/api/company/users", headers=hdr_a, json={"full_name": "Staff Test", "email": "staff@posellaworld.it", "password": "Password123!", "role": "staff"})
            r_staff = client.post("/api/auth/login", json={"email": "staff@posellaworld.it", "password": "Password123!"})
            hdr_staff = {"Authorization": f"Bearer {r_staff.json()['access_token']}"}
            assert client.get("/api/company/backup", headers=hdr_staff).status_code == 403

            # 16. Retail Structures (Break-Even, Pricing €10, Prima Nota Cassa, Daily VAT /1.22, Multi-sheet Excel)
            # 16a. Multi-sheet Excel Format 1: Input Dati
            wb1 = openpyxl.Workbook()
            ws1 = wb1.active
            ws1.title = "Input Dati"
            ws1.append(["Mese", "Ricavi", "Costi Variabili", "Costi Fissi", "Magazzino", "", "Note"])
            ws1.append(["Gen", 20000, 10000, 5000, 80000, "", ""])
            ws1.append(["Feb", 22000, 11000, 5000, 82000, "", "STIMA"])
            ws1.append(["TOTALI", 42000, 21000, 10000, "", "", ""])
            b1 = io.BytesIO(); wb1.save(b1)
            r_m1 = client.post("/api/documents/upload", headers=hdr_b, data={"auto_confirm": "false"}, files={"file": ("controllo_test.xlsx", b1.getvalue(), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")}).json()
            assert r_m1["extracted_count"] == 2 and r_m1["pending_review"] == 2

            # 16b. Multi-sheet Excel Format 2: Prima Nota Cassa
            wb2 = openpyxl.Workbook()
            ws2 = wb2.active; ws2.title = "Gennaio"
            ws2.append(["Data", "Incassi Contanti (€)", "Incassi Elettronici (€)", "Totale Incassi", "Pagamenti Contanti (€)"])
            ws2.append(["Giorno 1", 100, 200, 300, 0])
            ws2.append(["Giorno 2", 50, 100, 150, 300])  # progressive = 100+50-300 = -150 -> negative!
            ws2.append(["TOTALE", 150, 300, 450, 300])
            b2 = io.BytesIO(); wb2.save(b2)
            r_m2 = client.post("/api/documents/upload", headers=hdr_b, data={"auto_confirm": "true"}, files={"file": ("cassa_test.xlsx", b2.getvalue(), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")}).json()
            assert r_m2["auto_confirmed"] == 2
            dc_b = client.get("/api/analytics/daily-cash?year=2026&month=1", headers=hdr_b).json()
            assert dc_b["monthly_totals"]["total_cash_in"] == 150.0
            assert dc_b["monthly_totals"]["total_electronic_in"] == 300.0
            assert dc_b["monthly_totals"]["cash_to_deposit"] == -150.0
            assert dc_b["monthly_totals"]["negative_days_count"] >= 1

            # Negative cash register alert fired
            al_b = client.post("/api/intelligence/alerts/analyze?year=2026", headers=hdr_b).json()
            assert al_b["new_alerts"] >= 1
            alerts_b = client.get("/api/intelligence/alerts", headers=hdr_b).json()["alerts"]
            assert any("negativa" in a["title"].lower() for a in alerts_b)

            # 16c. Multi-sheet Excel Format 3: Registro IVA Giornaliero
            wb3 = openpyxl.Workbook()
            ws3 = wb3.active; ws3.title = "Gennaio"
            ws3.append(["Data", "Iponibile Vendite (€)", "IVA vendite (22%)", "Acquisti (€)", "IVA acquisti (22%)"])
            ws3.append(["Giorno 1", 1000, 220, 500, 110])
            ws3.append(["Giorno 2", 0, 0, 200, 0])  # exempt purchase preserves 0 VAT
            ws3.append(["TOTALE", 1000, 220, 700, 110])
            b3 = io.BytesIO(); wb3.save(b3)
            r_m3 = client.post("/api/documents/upload", headers=hdr_b, data={"auto_confirm": "true"}, files={"file": ("iva_test.xlsx", b3.getvalue(), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")}).json()
            assert r_m3["auto_confirmed"] == 2
            vat_b = client.get("/api/analytics/vat?year=2026&month=1", headers=hdr_b).json()
            assert vat_b["summary"]["vat_sales"] == 220.0
            assert vat_b["summary"]["vat_purchases"] == 110.0
            assert vat_b["quarterly"][0]["quarter"] == "T1"
            assert vat_b["annual_suggestion"] == "IVA complessiva da pagare"

            # 16d. Direct daily VAT gross split (/ 1.22)
            dv_split = client.post("/api/records/daily-vat", headers=hdr_b, json={"entry_date": "2026-02-01", "sales_gross_input": 1220.0, "sales_vat_rate": 22.0}).json()
            assert dv_split["sales_net"] == 1000.0 and dv_split["sales_vat"] == 220.0

            # 16e. Break-Even & Pricing €10 (on Company B with clean monthly snapshot)
            client.post("/api/records/costs", headers=hdr_b, json={"cost_type": "fixed", "category": "Affitti", "description": "Affitto mensile", "entry_date": "2026-01-01", "amount_net": 500, "vat_rate": 0})
            be_b = client.get("/api/analytics/breakeven?year=2026&target_monthly_profit=1000&sample_product_cost=10", headers=hdr_b).json()
            assert be_b["status"] == "actual"
            assert be_b["annual"]["margin_control"] in ("OK", "MARGINE BASSO")
            assert be_b["pricing"]["breakeven_price_net"] is not None
            assert be_b["pricing"]["target_price_net"] > be_b["pricing"]["breakeven_price_net"]

            # 17. AdE Auto-Connectors (Corrispettivi XML, Watch Folder, SdICoop honesty) & Email/Phone Notifications + Scheduler
            corrisp_xml = """<?xml version="1.0" encoding="UTF-8"?>
<DatiCorrispettivi xmlns="http://ivaservizi.agenziaentrate.gov.it/docs/xsd/corrispettivi/dati/v1.0">
  <Trasmissione><Progressivo>1</Progressivo></Trasmissione>
  <DataOraRilevazione>2026-07-15T20:10:00+02:00</DataOraRilevazione>
  <DatiRT>
    <Riepilogo>
      <IVA><AliquotaIVA>22.00</AliquotaIVA><Imposta>220.00</Imposta></IVA>
      <Ammontare>1000.00</Ammontare>
    </Riepilogo>
    <Totali>
      <PagatoContanti>420.00</PagatoContanti>
      <PagatoElettronico>800.00</PagatoElettronico>
    </Totali>
  </DatiRT>
</DatiCorrispettivi>""".encode("utf-8")

            # 17a. Verify sdicoop_direct never fakes connection
            r_sdi = client.put("/api/integrations/ade", headers=hdr_a, json={"channel_mode": "sdicoop_direct"})
            assert r_sdi.status_code == 200
            r_sdi_t = client.post("/api/integrations/ade/test", headers=hdr_a).json()
            assert r_sdi_t["ok"] is False
            r_sdi_g = client.get("/api/integrations/ade", headers=hdr_a).json()
            assert r_sdi_g["status"]["direct_api_connected"] is False

            # 17b. Watch folder real sync (1 FatturaPA XML + 1 Corrispettivi XML) + dedupe on 2nd sync
            watch_dir = TMP_DATA / "watch_test"
            watch_dir.mkdir(parents=True, exist_ok=True)
            (watch_dir / "fattura_auto.xml").write_bytes(make_fatturapa_xml("AUTO-1", "2026-07-15", "11122233344", "99988877766", "500.00", "110.00"))
            (watch_dir / "corrisp_auto.xml").write_bytes(corrisp_xml)
            r_wf = client.put("/api/integrations/ade", headers=hdr_a, json={
                "channel_mode": "watch_folder",
                "watch_folder_path": str(watch_dir),
                "auto_sync_enabled": True,
                "sync_interval_hours": 12,
                "delegation_registered": True,
            })
            assert r_wf.status_code == 200
            assert client.post("/api/integrations/ade/test", headers=hdr_a).json()["ok"] is True
            sync1 = client.post("/api/integrations/ade/sync", headers=hdr_a).json()
            assert sync1["ok"] is True and sync1["files_scanned"] == 2
            # FatturaPA (1) + Corrispettivi (daily_vat + daily_cash = 2) => 3 auto_confirmed items
            assert sync1["imported_count"] == 3 and sync1["duplicates_count"] == 0

            # Verify Corrispettivi populated daily VAT & daily Cash for July 2026
            vat_jul = client.get("/api/analytics/vat?year=2026&month=7", headers=hdr_a).json()
            assert any(r["entry_date"] == "2026-07-15" and r["sales_net"] == 1000.0 for r in vat_jul["daily_entries"])
            dc_jul = client.get("/api/analytics/daily-cash?year=2026&month=7", headers=hdr_a).json()
            assert dc_jul["monthly_totals"]["total_cash_in"] == 420.0
            assert dc_jul["monthly_totals"]["total_electronic_in"] == 800.0

            # Second sync deduplicates both files
            sync2 = client.post("/api/integrations/ade/sync", headers=hdr_a).json()
            assert sync2["imported_count"] == 0 and sync2["duplicates_count"] == 2

            # 17c. Email-only Notifications config (weekly/monthly, secret masking, honest skipped log, scheduler)
            rn_w = client.put("/api/integrations/notifications", headers=hdr_a, json={
                "enabled": True,
                "frequency": "weekly",
                "day_of_week": 0,
                "send_hour": 9,
                "send_minute": 15,
                "recipient_email": "titolare@posellaworld.it",
                "smtp_password": "secret-app-password",
                "include_kpi_summary": True,
            })
            assert rn_w.status_code == 200
            nc = rn_w.json()["config"]
            assert nc["recipient_email"] == "titolare@posellaworld.it"
            assert nc["next_scheduled_at"] is not None
            assert nc["has_smtp_password"] is True
            assert "smtp_password" not in nc
            assert "recipient_phone" not in nc
            assert "whatsapp_preview_url" not in nc

            # Monthly schedule check
            rn_m = client.put("/api/integrations/notifications", headers=hdr_a, json={
                "enabled": True,
                "frequency": "monthly",
                "day_of_month": 5,
                "send_hour": 8,
                "send_minute": 0,
                "recipient_email": "titolare@posellaworld.it",
            }).json()
            assert rn_m["config"]["next_scheduled_at"] is not None
            assert rn_m["config"]["has_smtp_password"] is True  # preserved when omitted

            # Send now creates honest skipped log when SMTP is not configured
            sn = client.post("/api/integrations/notifications/send-now", headers=hdr_a, json={"is_test": True}).json()
            assert len(sn["results"]) == 1
            assert sn["results"][0]["channel"] == "email" and sn["results"][0]["status"] == "skipped"
            n_logs = client.get("/api/integrations/notifications", headers=hdr_a).json()["logs"]
            assert len(n_logs) >= 1

            # Direct scheduler cycle smoke test (with future time)
            from datetime import datetime, timedelta
            from backend.database import SessionLocal
            from backend.services.scheduler import run_scheduled_cycle
            sched_stats = run_scheduled_cycle(db_factory=SessionLocal, now_utc=datetime.utcnow() + timedelta(days=40))
            assert sched_stats["alerts_scanned"] >= 1 and sched_stats["ade_synced"] >= 1 and sched_stats["notifications_sent"] >= 1

            print("ALL_17_TEST_GROUPS_PASSED_STEP")

            # 18. PWA installability + Desktop shortcuts + Clean Portable ZIP bundle
            import zipfile as _zipfile
            r_man = client.get("/manifest.webmanifest")
            assert r_man.status_code == 200 and r_man.json()["display"] == "standalone"
            r_sw = client.get("/sw.js")
            assert r_sw.status_code == 200 and "CACHE_NAME" in r_sw.text
            for icon_name in ("icon-192.png", "icon-512.png", "apple-touch-icon.png"):
                ri = client.get(f"/static/icons/{icon_name}")
                assert ri.status_code == 200 and ri.content[:4] == b"\x89PNG"

            r_mac = client.get("/api/download/shortcut/mac")
            assert r_mac.status_code == 200 and b"<plist" in r_mac.content and b"<key>URL</key>" in r_mac.content
            r_win = client.get("/api/download/shortcut/windows")
            assert r_win.status_code == 200 and b"[InternetShortcut]" in r_win.content

            r_zip = client.get("/api/download/portable-bundle")
            assert r_zip.status_code == 200 and r_zip.content[:2] == b"PK"
            with _zipfile.ZipFile(io.BytesIO(r_zip.content)) as zf:
                names = zf.namelist()
                assert any(n.endswith("backend/main.py") for n in names)
                assert any(n.endswith("frontend/index.html") for n in names)
                assert any(n.endswith("start.sh") for n in names)
                assert any(n.endswith("Installa_e_Attiva_Mac.command") for n in names)
                assert any(n.endswith("Disattiva_Mac.command") for n in names)
                assert any(n.endswith("Installa_e_Attiva_Windows.bat") for n in names)
                assert any(n.endswith("Disattiva_Windows.bat") for n in names)
                assert any(n.endswith("README.md") for n in names)
                assert any(n.endswith("frontend/vendor/chart.umd.min.js") for n in names)
                # Ensure zero private data, DBs, keys, venv, git or tests leak into the bundle
                for n in names:
                    low = n.lower()
                    assert "/data/" not in low and "/.venv/" not in low and "/tests/" not in low and "/.git/" not in low, f"Forbidden dir in zip: {n}"
                    assert not low.endswith((".db", ".key", ".enc", ".env", ".pyc")), f"Forbidden file in zip: {n}"

            print("ALL_18_TEST_GROUPS_PASSED")

            # 19. Cross-module synchronization (no double counting) & cascade deletes
            c_before = client.get("/api/analytics/costs?year=2026", headers=hdr_a).json()["summary"]["fixed_total"]
            s_before = client.get("/api/analytics/staff?year=2026", headers=hdr_a).json()["summary"]["personnel_cost"]

            # 19a. Work hours auto-sync to Fixed Costs -> Stipendi without double-counting in Staff report
            emp2 = client.post("/api/records/employees", headers=hdr_a, json={"full_name": "Marco Test", "hourly_cost_gross": 20.0}).json()
            wh2 = client.post("/api/records/work-hours", headers=hdr_a, json={"employee_id": emp2["id"], "work_date": "2026-08-10", "ordinary_hours": 10, "overtime_hours": 0}).json()
            assert wh2["total_cost"] == 200.0
            c_after_wh = client.get("/api/analytics/costs?year=2026", headers=hdr_a).json()
            s_after_wh = client.get("/api/analytics/staff?year=2026", headers=hdr_a).json()["summary"]
            assert round(c_after_wh["summary"]["fixed_total"] - c_before, 2) == 200.0
            assert round(s_after_wh["personnel_cost"] - s_before, 2) == 200.0
            assert any(e["linked_to_staff"] for e in c_after_wh["entries"])

            # 19b. Manual Stipendi cost auto-syncs into Staff report
            man_stip = client.post("/api/records/costs", headers=hdr_a, json={"cost_type": "fixed", "category": "Stipendi", "description": "Stipendio extra mensile", "entry_date": "2026-08-25", "amount_net": 500, "vat_rate": 0, "record_cash_outflow": True}).json()
            s_after_man = client.get("/api/analytics/staff?year=2026", headers=hdr_a).json()["summary"]
            assert round(s_after_man["personnel_cost"] - s_before, 2) == 700.0
            assert round(s_after_man["manual_payroll_costs"], 2) == 500.0

            # 19c. Deleting work hours cascades to linked CostEntry; deleting manual cost cascades to CashMovement
            assert client.delete(f"/api/records/work-hours/{wh2['id']}", headers=hdr_a).status_code == 200
            c_after_del_wh = client.get("/api/analytics/costs?year=2026", headers=hdr_a).json()["summary"]["fixed_total"]
            assert round(c_after_del_wh - c_before, 2) == 500.0  # only manual stipend remains

            cf_before_del_cost = client.get("/api/analytics/cashflow?year=2026", headers=hdr_a).json()["movements"]
            assert any("Stipendio extra mensile" in (m["description"] or "") for m in cf_before_del_cost)
            assert client.delete(f"/api/records/costs/{man_stip['id']}", headers=hdr_a).status_code == 200
            cf_after_del_cost = client.get("/api/analytics/cashflow?year=2026", headers=hdr_a).json()["movements"]
            assert not any("Stipendio extra mensile" in (m["description"] or "") for m in cf_after_del_cost)

            # 19d. Invoice with due date -> ScheduledPayment -> mark paid -> CashMovement -> DELETE cascades cleanly
            inv_sync = client.post("/api/records/invoices", headers=hdr_a, json={"direction": "sale", "invoice_number": "SYNC-99", "invoice_date": "2026-09-01", "due_date": "2026-09-30", "counterparty_name": "Cliente Sync", "taxable_amount": 300, "vat_rate": 22}).json()
            cf1 = client.get("/api/analytics/cashflow?year=2026", headers=hdr_a).json()
            assert any("SYNC-99" in (sp["description"] or "") for sp in cf1["scheduled_payments"])
            assert client.patch(f"/api/records/invoices/{inv_sync['id']}/payment", headers=hdr_a, json={"payment_status": "paid"}).status_code == 200
            cf2 = client.get("/api/analytics/cashflow?year=2026", headers=hdr_a).json()
            assert any("SYNC-99" in (m["description"] or "") for m in cf2["movements"])
            assert any("SYNC-99" in (sp["description"] or "") and sp["status"] == "paid" for sp in cf2["scheduled_payments"])
            assert client.delete(f"/api/records/invoices/{inv_sync['id']}", headers=hdr_a).status_code == 200
            cf3 = client.get("/api/analytics/cashflow?year=2026", headers=hdr_a).json()
            assert not any("SYNC-99" in (m["description"] or "") for m in cf3["movements"])
            assert not any("SYNC-99" in (sp["description"] or "") for sp in cf3["scheduled_payments"])

            print("ALL_19_TEST_GROUPS_PASSED")
    finally:
        shutil.rmtree(TMP_ROOT, ignore_errors=True)


if __name__ == "__main__":
    run_tests()
