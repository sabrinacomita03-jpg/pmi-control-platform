from __future__ import annotations

import email
import email.policy
import imaplib
import json
from datetime import date, datetime
from decimal import Decimal
from email.message import Message
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import httpx
from sqlalchemy.orm import Session

from ..config import DATA_DIR
from ..models import AdeIntegrationConfig, AdeSyncLog, Company, Invoice
from ..security import decrypt_secret


VALID_CHANNEL_MODES = (
    "xml_import_mode",
    "pec_imap",
    "watch_folder",
    "fatture_in_cloud_api",
    "sdicoop_direct",
)

SUPPORTED_WATCH_EXTS = (".xml", ".p7m", ".zip", ".csv", ".xlsx", ".xlsm")


def default_watch_folder(company_id: int) -> str:
    return str((DATA_DIR / "ade_inbox" / f"company_{company_id}").resolve())


def get_or_create_ade_config(db: Session, company: Company) -> AdeIntegrationConfig:
    cfg = db.query(AdeIntegrationConfig).filter(AdeIntegrationConfig.company_id == company.id).first()
    if not cfg:
        cfg = AdeIntegrationConfig(
            company_id=company.id,
            channel_mode=company.ade_status if company.ade_status in VALID_CHANNEL_MODES else "xml_import_mode",
            auto_sync_enabled=False,
            sync_interval_hours=24,
            watch_folder_path=default_watch_folder(company.id),
            pec_imap_port=993,
            pec_folder="INBOX",
        )
        db.add(cfg)
        db.commit()
        db.refresh(cfg)
    return cfg


def get_ade_integration_status(
    company_vat_number: str = "",
    ade_status: str = "xml_import_mode",
    cfg: Optional[AdeIntegrationConfig] = None,
) -> Dict[str, Any]:
    mode = cfg.channel_mode if cfg else (ade_status or "xml_import_mode")
    last_status = cfg.last_sync_status if cfg else "never"
    last_sync_at = cfg.last_sync_at.isoformat() if (cfg and cfg.last_sync_at) else None

    mode_labels = {
        "xml_import_mode": "Importazione ufficiale XML/ZIP da Fatture e Corrispettivi (Attiva)",
        "pec_imap": "PEC Aziendale IMAP (Download automatico allegati SdI — €0)",
        "watch_folder": "Cartella Sincronizzata Auto-Watch (XML / Corrispettivi / ZIP — €0)",
        "fatture_in_cloud_api": "Provider Certificato — Fatture in Cloud API v2",
        "sdicoop_direct": "Canale Diretto SdICoop (Richiede accreditamento AdE)",
    }

    has_verified_fic = bool(
        cfg
        and cfg.channel_mode == "fatture_in_cloud_api"
        and cfg.provider_company_id
        and cfg.provider_api_token_enc
        and cfg.last_sync_status in ("ok", "partial")
    )
    has_verified_pec = bool(
        cfg
        and cfg.channel_mode == "pec_imap"
        and cfg.pec_imap_host
        and cfg.pec_username
        and cfg.pec_password_enc
        and cfg.last_sync_status in ("ok", "partial")
    )
    direct_api_connected = bool(has_verified_fic or has_verified_pec)

    return {
        "direct_api_connected": direct_api_connected,
        "mode": mode,
        "channel_mode": mode,
        "mode_label": mode_labels.get(mode, mode_labels["xml_import_mode"]),
        "auto_sync_enabled": bool(cfg.auto_sync_enabled) if cfg else False,
        "sync_interval_hours": int(cfg.sync_interval_hours) if cfg else 24,
        "last_sync_at": last_sync_at,
        "last_sync_status": last_status,
        "honest_notice": (
            "Il collegamento diretto nativo al Sistema di Interscambio (SdI / Agenzia delle Entrate) "
            "non viene mai simulato: richiede accreditamento formale SdICoop con certificati X.509 oppure "
            "un provider/intermediario certificato. Puoi però automatizzare subito lo scarico reale a €0 "
            "collegando la tua PEC aziendale (IMAP) o una Cartella Sincronizzata, oppure collegare API REST "
            "di un provider certificato (es. Fatture in Cloud)."
        ),
        "prerequisites_for_direct_api": [
            "Partita IVA aziendale configurata correttamente" + (" (OK)" if company_vat_number else " (mancante)"),
            "Credenziali aziendali SPID/CIE/CNS o Entratel/Fisconline del legale rappresentante",
            "Accreditamento canale SdICoop (certificati X.509) oppure delega a provider/intermediario certificato (es. Fatture in Cloud)",
            "Delega formale ai servizi di consultazione fatture elettroniche e corrispettivi",
            "Consenso GDPR e registrazione delega nel registro interno dei consensi",
        ],
        "active_alternatives": [
            "PEC Aziendale IMAP (€0): estrae automaticamente fatture XML/P7M ricevute dal SdI anche dentro postacert.eml",
            "Cartella Auto-Watch (€0): importa in automatico ogni XML FatturaPA, DatiCorrispettivi RT, ZIP, CSV o XLSX copiato nella cartella",
            "API REST Provider Certificato (Fatture in Cloud v2): scarico diretto fatture emesse e ricevute con tuo token",
            "Upload manuale diretto XML FatturaPA, DatiCorrispettivi, .xml.p7m e .zip da Fatture e Corrispettivi",
        ],
        "official_portal_url": "https://ivaservizi.agenziaentrate.gov.it/portale/",
    }


