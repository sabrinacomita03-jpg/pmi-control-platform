from __future__ import annotations

import asyncio
import logging
import os
from datetime import date, datetime, timedelta
from typing import Callable, Dict, Optional

from sqlalchemy import func
from sqlalchemy.orm import Session

from ..database import SessionLocal
from ..models import AdeIntegrationConfig, Company, ExternalIndicator, NotificationConfig
from .ade_connector import sync_ade_now
from .ai_alerts import refresh_external_indicators, run_alert_analysis
from .notifications import compute_next_scheduled_at, send_alert_digest

logger = logging.getLogger(__name__)

_scheduler_task: Optional[asyncio.Task] = None
_last_alert_scan: Dict[int, datetime] = {}
_last_macro_refresh: Optional[datetime] = None


def run_scheduled_cycle(db_factory: Callable[[], Session] = SessionLocal, now_utc: Optional[datetime] = None) -> Dict[str, int]:
    global _last_macro_refresh
    now = now_utc or datetime.utcnow()
    cur_year = now.year if now_utc is None else date.today().year
    stats = {"alerts_scanned": 0, "macro_refreshed": 0, "ade_synced": 0, "notifications_sent": 0, "errors": 0}
    db = db_factory()
    try:
        # 1. Ricerca automatica Alert AI per ogni azienda (subito al primo avvio, poi ogni 6 ore)
        companies = db.query(Company).all()
        for company in companies:
            try:
                prev_scan = _last_alert_scan.get(company.id)
                if prev_scan is None or now >= prev_scan + timedelta(hours=6):
                    run_alert_analysis(db, company, cur_year)
                    _last_alert_scan[company.id] = now
                    stats["alerts_scanned"] += 1
            except Exception as exc:
                stats["errors"] += 1
                logger.exception("Errore scansione automatica alert per company_id=%s: %s", company.id, exc)

        # 2. Ricerca automatica indicatori macroeconomici esterni (BCE) ogni 24 ore
        if os.getenv("PMI_SKIP_EXTERNAL_MACRO") != "1":
            try:
                latest_db_fetch = db.query(func.max(ExternalIndicator.fetched_at)).scalar()
                ref_time = _last_macro_refresh or latest_db_fetch
                if ref_time is None or now >= ref_time + timedelta(hours=24):
                    refresh_external_indicators(db)
                    _last_macro_refresh = now
                    stats["macro_refreshed"] += 1
            except Exception as exc:
                stats["errors"] += 1
                logger.exception("Errore aggiornamento automatico macro BCE: %s", exc)

        # 3. Sincronizzazione automatica Agenzia delle Entrate (PEC IMAP / Watch Folder / Fatture in Cloud)
        ade_cfgs = db.query(AdeIntegrationConfig).filter(AdeIntegrationConfig.auto_sync_enabled == True).all()
        for cfg in ade_cfgs:
            try:
                if cfg.channel_mode in ("xml_import_mode", "sdicoop_direct"):
                    continue
                interval_h = max(1, int(cfg.sync_interval_hours or 24))
                due = (cfg.last_sync_at is None) or (now >= cfg.last_sync_at + timedelta(hours=interval_h))
                if not due:
                    continue
                company = db.query(Company).filter(Company.id == cfg.company_id).first()
                if not company:
                    continue
                sync_ade_now(db, company, cfg, user_id=None, trigger_source="scheduler")
                stats["ade_synced"] += 1
            except Exception as exc:
                stats["errors"] += 1
                logger.exception("Errore scheduler AdE per company_id=%s: %s", cfg.company_id, exc)

        # 4. Invio automatico Email settimanale / mensile degli alert
        notif_cfgs = db.query(NotificationConfig).filter(NotificationConfig.enabled == True).all()
        for ncfg in notif_cfgs:
            try:
                if ncfg.frequency not in ("weekly", "monthly"):
                    continue
                if ncfg.next_scheduled_at is None:
                    ncfg.next_scheduled_at = compute_next_scheduled_at(ncfg, now)
                    db.commit()
                    continue
                if now < ncfg.next_scheduled_at:
                    continue
                company = db.query(Company).filter(Company.id == ncfg.company_id).first()
                if not company:
                    continue
                send_alert_digest(db, company, ncfg, trigger_source="scheduler", is_test=False)
                stats["notifications_sent"] += 1
            except Exception as exc:
                stats["errors"] += 1
                logger.exception("Errore scheduler notifiche per company_id=%s: %s", ncfg.company_id, exc)
    finally:
        db.close()
    return stats


async def _scheduler_loop(interval_seconds: int = 60) -> None:
    while True:
        try:
            await asyncio.to_thread(run_scheduled_cycle)
        except Exception as exc:
            logger.exception("Errore ciclo scheduler: %s", exc)
        await asyncio.sleep(interval_seconds)


def start_scheduler_task(interval_seconds: int = 60) -> None:
    global _scheduler_task
    if _scheduler_task is None or _scheduler_task.done():
        _scheduler_task = asyncio.create_task(_scheduler_loop(interval_seconds))


async def stop_scheduler_task() -> None:
    global _scheduler_task
    if _scheduler_task is not None and not _scheduler_task.done():
        _scheduler_task.cancel()
        try:
            await _scheduler_task
        except asyncio.CancelledError:
            pass
    _scheduler_task = None
