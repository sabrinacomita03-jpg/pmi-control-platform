from __future__ import annotations

import json
import os
import re
from datetime import date, datetime
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import quote

from sqlalchemy.orm import Session

from ..models import AlertRecord, BusinessUnit, Company, DecisionRecord
from .accounting import compute_dashboard


def _safe_vault_dir(vault_path: Optional[str]) -> Path:
    if not vault_path:
        raise ValueError("Percorso vault Obsidian non configurato per questa azienda.")
    p = Path(vault_path).expanduser().resolve()
    if not p.exists() or not p.is_dir():
        raise ValueError(f"Il vault Obsidian non esiste o non è una cartella: {p}")
    return p


def _ensure_safe_target(vault_dir: Path, rel_path: str) -> Path:
    target = (vault_dir / rel_path).resolve()
    if os.path.commonpath([str(vault_dir), str(target)]) != str(vault_dir):
        raise ValueError("Percorso non autorizzato fuori dal vault Obsidian.")
    target.parent.mkdir(parents=True, exist_ok=True)
    return target


def _obsidian_uri(abs_path: Path) -> str:
    return f"obsidian://open?path={quote(str(abs_path))}"


def _append_log(vault_dir: Path, entry_title: str, details: str) -> None:
    log_path = _ensure_safe_target(vault_dir, "log.md")
    today = date.today().isoformat()
    block = f"\n## [{today}] {entry_title}\n- {details}\n"
    if not log_path.exists():
        log_path.write_text(f"---\ntype: log\ncreated: {today}\n---\n\n# Registro Cronologico\n{block}", encoding="utf-8")
    else:
        with log_path.open("a", encoding="utf-8") as f:
            f.write(block)


def _register_in_index(vault_dir: Path, section_header: str, link_line: str) -> None:
    idx_path = _ensure_safe_target(vault_dir, "index.md")
    if not idx_path.exists():
        idx_path.write_text(f"# Index\n\n{section_header}\n{link_line}\n", encoding="utf-8")
        return
    content = idx_path.read_text(encoding="utf-8")
    if link_line in content:
        return
    if section_header in content:
        content = content.replace(section_header, f"{section_header}\n{link_line}", 1)
    else:
        content += f"\n\n{section_header}\n{link_line}\n"
    idx_path.write_text(content, encoding="utf-8")


def _slug(text: str) -> str:
    clean = re.sub(r"[^a-zA-Z0-9]+", "-", text.lower()).strip("-")
    return clean[:60] or "nota"


def get_vault_overview(vault_path: Optional[str]) -> Dict[str, Any]:
    try:
        vdir = _safe_vault_dir(vault_path)
    except Exception as exc:
        return {"connected": False, "vault_path": vault_path, "error": str(exc), "folders": [], "notes_count": 0, "recent_notes": []}

    md_files = sorted(vdir.rglob("*.md"), key=lambda p: p.stat().st_mtime, reverse=True)
    folders = sorted(
        str(p.relative_to(vdir))
        for p in vdir.iterdir()
        if p.is_dir() and not p.name.startswith(".")
    )
    recent = [
        {
            "title": p.stem,
            "rel_path": str(p.relative_to(vdir)),
            "updated_at": datetime.fromtimestamp(p.stat().st_mtime).isoformat(timespec="seconds"),
            "obsidian_url": _obsidian_uri(p),
        }
        for p in md_files[:20]
    ]
    return {
        "connected": True,
        "vault_name": vdir.name,
        "vault_path": str(vdir),
        "folders": folders,
        "notes_count": len(md_files),
        "recent_notes": recent,
        "home_obsidian_url": _obsidian_uri(vdir / "Home.md") if (vdir / "Home.md").exists() else _obsidian_uri(vdir),
    }