def _iter_watch_files(folder: Path, max_files: int = 200) -> List[Path]:
    found: List[Path] = []
    if not folder.exists() or not folder.is_dir():
        return found
    for entry in sorted(folder.iterdir()):
        if entry.name.startswith("."):
            continue
        if entry.is_file() and entry.name.lower().endswith(SUPPORTED_WATCH_EXTS):
            found.append(entry)
        elif entry.is_dir():
            for sub in sorted(entry.iterdir()):
                if sub.name.startswith("."):
                    continue
                if sub.is_file() and sub.name.lower().endswith(SUPPORTED_WATCH_EXTS):
                    found.append(sub)
                if len(found) >= max_files:
                    return found
        if len(found) >= max_files:
            return found
    return found


def _extract_attachments_recursive(msg: Message, depth: int = 0) -> List[Tuple[str, bytes]]:
    if depth > 3:
        return []
    out: List[Tuple[str, bytes]] = []
    if msg.is_multipart():
        for part in msg.walk():
            if part is msg:
                continue
            ctype = (part.get_content_type() or "").lower()
            fname = part.get_filename() or ""
            fname_low = fname.lower()
            if ctype == "message/rfc822" or fname_low.endswith(".eml"):
                payload = part.get_payload(decode=True)
                if payload:
                    try:
                        inner = email.message_from_bytes(payload, policy=email.policy.default)
                        out.extend(_extract_attachments_recursive(inner, depth + 1))
                    except Exception:
                        pass
                elif isinstance(part.get_payload(), list):
                    for sub in part.get_payload():
                        if isinstance(sub, Message):
                            out.extend(_extract_attachments_recursive(sub, depth + 1))
            elif fname_low.endswith((".xml", ".xml.p7m", ".zip")):
                payload = part.get_payload(decode=True)
                if payload:
                    out.append((fname, payload))
    else:
        fname = msg.get_filename() or ""
        if fname.lower().endswith((".xml", ".xml.p7m", ".zip")):
            payload = msg.get_payload(decode=True)
            if payload:
                out.append((fname, payload))
    return out


def _is_inside_data_dir(path: Path) -> bool:
    try:
        path.resolve().relative_to(DATA_DIR.resolve())
        return True
    except ValueError:
        return False


