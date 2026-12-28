from __future__ import annotations

import calendar
import html
import smtplib
from datetime import date, datetime, timedelta
from email.message import EmailMessage
from typing import Any, Dict, List, Optional

from sqlalchemy.orm import Session

from ..models import AlertRecord, Company, NotificationConfig, NotificationLog
from ..security import decrypt_secret
from .accounting import compute_dashboard
from .ai_alerts import run_alert_analysis


def get_or_create_notification_config(db: Session, company: Company) -> NotificationConfig:
    cfg = db.query(NotificationConfig).filter(NotificationConfig.company_id == company.id).first()
    if not cfg:
        cfg = NotificationConfig(
            company_id=company.id,
            enabled=False,
            frequency="weekly",
            day_of_week=0,
            day_of_month=1,
            send_hour=8,
            send_minute=30,
            email_enabled=True,
            smtp_port=587,
            smtp_use_ssl=False,
            phone_channel="email_only",
            include_kpi_summary=True,
        )
        db.add(cfg)
        db.commit()
        db.refresh(cfg)
    return cfg


def compute_next_scheduled_at(cfg: NotificationConfig, now_utc: Optional[datetime] = None) -> Optional[datetime]:
    if not cfg.enabled or cfg.frequency not in ("weekly", "monthly"):
        return None

    base = now_utc or datetime.utcnow()
    hour = max(0, min(23, int(cfg.send_hour if cfg.send_hour is not None else 8)))
    minute = max(0, min(59, int(cfg.send_minute if cfg.send_minute is not None else 30)))

    if cfg.frequency == "weekly":
        target_dow = max(0, min(6, int(cfg.day_of_week if cfg.day_of_week is not None else 0)))
        days_ahead = (target_dow - base.weekday()) % 7
        candidate = base.replace(hour=hour, minute=minute, second=0, microsecond=0) + timedelta(days=days_ahead)
        if candidate <= base:
            candidate += timedelta(days=7)
        return candidate

    dom = max(1, min(28, int(cfg.day_of_month if cfg.day_of_month is not None else 1)))
    last_day = calendar.monthrange(base.year, base.month)[1]
    candidate = base.replace(day=min(dom, last_day), hour=hour, minute=minute, second=0, microsecond=0)
    if candidate <= base:
        if base.month == 12:
            ny, nm = base.year + 1, 1
        else:
            ny, nm = base.year, base.month + 1
        last_next = calendar.monthrange(ny, nm)[1]
        candidate = datetime(ny, nm, min(dom, last_next), hour, minute, 0, 0)
    return candidate


def _fmt_eur(val: Optional[float]) -> str:
    if val is None:
        return "Dato mancante"
    return f"€ {val:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")


def build_alert_digest(
    db: Session,
    company: Company,
    year: Optional[int] = None,
    include_kpi_summary: bool = True,
    is_test: bool = False,
) -> Dict[str, Any]:
    yr = year or date.today().year
    run_alert_analysis(db, company, yr)
    alerts = (
        db.query(AlertRecord)
        .filter(AlertRecord.company_id == company.id, AlertRecord.is_resolved == False)
        .order_by(AlertRecord.created_at.desc())
        .all()
    )

    prefix = "[PROVA] " if is_test else ""
    subject = f"{prefix}Report Alert {company.name} ({yr}) — {len(alerts)} segnalazioni aperte"

    lines: List[str] = [
        f"{company.name} — Riepilogo Alert ({date.today().isoformat()})",
        f"Alert attivi: {len(alerts)}",
        "",
    ]

    kpi_html_rows = ""
    if include_kpi_summary:
        dash = compute_dashboard(db, company.id, yr, None, None)
        pick_keys = ("revenue_year", "vat_balance", "operating_margin", "liquidity_available")
        selected = [k for k in dash["kpis"] if k["key"] in pick_keys]
        lines.append("KPI principali:")
        for k in selected:
            v_txt = "Dato mancante" if k["status"] == "missing" else _fmt_eur(k["value"])
            lines.append(f"- {k['label']}: {v_txt}")
            kpi_html_rows += (
                f"<tr><td style='padding:6px 10px;border-bottom:1px solid #E2E8F0'>{html.escape(k['label'])}</td>"
                f"<td style='padding:6px 10px;border-bottom:1px solid #E2E8F0;text-align:right'><strong>{html.escape(v_txt)}</strong></td></tr>"
            )
        lines.append("")

    alert_html_items = ""
    if alerts:
        lines.append("Dettaglio alert:")
        for a in alerts[:12]:
            lines.append(f"[{a.severity.upper()}] {a.title}")
            lines.append(f"  • Cosa è successo: {a.what_happened}")
            lines.append(f"  • Azione suggerita: {a.recommended_action}")
            color = "#DC2626" if a.severity == "critical" else ("#D97706" if a.severity == "warning" else "#2563EB")
            alert_html_items += (
                f"<div style='border-left:4px solid {color};padding:8px 12px;margin:8px 0;background:#F8FAFC;border-radius:6px'>"
                f"<strong style='color:{color}'>[{html.escape(a.severity.upper())}]</strong> <strong>{html.escape(a.title)}</strong><br>"
                f"<span style='font-size:13px;color:#334155'>{html.escape(a.what_happened)}</span><br>"
                f"<span style='font-size:12px;color:#0F172A'><em>Azione:</em> {html.escape(a.recommended_action)}</span></div>"
            )
    else:
        lines.append("Nessun alert critico aperto al momento.")
        alert_html_items = "<p style='color:#475569'>Nessun alert aperto al momento.</p>"

    text_body = "\n".join(lines)
    html_body = (
        "<div style='font-family:system-ui,-apple-system,sans-serif;max-width:640px;color:#0F172A'>"
        f"<h2 style='margin-bottom:4px'>{html.escape(subject)}</h2>"
        f"<p style='color:#64748B;font-size:13px;margin-top:0'>Generato da PMI Control Platform il {date.today().isoformat()} · Dati deterministici reali</p>"
        + (f"<table style='width:100%;border-collapse:collapse;margin:14px 0;font-size:13px'>{kpi_html_rows}</table>" if kpi_html_rows else "")
        + "<h3 style='margin-top:18px;margin-bottom:8px'>Alert e Suggerimenti</h3>"
        + alert_html_items
        + "</div>"
    )

    return {
        "subject": subject,
        "text_body": text_body,
        "html_body": html_body,
        "alerts_count": len(alerts),
    }