def search_vault_notes(vault_path: Optional[str], query: str) -> List[Dict[str, Any]]:
    vdir = _safe_vault_dir(vault_path)
    q = query.strip().lower()
    results = []
    for p in vdir.rglob("*.md"):
        try:
            text = p.read_text(encoding="utf-8", errors="ignore")
        except Exception:
            continue
        if not q or q in p.stem.lower() or q in text.lower():
            idx = text.lower().find(q) if q else 0
            snippet = text[max(0, idx - 60) : min(len(text), idx + 180)].replace("\n", " ").strip()
            results.append({
                "title": p.stem,
                "rel_path": str(p.relative_to(vdir)),
                "snippet": snippet,
                "obsidian_url": _obsidian_uri(p),
            })
        if len(results) >= 30:
            break
    return results


def export_report_to_obsidian(
    db: Session,
    company: Company,
    year: int,
    month: Optional[int] = None,
    business_unit_id: Optional[int] = None,
) -> Dict[str, Any]:
    vdir = _safe_vault_dir(company.obsidian_vault_path)
    dash = compute_dashboard(db, company.id, year, month, business_unit_id)

    unit_name = company.name
    unit_suffix = ""
    folder = "01-Report-Economici"
    if business_unit_id:
        bu = db.query(BusinessUnit).filter(BusinessUnit.id == business_unit_id, BusinessUnit.company_id == company.id).first()
        if bu:
            unit_name = bu.name
            unit_suffix = f" ({unit_name})"

    today_str = date.today().isoformat()
    slug_part = _slug(f"{company.name} {unit_name}" if business_unit_id else company.name)
    filename = f"{today_str}_report-{slug_part}-{year}.md"
    rel_path = f"{folder}/{filename}"
    abs_path = _ensure_safe_target(vdir, rel_path)

    rows = []
    for k in dash["kpis"]:
        val_txt = "DATO MANCANTE" if k["status"] == "missing" else f"€ {k['value']:,.2f}"
        delta_txt = f"{k['delta_pct']:+.2f}%" if k["delta_pct"] is not None else "—"
        rows.append(f"| {k['label']} | {val_txt} | `{k['status'].upper()}` | {delta_txt} |")

    md = (
        f"---\n"
        f"type: report\n"
        f"company: {company.name}\n"
        f"unit: {unit_name}\n"
        f"year: {year}\n"
        f"date: {today_str}\n"
        f"tags: [report, {company.name.lower().replace(' ', '-')}, {_slug(unit_name)}]\n"
        f"---\n\n"
        f"# Report Economico — {company.name}{unit_suffix} · {year}\n\n"
        f"| Indicatore | Valore | Stato | Variazione |\n"
        f"| :--- | ---: | :---: | ---: |\n"
        + "\n".join(rows)
        + "\n\n> Generato automaticamente in modo deterministico dalla **PMI Control Platform**. "
        f"I campi `DATO MANCANTE` indicano assenza di documenti reali, mai zeri inventati.\n\n"
        f"Collegamenti: [[Home|Home {company.name}]] · [[index|Indice Master]]\n"
    )
    abs_path.write_text(md, encoding="utf-8")
    _register_in_index(vdir, "## 📊 Report Economici (`01-Report-Economici/`)", f"- [[{rel_path[:-3]}|Report {unit_name} {year} ({today_str})]]")
    _append_log(vdir, f"report | {unit_name} {year}", f"Esportato `{rel_path}` dalla piattaforma.")
    return {"ok": True, "rel_path": rel_path, "obsidian_url": _obsidian_uri(abs_path)}