def test_ade_connection(company: Company, cfg: AdeIntegrationConfig) -> Dict[str, Any]:
    from .ingestion import ingest_document

    mode = cfg.channel_mode or "xml_import_mode"

    if mode == "xml_import_mode":
        return {
            "ok": True,
            "channel_mode": mode,
            "message": "Importazione manuale XML/ZIP FatturaPA e DatiCorrispettivi attiva e pronta.",
        }

    if mode == "sdicoop_direct":
        return {
            "ok": False,
            "channel_mode": mode,
            "message": (
                "Canale diretto SdICoop non accreditato: servono certificati X.509 ufficiali rilasciati "
                "dall'Agenzia delle Entrate e censimento dell'endpoint HTTPS. Nessuna connessione simulata. "
                "In alternativa usa PEC Aziendale (IMAP), Cartella Auto-Watch o API Fatture in Cloud."
            ),
        }

    if mode == "watch_folder":
        raw_path = (cfg.watch_folder_path or default_watch_folder(company.id)).strip()
        folder = Path(raw_path).expanduser()
        if _is_inside_data_dir(folder):
            folder.mkdir(parents=True, exist_ok=True)
        if not folder.exists() or not folder.is_dir():
            return {
                "ok": False,
                "channel_mode": mode,
                "message": f"Cartella non trovata o non accessibile: {folder}",
            }
        files = _iter_watch_files(folder)
        return {
            "ok": True,
            "channel_mode": mode,
            "message": f"Cartella leggibile ({folder}). File compatibili trovati: {len(files)}.",
            "files_found": len(files),
        }

    if mode == "pec_imap":
        host = (cfg.pec_imap_host or "").strip()
        user = (cfg.pec_username or cfg.pec_address or "").strip()
        pwd = decrypt_secret(cfg.pec_password_enc)
        port = int(cfg.pec_imap_port or 993)
        folder = (cfg.pec_folder or "INBOX").strip() or "INBOX"
        if not host or not user or not pwd:
            return {
                "ok": False,
                "channel_mode": mode,
                "message": "Inserisci server IMAP, username PEC e password prima di testare la connessione.",
            }
        imap = None
        try:
            imap = imaplib.IMAP4_SSL(host, port, timeout=12)
            imap.login(user, pwd)
            status, data = imap.select(folder, readonly=True)
            if status != "OK":
                return {"ok": False, "channel_mode": mode, "message": f"Cartella IMAP '{folder}' non accessibile."}
            msg_count = int((data[0] or b"0").decode("ascii", errors="ignore") or 0)
            return {
                "ok": True,
                "channel_mode": mode,
                "message": f"Connessione PEC IMAP riuscita su {host}:{port} — {msg_count} messaggi in '{folder}'.",
                "messages_count": msg_count,
            }
        except Exception as exc:
            return {"ok": False, "channel_mode": mode, "message": f"Errore connessione PEC IMAP: {exc}"}
        finally:
            if imap is not None:
                try:
                    imap.logout()
                except Exception:
                    pass

    if mode == "fatture_in_cloud_api":
        cid = (cfg.provider_company_id or "").strip()
        token = decrypt_secret(cfg.provider_api_token_enc)
        if not cid or not token:
            return {
                "ok": False,
                "channel_mode": mode,
                "message": "Inserisci Company ID e Access Token Fatture in Cloud v2 prima di testare.",
            }
        try:
            resp = httpx.get(
                f"https://api-v2.fattureincloud.it/c/{cid}/company/info",
                headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
                timeout=12.0,
            )
            if resp.status_code == 200:
                data = resp.json().get("data", {})
                return {
                    "ok": True,
                    "channel_mode": mode,
                    "message": f"Connessione Fatture in Cloud riuscita: {data.get('name', 'Azienda collegata')}.",
                }
            return {
                "ok": False,
                "channel_mode": mode,
                "message": f"Fatture in Cloud ha risposto HTTP {resp.status_code}: {resp.text[:220]}",
            }
        except Exception as exc:
            return {"ok": False, "channel_mode": mode, "message": f"Errore chiamata Fatture in Cloud API: {exc}"}

    return {"ok": False, "channel_mode": mode, "message": f"Canale non riconosciuto: {mode}"}


def _record_sync_log(
    db: Session,
    company: Company,
    cfg: AdeIntegrationConfig,
    trigger_source: str,
    status: str,
    files_scanned: int,
    imported_count: int,
    duplicates_count: int,
    errors: List[str],
    message: str,
) -> Dict[str, Any]:
    now = datetime.utcnow()
    summary = {
        "message": message,
        "files_scanned": files_scanned,
        "imported_count": imported_count,
        "duplicates_count": duplicates_count,
        "errors_count": len(errors),
    }
    log_row = AdeSyncLog(
        company_id=company.id,
        channel_mode=cfg.channel_mode,
        trigger_source=trigger_source,
        status=status,
        files_scanned=files_scanned,
        imported_count=imported_count,
        duplicates_count=duplicates_count,
        errors_json=json.dumps(errors[:30], ensure_ascii=False),
        created_at=now,
    )
    db.add(log_row)
    cfg.last_sync_at = now
    cfg.last_sync_status = status
    cfg.last_sync_summary_json = json.dumps(summary, ensure_ascii=False)
    company.ade_status = cfg.channel_mode
    db.commit()
    return {
        "ok": status in ("ok", "partial"),
        "status": status,
        "channel_mode": cfg.channel_mode,
        "trigger_source": trigger_source,
        "files_scanned": files_scanned,
        "imported_count": imported_count,
        "duplicates_count": duplicates_count,
        "errors": errors[:20],
        "message": message,
        "synced_at": now.isoformat(),
    }


