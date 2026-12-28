from __future__ import annotations

import os
from contextlib import asynccontextmanager
from typing import Any, Dict

from fastapi import FastAPI
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from .config import DEFAULT_VAULT_PATH, FRONTEND_DIR
from .database import Base, SessionLocal, engine
from .models import BusinessUnit, Company, CompanyMembership, ConsentRecord, User
from .routers import analytics, auth, company, documents, downloads, integrations, intelligence, records
from .security import hash_password
from .services.scheduler import start_scheduler_task, stop_scheduler_task


def seed_posella_world() -> None:
    """
    Crea solo la struttura aziendale iniziale POSELLA WORLD S.r.l. (unica S.r.l.)
    collegata al vault Obsidian separato, con ZERO dati contabili fittizi.
    """
    db = SessionLocal()
    try:
        existing_comp = db.query(Company).filter(
            Company.name.in_(["POSELLA WORLD S.r.l.", "POSELLA WORLD"])
        ).first()
        if existing_comp:
            return

        comp = Company(
            name="POSELLA WORLD S.r.l.",
            vat_regime="quarterly",
            sector="Retail Abbigliamento",
            obsidian_vault_path=DEFAULT_VAULT_PATH,
            ade_status="xml_import_mode",
        )
        db.add(comp)
        db.flush()

        user = db.query(User).filter(User.email == "admin@posellaworld.it").first()
        if not user:
            user = User(
                email="admin@posellaworld.it",
                full_name="Amministratore POSELLA WORLD S.r.l.",
                password_hash=hash_password("Posella2026!"),
                is_active=True,
            )
            db.add(user)
            db.flush()

        db.add(CompanyMembership(company_id=comp.id, user_id=user.id, role="owner"))
        db.add(ConsentRecord(
            company_id=comp.id,
            user_id=user.id,
            consent_type="obsidian_sync",
            granted=True,
            note=f"Vault Obsidian separato autorizzato: {DEFAULT_VAULT_PATH}",
        ))
        db.commit()
    finally:
        db.close()


@asynccontextmanager
async def lifespan(_app: FastAPI):
    Base.metadata.create_all(bind=engine)
    seed_posella_world()
    if os.getenv("PMI_DISABLE_SCHEDULER") != "1":
        start_scheduler_task(interval_seconds=60)
    try:
        yield
    finally:
        await stop_scheduler_task()


app = FastAPI(
    title="PMI Control Platform — POSELLA WORLD S.r.l.",
    description="Piattaforma intelligente multi-azienda per il controllo di gestione delle PMI italiane.",
    version="1.0.0",
    lifespan=lifespan,
)

app.include_router(auth.router)
app.include_router(company.router)
app.include_router(documents.router)
app.include_router(analytics.router)
app.include_router(records.router)
app.include_router(intelligence.router)
app.include_router(integrations.router)
app.include_router(downloads.router)


@app.get("/api/health")
def health() -> Dict[str, Any]:
    return {
        "ok": True,
        "service": "PMI Control Platform",
        "version": "1.0.0",
        "default_tenant": "POSELLA WORLD S.r.l.",
        "open_source": True,
        "paid_services_enabled": False,
    }


if FRONTEND_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(FRONTEND_DIR)), name="static")


@app.get("/manifest.webmanifest")
def serve_manifest():
    return FileResponse(str(FRONTEND_DIR / "manifest.webmanifest"), media_type="application/manifest+json")


@app.get("/sw.js")
def serve_service_worker():
    return FileResponse(
        str(FRONTEND_DIR / "sw.js"),
        media_type="application/javascript",
        headers={"Service-Worker-Allowed": "/"},
    )


@app.get("/")
def serve_index():
    return FileResponse(str(FRONTEND_DIR / "index.html"))
