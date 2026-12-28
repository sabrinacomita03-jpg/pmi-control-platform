from __future__ import annotations

import json
from datetime import date
from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session

from ..database import get_db
from ..models import (
    AdeIntegrationConfig,
    AdeSyncLog,
    Company,
    ConsentRecord,
    NotificationConfig,
    NotificationLog,
)
from ..security import encrypt_secret, get_current_context, log_audit, require_role
from ..services.ade_connector import (
    VALID_CHANNEL_MODES,
    default_watch_folder,
    get_ade_integration_status,
    get_or_create_ade_config,
    sync_ade_now,
    test_ade_connection,
)
from ..services.notifications import (
    compute_next_scheduled_at,
    get_or_create_notification_config,
    send_alert_digest,
)

router = APIRouter(prefix="/api/integrations", tags=["integrations"])


class AdeConfigUpdate(BaseModel):
    channel_mode: str = "xml_import_mode"
    auto_sync_enabled: bool = False
    sync_interval_hours: int = 24
    vat_number: Optional[str] = None
    sdi_recipient_code: Optional[str] = None
    pec_address: Optional[str] = None
    pec_imap_host: Optional[str] = None
    pec_imap_port: int = 993
    pec_username: Optional[str] = None
    pec_password: Optional[str] = None
    pec_folder: str = "INBOX"
    watch_folder_path: Optional[str] = None
    provider_company_id: Optional[str] = None
    provider_api_token: Optional[str] = None
    delegation_registered: bool = False
    delegation_date: Optional[date] = None


class NotificationConfigUpdate(BaseModel):
    enabled: bool = False
    frequency: str = "weekly"  # off | weekly | monthly
    day_of_week: int = 0
    day_of_month: int = 1
    send_hour: int = 8
    send_minute: int = 30
    recipient_email: Optional[str] = None
    smtp_host: Optional[str] = None
    smtp_port: int = 587
    smtp_use_ssl: bool = False
    smtp_username: Optional[str] = None
    smtp_password: Optional[str] = None
    smtp_from_email: Optional[str] = None
    include_kpi_summary: bool = True


class SendNotificationRequest(BaseModel):
    is_test: bool = False


def _serialize_ade_config(company: Company, cfg: AdeIntegrationConfig) -> Dict[str, Any]:
    return {
        "channel_mode": cfg.channel_mode,
        "auto_sync_enabled": bool(cfg.auto_sync_enabled),
        "sync_interval_hours": int(cfg.sync_interval_hours or 24),
        "vat_number": company.vat_number or "",
        "sdi_recipient_code": cfg.sdi_recipient_code or "",
        "pec_address": cfg.pec_address or "",
        "pec_imap_host": cfg.pec_imap_host or "",
        "pec_imap_port": int(cfg.pec_imap_port or 993),
        "pec_username": cfg.pec_username or "",
        "has_pec_password": bool(cfg.pec_password_enc),
        "pec_folder": cfg.pec_folder or "INBOX",
        "watch_folder_path": cfg.watch_folder_path or default_watch_folder(company.id),
        "default_watch_folder": default_watch_folder(company.id),
        "provider_company_id": cfg.provider_company_id or "",
        "has_provider_token": bool(cfg.provider_api_token_enc),
        "delegation_registered": bool(cfg.delegation_registered),
        "delegation_date": cfg.delegation_date.isoformat() if cfg.delegation_date else None,
        "last_sync_at": cfg.last_sync_at.isoformat() if cfg.last_sync_at else None,
        "last_sync_status": cfg.last_sync_status or "never",
        "last_sync_summary": json.loads(cfg.last_sync_summary_json or "{}"),
    }


def _serialize_notif_config(cfg: NotificationConfig) -> Dict[str, Any]:
    return {
        "enabled": bool(cfg.enabled),
        "frequency": cfg.frequency or "weekly",
        "day_of_week": int(cfg.day_of_week if cfg.day_of_week is not None else 0),
        "day_of_month": int(cfg.day_of_month if cfg.day_of_month is not None else 1),
        "send_hour": int(cfg.send_hour if cfg.send_hour is not None else 8),
        "send_minute": int(cfg.send_minute if cfg.send_minute is not None else 30),
        "recipient_email": cfg.recipient_email or "",
        "smtp_host": cfg.smtp_host or "",
        "smtp_port": int(cfg.smtp_port or 587),
        "smtp_use_ssl": bool(cfg.smtp_use_ssl),
        "smtp_username": cfg.smtp_username or "",
        "has_smtp_password": bool(cfg.smtp_password_enc),
        "smtp_from_email": cfg.smtp_from_email or "",
        "include_kpi_summary": bool(cfg.include_kpi_summary),
        "last_sent_at": cfg.last_sent_at.isoformat() if cfg.last_sent_at else None,
        "next_scheduled_at": cfg.next_scheduled_at.isoformat() if cfg.next_scheduled_at else None,
    }