def _import_fic_document(db: Session, company: Company, direction: str, item: Dict[str, Any]) -> str:
    inv_num = str(item.get("number") or item.get("invoice_number") or item.get("id") or "").strip()
    inv_date_s = parse_italian_date(item.get("date")) or date.today().isoformat()
    inv_date = date.fromisoformat(inv_date_s)
    entity = item.get("entity") or {}
    cp_name = str(entity.get("name") or item.get("description") or ("Cliente" if direction == "sale" else "Fornitore")).strip()
    cp_vat = str(entity.get("vat_number") or "").strip() or None

    existing = (
        db.query(Invoice)
        .filter(
            Invoice.company_id == company.id,
            Invoice.direction == direction,
            Invoice.invoice_number == inv_num,
            Invoice.invoice_date == inv_date,
        )
        .first()
    )
    if existing:
        return "duplicate"

    from .accounting import D, r2
    from .ingestion import parse_italian_date

    taxable = r2(D(item.get("amount_net") or 0))
    vat = r2(D(item.get("amount_vat") or 0))
    gross = r2(D(item.get("amount_gross") or (taxable + vat)))
    rate = r2((vat / taxable * Decimal("100"))) if taxable > 0 else Decimal("22.00")

    inv = Invoice(
        company_id=company.id,
        business_unit_id=None,
        direction=direction,
        invoice_number=inv_num,
        invoice_date=inv_date,
        counterparty_name=cp_name,
        counterparty_vat=cp_vat,
        taxable_amount=taxable,
        vat_rate=rate,
        vat_amount=vat,
        total_amount=gross,
        payment_status="unpaid",
        paid_amount=Decimal("0.00"),
        data_quality="actual",
        notes="Sincronizzato da Fatture in Cloud API v2",
    )
    db.add(inv)
    db.flush()
    return "imported"