def export_alerts_to_obsidian(db: Session, company: Company) -> Dict[str, Any]:
    vdir = _safe_vault_dir(company.obsidian_vault_path)
    alerts = (
        db.query(AlertRecord)
        .filter(AlertRecord.company_id == company.id, AlertRecord.is_resolved == False)
        .order_by(AlertRecord.created_at.desc())
        .all()
    )
    today_str = date.today().isoformat()
    rel_path = f"02-Analisi-e-Alert/{today_str}_alert-attivi.md"
    abs_path = _ensure_safe_target(vdir, rel_path)

    blocks = []
    for a in alerts:
        blocks.append(
            f"### [{a.severity.upper()}] {a.title}\n"
            f"- **Cosa è successo:** {a.what_happened}\n"
            f"- **Dati di supporto:** `{a.supporting_data_json}`\n"
            f"- **Perché è importante:** {a.why_important}\n"
            f"- **Conseguenza:** {a.consequence}\n"
            f"- **Azione suggerita:** {a.recommended_action}\n"
        )
    if not blocks:
        blocks.append("Nessun alert aperto al momento.")

    md = (
        f"---\ntype: alerts\ncompany: {company.name}\ndate: {today_str}\ntags: [alert, analisi]\n---\n\n"
        f"# Alert & Criticità Attive — {company.name} ({today_str})\n\n"
        + "\n---\n\n".join(blocks)
        + "\n\nCollegamenti: [[Home|Home]] · [[index|Indice]]\n"
    )
    abs_path.write_text(md, encoding="utf-8")
    _register_in_index(vdir, "## ⚠️ Analisi & Alert (`02-Analisi-e-Alert/`)", f"- [[{rel_path[:-3]}|Alert attivi ({today_str})]]")
    _append_log(vdir, "alerts | esportazione alert", f"Salvati {len(alerts)} alert attivi in `{rel_path}`.")
    return {"ok": True, "rel_path": rel_path, "obsidian_url": _obsidian_uri(abs_path), "alerts_count": len(alerts)}


def record_decision_and_sync(
    db: Session,
    company: Company,
    title: str,
    context: str,
    expected_impact: str = "",
    business_unit_id: Optional[int] = None,
    related_alert_id: Optional[int] = None,
    decision_date: Optional[date] = None,
) -> Dict[str, Any]:
    d_date = decision_date or date.today()
    dash = compute_dashboard(db, company.id, d_date.year, None, business_unit_id)
    snapshot = {k["key"]: {"value": k["value"], "status": k["status"]} for k in dash["kpis"][:8]}

    rel_path = None
    obs_url = None
    if company.obsidian_vault_path:
        try:
            vdir = _safe_vault_dir(company.obsidian_vault_path)
            rel_path = f"03-Decisioni-Aziendali/{d_date.isoformat()}_{_slug(title)}.md"
            abs_path = _ensure_safe_target(vdir, rel_path)
            md = (
                f"---\ntype: decision\ncompany: {company.name}\ndate: {d_date.isoformat()}\nstatus: active\n"
                f"tags: [decisione, strategia]\n---\n\n"
                f"# 🧭 {title}\n\n"
                f"- **Data decisione:** {d_date.isoformat()}\n"
                f"- **Contesto & Motivazione:** {context}\n"
                f"- **Impatto atteso:** {expected_impact or 'Da monitorare nei prossimi mesi.'}\n\n"
                f"## Snapshot KPI alla data della decisione\n```json\n{json.dumps(snapshot, indent=2, ensure_ascii=False)}\n```\n\n"
                f"Collegamenti: [[Home|Home]] · [[index|Indice]]\n"
            )
            abs_path.write_text(md, encoding="utf-8")
            obs_url = _obsidian_uri(abs_path)
            _register_in_index(vdir, "## 🧭 Decisioni Aziendali (`03-Decisioni-Aziendali/`)", f"- [[{rel_path[:-3]}|{title} ({d_date.isoformat()})]]")
            _append_log(vdir, f"decision | {title}", f"Registrata decisione aziendale in `{rel_path}`.")
        except Exception:
            rel_path = None

    rec = DecisionRecord(
        company_id=company.id,
        business_unit_id=business_unit_id,
        title=title,
        decision_date=d_date,
        context=context,
        expected_impact=expected_impact,
        kpi_snapshot_json=json.dumps(snapshot, ensure_ascii=False),
        related_alert_id=related_alert_id,
        obsidian_note_rel_path=rel_path,
        status="active",
    )
    db.add(rec)
    db.commit()
    db.refresh(rec)
    return {
        "ok": True,
        "id": rec.id,
        "title": rec.title,
        "decision_date": rec.decision_date.isoformat(),
        "obsidian_note_rel_path": rel_path,
        "obsidian_url": obs_url,
    }