def _log_notif(
    db: Session,
    company_id: int,
    recipient: Optional[str],
    trigger_source: str,
    alerts_count: int,
    status: str,
    detail: str,
) -> Dict[str, Any]:
    row = NotificationLog(
        company_id=company_id,
        channel="email",
        recipient=recipient or "",
        trigger_source=trigger_source,
        alerts_count=alerts_count,
        status=status,
        detail=detail[:500],
    )
    db.add(row)
    return {
        "channel": "email",
        "recipient": recipient,
        "status": status,
        "detail": detail,
    }


def send_alert_digest(
    db: Session,
    company: Company,
    cfg: NotificationConfig,
    trigger_source: str = "manual",
    is_test: bool = False,
) -> Dict[str, Any]:
    digest = build_alert_digest(
        db=db,
        company=company,
        year=date.today().year,
        include_kpi_summary=bool(cfg.include_kpi_summary),
        is_test=is_test,
    )
    results: List[Dict[str, Any]] = []
    recipient = (cfg.recipient_email or "").strip()

    if not recipient:
        results.append(_log_notif(
            db, company.id, "", trigger_source, digest["alerts_count"],
            "skipped", "Inserisci l'email destinatario prima di inviare.",
        ))
    else:
        smtp_host = (cfg.smtp_host or "").strip()
        smtp_user = (cfg.smtp_username or "").strip()
        smtp_pwd = decrypt_secret(cfg.smtp_password_enc)
        smtp_port = int(cfg.smtp_port or 587)
        from_addr = (cfg.smtp_from_email or smtp_user or "").strip()

        if not smtp_host or not smtp_user or not smtp_pwd:
            results.append(_log_notif(
                db, company.id, recipient, trigger_source, digest["alerts_count"],
                "skipped", "SMTP non configurato: scegli un provider (Gmail, Aruba, PEC, Outlook) e inserisci username e password/app-password per inviare email reali.",
            ))
        else:
            try:
                msg = EmailMessage()
                msg["Subject"] = digest["subject"]
                msg["From"] = from_addr
                msg["To"] = recipient
                msg.set_content(digest["text_body"])
                msg.add_alternative(digest["html_body"], subtype="html")

                if cfg.smtp_use_ssl or smtp_port == 465:
                    with smtplib.SMTP_SSL(smtp_host, smtp_port, timeout=15) as server:
                        server.login(smtp_user, smtp_pwd)
                        server.send_message(msg)
                else:
                    with smtplib.SMTP(smtp_host, smtp_port, timeout=15) as server:
                        server.ehlo()
                        server.starttls()
                        server.ehlo()
                        server.login(smtp_user, smtp_pwd)
                        server.send_message(msg)
                results.append(_log_notif(
                    db, company.id, recipient, trigger_source, digest["alerts_count"],
                    "sent", f"Email inviata realmente via {smtp_host}:{smtp_port}.",
                ))
            except Exception as exc:
                results.append(_log_notif(
                    db, company.id, recipient, trigger_source, digest["alerts_count"],
                    "failed", f"Errore invio SMTP: {exc}",
                ))

    any_sent = any(r["status"] == "sent" for r in results)
    if any_sent or trigger_source == "scheduler":
        cfg.last_sent_at = datetime.utcnow()
        cfg.next_scheduled_at = compute_next_scheduled_at(cfg, cfg.last_sent_at)
    db.commit()

    return {
        "ok": any_sent,
        "trigger_source": trigger_source,
        "alerts_count": digest["alerts_count"],
        "results": results,
        "next_scheduled_at": cfg.next_scheduled_at.isoformat() if cfg.next_scheduled_at else None,
    }