def sync_ade_now(
    db: Session,
    company: Company,
    cfg: AdeIntegrationConfig,
    user_id: Optional[int] = None,
    trigger_source: str = "manual",
) -> Dict[str, Any]:
    from .ingestion import ingest_document

    mode = cfg.channel_mode or "xml_import_mode"

    if mode in ("xml_import_mode", "sdicoop_direct"):
        msg = (
            "Nessuna sincronizzazione automatica eseguita: seleziona un canale automatico reale "
            "(PEC Aziendale IMAP, Cartella Auto-Watch o Fatture in Cloud API v2) oppure carica "
            "manualmente i file XML/ZIP da Documenti & Onboarding."
        )
        return _record_sync_log(db, company, cfg, trigger_source, "error" if mode == "sdicoop_direct" else "ok", 0, 0, 0, [] if mode == "xml_import_mode" else [msg], msg)

    files_scanned = 0
    imported_count = 0
    duplicates_count = 0
    errors: List[str] = []

    if mode == "watch_folder":
        raw_path = (cfg.watch_folder_path or default_watch_folder(company.id)).strip()
        folder = Path(raw_path).expanduser()
        if _is_inside_data_dir(folder):
            folder.mkdir(parents=True, exist_ok=True)
        if not folder.exists() or not folder.is_dir():
            msg = f"Cartella Auto-Watch non trovata: {folder}"
            return _record_sync_log(db, company, cfg, trigger_source, "error", 0, 0, 0, [msg], msg)

        files = _iter_watch_files(folder, max_files=200)
        for fp in files:
            files_scanned += 1
            try:
                raw_bytes = fp.read_bytes()
                res = ingest_document(
                    db=db,
                    company=company,
                    user_id=user_id,
                    filename=fp.name,
                    raw_bytes=raw_bytes,
                    business_unit_id=None,
                    auto_confirm_high_confidence=True,
                )
                if res.get("duplicate_file"):
                    duplicates_count += 1
                else:
                    imported_count += int(res.get("auto_confirmed", 0))
                    duplicates_count += int(res.get("duplicates", 0))
            except Exception as exc:
                errors.append(f"{fp.name}: {exc}")

        status = "ok" if not errors else ("partial" if imported_count > 0 or duplicates_count > 0 else "error")
        msg = f"Scansionati {files_scanned} file nella cartella: {imported_count} importati, {duplicates_count} duplicati."
        return _record_sync_log(db, company, cfg, trigger_source, status, files_scanned, imported_count, duplicates_count, errors, msg)

    if mode == "pec_imap":
        host = (cfg.pec_imap_host or "").strip()
        user = (cfg.pec_username or cfg.pec_address or "").strip()
        pwd = decrypt_secret(cfg.pec_password_enc)
        port = int(cfg.pec_imap_port or 993)
        folder = (cfg.pec_folder or "INBOX").strip() or "INBOX"
        if not host or not user or not pwd:
            msg = "Configurazione PEC IMAP incompleta (host, username e password richiesti)."
            return _record_sync_log(db, company, cfg, trigger_source, "error", 0, 0, 0, [msg], msg)

        imap = None
        try:
            imap = imaplib.IMAP4_SSL(host, port, timeout=15)
            imap.login(user, pwd)
            st, _ = imap.select(folder, readonly=True)
            if st != "OK":
                msg = f"Impossibile aprire la cartella IMAP '{folder}'."
                return _record_sync_log(db, company, cfg, trigger_source, "error", 0, 0, 0, [msg], msg)

            st_s, data_s = imap.search(None, "ALL")
            msg_ids = (data_s[0] or b"").split() if st_s == "OK" else []
            recent_ids = msg_ids[-150:]

            for mid in recent_ids:
                try:
                    st_f, msg_data = imap.fetch(mid, "(RFC822)")
                    if st_f != "OK" or not msg_data:
                        continue
                    raw_email = None
                    for part in msg_data:
                        if isinstance(part, tuple) and isinstance(part[1], (bytes, bytearray)):
                            raw_email = bytes(part[1])
                            break
                    if not raw_email:
                        continue
                    parsed_msg = email.message_from_bytes(raw_email, policy=email.policy.default)
                    attachments = _extract_attachments_recursive(parsed_msg)
                    for fname, payload in attachments:
                        files_scanned += 1
                        res = ingest_document(
                            db=db,
                            company=company,
                            user_id=user_id,
                            filename=fname,
                            raw_bytes=payload,
                            business_unit_id=None,
                            auto_confirm_high_confidence=True,
                        )
                        if res.get("duplicate_file"):
                            duplicates_count += 1
                        else:
                            imported_count += int(res.get("auto_confirmed", 0))
                            duplicates_count += int(res.get("duplicates", 0))
                except Exception as exc:
                    errors.append(f"Email {mid!r}: {exc}")
        except Exception as exc:
            errors.append(f"Errore PEC IMAP: {exc}")
            msg = f"Sincronizzazione PEC IMAP fallita: {exc}"
            return _record_sync_log(db, company, cfg, trigger_source, "error", files_scanned, imported_count, duplicates_count, errors, msg)
        finally:
            if imap is not None:
                try:
                    imap.logout()
                except Exception:
                    pass

        status = "ok" if not errors else ("partial" if imported_count > 0 or duplicates_count > 0 else "error")
        msg = f"Analizzati {files_scanned} allegati PEC/SdI: {imported_count} importati, {duplicates_count} duplicati."
        return _record_sync_log(db, company, cfg, trigger_source, status, files_scanned, imported_count, duplicates_count, errors, msg)

    if mode == "fatture_in_cloud_api":
        cid = (cfg.provider_company_id or "").strip()
        token = decrypt_secret(cfg.provider_api_token_enc)
        if not cid or not token:
            msg = "Configurazione Fatture in Cloud incompleta (Company ID e Access Token richiesti)."
            return _record_sync_log(db, company, cfg, trigger_source, "error", 0, 0, 0, [msg], msg)

        headers = {"Authorization": f"Bearer {token}", "Accept": "application/json"}
        cur_year = date.today().year
        endpoints = [
            ("sale", f"https://api-v2.fattureincloud.it/c/{cid}/issued_documents", {"type": "invoice", "q": f"date >= '{cur_year}-01-01'", "per_page": 100}),
            ("purchase", f"https://api-v2.fattureincloud.it/c/{cid}/received_documents", {"type": "expense", "q": f"date >= '{cur_year}-01-01'", "per_page": 100}),
        ]
        try:
            for direction, url, params in endpoints:
                resp = httpx.get(url, headers=headers, params=params, timeout=15.0)
                if resp.status_code != 200:
                    errors.append(f"{direction} HTTP {resp.status_code}: {resp.text[:180]}")
                    continue
                rows = resp.json().get("data") or []
                for item in rows:
                    files_scanned += 1
                    res_kind = _import_fic_document(db, company, direction, item)
                    if res_kind == "imported":
                        imported_count += 1
                    else:
                        duplicates_count += 1
            db.commit()
        except Exception as exc:
            errors.append(str(exc))

        status = "ok" if not errors else ("partial" if imported_count > 0 or duplicates_count > 0 else "error")
        msg = f"Fatture in Cloud: controllati {files_scanned} documenti, {imported_count} nuovi importati, {duplicates_count} già presenti."
        return _record_sync_log(db, company, cfg, trigger_source, status, files_scanned, imported_count, duplicates_count, errors, msg)

    return _record_sync_log(db, company, cfg, trigger_source, "error", 0, 0, 0, [f"Modalità sconosciuta: {mode}"], f"Modalità sconosciuta: {mode}")