@router.get("/ade")
def get_ade_settings(ctx: Dict[str, Any] = Depends(get_current_context), db: Session = Depends(get_db)) -> Dict[str, Any]:
    company: Company = ctx["company"]
    cfg = get_or_create_ade_config(db, company)
    logs = (
        db.query(AdeSyncLog)
        .filter(AdeSyncLog.company_id == company.id)
        .order_by(AdeSyncLog.created_at.desc())
        .limit(20)
        .all()
    )
    return {
        "config": _serialize_ade_config(company, cfg),
        "status": get_ade_integration_status(company.vat_number or "", company.ade_status, cfg),
        "logs": [
            {
                "id": l.id,
                "channel_mode": l.channel_mode,
                "trigger_source": l.trigger_source,
                "status": l.status,
                "files_scanned": l.files_scanned,
                "imported_count": l.imported_count,
                "duplicates_count": l.duplicates_count,
                "errors": json.loads(l.errors_json or "[]"),
                "created_at": l.created_at.isoformat(),
            }
            for l in logs
        ],
    }


@router.put("/ade")
def update_ade_settings(
    body: AdeConfigUpdate,
    ctx: Dict[str, Any] = Depends(require_role("owner", "manager", "accountant")),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    if body.channel_mode not in VALID_CHANNEL_MODES:
        raise HTTPException(status_code=400, detail="Canale AdE non valido.")
    company: Company = ctx["company"]
    cfg = get_or_create_ade_config(db, company)

    prev_delegation = bool(cfg.delegation_registered)
    cfg.channel_mode = body.channel_mode
    cfg.auto_sync_enabled = bool(body.auto_sync_enabled)
    cfg.sync_interval_hours = max(1, min(168, int(body.sync_interval_hours or 24)))
    if body.vat_number is not None:
        company.vat_number = body.vat_number.strip() or None
    cfg.sdi_recipient_code = (body.sdi_recipient_code or "").strip().upper() or None
    cfg.pec_address = (body.pec_address or "").strip() or None
    cfg.pec_imap_host = (body.pec_imap_host or "").strip() or None
    cfg.pec_imap_port = max(1, min(65535, int(body.pec_imap_port or 993)))
    cfg.pec_username = (body.pec_username or "").strip() or None
    if body.pec_password is not None and body.pec_password.strip():
        cfg.pec_password_enc = encrypt_secret(body.pec_password)
    cfg.pec_folder = (body.pec_folder or "INBOX").strip() or "INBOX"
    cfg.watch_folder_path = (body.watch_folder_path or "").strip() or default_watch_folder(company.id)
    cfg.provider_company_id = (body.provider_company_id or "").strip() or None
    if body.provider_api_token is not None and body.provider_api_token.strip():
        cfg.provider_api_token_enc = encrypt_secret(body.provider_api_token)
    cfg.delegation_registered = bool(body.delegation_registered)
    cfg.delegation_date = body.delegation_date
    company.ade_status = cfg.channel_mode

    if cfg.delegation_registered and not prev_delegation:
        db.add(ConsentRecord(
            company_id=company.id,
            user_id=ctx["user"].id,
            consent_type="ade_delegation",
            granted=True,
            note=f"Delega Fatture e Corrispettivi registrata ({cfg.channel_mode}).",
        ))

    log_audit(db, company.id, ctx["user"].id, "update_ade_config", "ade_config", cfg.id, {"channel_mode": cfg.channel_mode, "auto_sync_enabled": cfg.auto_sync_enabled})
    db.commit()
    db.refresh(cfg)
    return {
        "ok": True,
        "config": _serialize_ade_config(company, cfg),
        "status": get_ade_integration_status(company.vat_number or "", company.ade_status, cfg),
    }


@router.post("/ade/test")
def test_ade(
    ctx: Dict[str, Any] = Depends(require_role("owner", "manager", "accountant")),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    company: Company = ctx["company"]
    cfg = get_or_create_ade_config(db, company)
    return test_ade_connection(company, cfg)


@router.post("/ade/sync")
def trigger_ade_sync(
    ctx: Dict[str, Any] = Depends(require_role("owner", "manager", "accountant")),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    company: Company = ctx["company"]
    cfg = get_or_create_ade_config(db, company)
    res = sync_ade_now(db, company, cfg, user_id=ctx["user"].id, trigger_source="manual")
    log_audit(db, company.id, ctx["user"].id, "ade_sync_manual", "ade_config", cfg.id, {"status": res["status"], "imported": res["imported_count"]})
    db.commit()
    return res


@router.get("/notifications")
def get_notification_settings(ctx: Dict[str, Any] = Depends(get_current_context), db: Session = Depends(get_db)) -> Dict[str, Any]:
    company: Company = ctx["company"]
    cfg = get_or_create_notification_config(db, company)
    logs = (
        db.query(NotificationLog)
        .filter(NotificationLog.company_id == company.id)
        .order_by(NotificationLog.created_at.desc())
        .limit(25)
        .all()
    )
    return {
        "config": _serialize_notif_config(cfg),
        "logs": [
            {
                "id": l.id,
                "channel": l.channel,
                "recipient": l.recipient,
                "trigger_source": l.trigger_source,
                "alerts_count": l.alerts_count,
                "status": l.status,
                "detail": l.detail,
                "created_at": l.created_at.isoformat(),
            }
            for l in logs
        ],
    }


@router.put("/notifications")
def update_notification_settings(
    body: NotificationConfigUpdate,
    ctx: Dict[str, Any] = Depends(require_role("owner", "manager")),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    company: Company = ctx["company"]
    cfg = get_or_create_notification_config(db, company)

    if body.frequency not in ("off", "weekly", "monthly"):
        raise HTTPException(status_code=400, detail="Frequenza non valida (usa off, weekly o monthly).")

    cfg.enabled = bool(body.enabled) and body.frequency != "off"
    cfg.frequency = body.frequency
    cfg.day_of_week = max(0, min(6, int(body.day_of_week)))
    cfg.day_of_month = max(1, min(28, int(body.day_of_month)))
    cfg.send_hour = max(0, min(23, int(body.send_hour)))
    cfg.send_minute = max(0, min(59, int(body.send_minute)))
    cfg.recipient_email = (body.recipient_email or "").strip() or None
    cfg.email_enabled = True
    cfg.phone_channel = "email_only"
    cfg.smtp_host = (body.smtp_host or "").strip() or None
    cfg.smtp_port = max(1, min(65535, int(body.smtp_port or 587)))
    cfg.smtp_use_ssl = bool(body.smtp_use_ssl)
    cfg.smtp_username = (body.smtp_username or "").strip() or None
    if body.smtp_password is not None and body.smtp_password.strip():
        cfg.smtp_password_enc = encrypt_secret(body.smtp_password)
    cfg.smtp_from_email = (body.smtp_from_email or "").strip() or None
    cfg.include_kpi_summary = bool(body.include_kpi_summary)
    cfg.next_scheduled_at = compute_next_scheduled_at(cfg)

    log_audit(db, company.id, ctx["user"].id, "update_notification_config", "notification_config", cfg.id, {
        "enabled": cfg.enabled,
        "frequency": cfg.frequency,
        "has_email": bool(cfg.recipient_email),
        "channel": "email_only",
    })
    db.commit()
    db.refresh(cfg)
    return {"ok": True, "config": _serialize_notif_config(cfg)}


@router.post("/notifications/send-now")
def send_notifications_now(
    body: SendNotificationRequest,
    ctx: Dict[str, Any] = Depends(require_role("owner", "manager")),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    company: Company = ctx["company"]
    cfg = get_or_create_notification_config(db, company)
    res = send_alert_digest(db, company, cfg, trigger_source="manual", is_test=body.is_test)
    log_audit(db, company.id, ctx["user"].id, "send_notification_manual", "notification_config", cfg.id, {"ok": res["ok"], "is_test": body.is_test})
    db.commit()
    return res