def build_vat_deadlines(year: int, vat_regime: str = "quarterly") -> List[Dict[str, Any]]:
    today = date.today()
    deadlines: List[Dict[str, Any]] = []

    if vat_regime == "monthly":
        month_names = [
            "Gennaio", "Febbraio", "Marzo", "Aprile", "Maggio", "Giugno",
            "Luglio", "Agosto", "Settembre", "Ottobre", "Novembre", "Dicembre",
        ]
        for m in range(1, 13):
            due_year = year if m < 12 else year + 1
            due_month = m + 1 if m < 12 else 1
            due_day = 20 if (due_month == 8) else 16
            due = date(due_year, due_month, due_day)
            deadlines.append({
                "code": f"IVA_M{m:02d}_{year}",
                "title": f"Liquidazione IVA {month_names[m - 1]} {year}",
                "due_date": due.isoformat(),
                "category": "Liquidazione IVA mensile",
                "status": "past" if due < today else "upcoming",
                "note": "Versamento F24 telematico se saldo a debito > €25,82.",
            })
    else:
        quarters = [
            ("Q1", f"{year}-05-16", f"Liquidazione IVA 1° Trimestre {year}"),
            ("Q2", f"{year}-08-20", f"Liquidazione IVA 2° Trimestre {year}"),
            ("Q3", f"{year}-11-16", f"Liquidazione IVA 3° Trimestre {year}"),
            ("Q4", f"{year + 1}-03-16", f"Saldo IVA Annuale / 4° Trimestre {year}"),
        ]
        for q, d_iso, title in quarters:
            due = date.fromisoformat(d_iso)
            deadlines.append({
                "code": f"IVA_{q}_{year}",
                "title": title,
                "due_date": d_iso,
                "category": "Liquidazione IVA trimestrale",
                "status": "past" if due < today else "upcoming",
                "note": "Regime trimestrale (maggiorazione interessi 1% sui versamenti infra-annuali ove dovuta).",
            })

    lipe_dates = [
        ("LIPE_Q1", f"{year}-05-31", f"Comunicazione LIPE 1° Trimestre {year}"),
        ("LIPE_Q2", f"{year}-09-16", f"Comunicazione LIPE 2° Trimestre {year}"),
        ("LIPE_Q3", f"{year}-11-30", f"Comunicazione LIPE 3° Trimestre {year}"),
        ("LIPE_Q4", f"{year + 1}-02-28", f"Comunicazione LIPE 4° Trimestre {year}"),
        ("ACCONTO_IVA", f"{year}-12-27", f"Acconto IVA {year}"),
    ]
    for code, d_iso, title in lipe_dates:
        due = date.fromisoformat(d_iso)
        deadlines.append({
            "code": f"{code}_{year}",
            "title": title,
            "due_date": d_iso,
            "category": "Adempimento fiscale",
            "status": "past" if due < today else "upcoming",
            "note": "Verificare sempre il calendario definitivo con il proprio commercialista (eventuali proroghe festive).",
        })

    deadlines.sort(key=lambda x: x["due_date"])
    return deadlines
