from __future__ import annotations

import json
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, File, Form, HTTPException, Response, UploadFile
from pydantic import BaseModel
from sqlalchemy.orm import Session

from ..database import get_db
from ..models import Company, IngestionItem, UploadedDocument
from ..security import get_current_context, log_audit, require_role
from ..services.ingestion import confirm_ingestion_item, ingest_document

router = APIRouter(prefix="/api/documents", tags=["documents"])


class ConfirmItemRequest(BaseModel):
    payload: Optional[Dict[str, Any]] = None
    business_unit_id: Optional[int] = None


@router.post("/upload")
async def upload_document(
    file: UploadFile = File(...),
    business_unit_id: Optional[int] = Form(None),
    auto_confirm: bool = Form(False),
    ctx: Dict[str, Any] = Depends(require_role("owner", "manager", "accountant", "staff")),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    raw = await file.read()
    if not raw:
        raise HTTPException(status_code=400, detail="File vuoto.")
    if len(raw) > 25 * 1024 * 1024:
        raise HTTPException(status_code=413, detail="File troppo grande (max 25 MB).")

    company: Company = ctx["company"]
    result = ingest_document(
        db=db,
        company=company,
        user_id=ctx["user"].id,
        filename=file.filename or "documento",
        raw_bytes=raw,
        business_unit_id=business_unit_id,
        auto_confirm_high_confidence=auto_confirm,
    )
    log_audit(db, company.id, ctx["user"].id, "upload_document", "document", result.get("document_id"), {"filename": file.filename})
    db.commit()
    return result


@router.get("")
def list_documents(ctx: Dict[str, Any] = Depends(get_current_context), db: Session = Depends(get_db)) -> Dict[str, Any]:
    cid = ctx["company"].id
    docs = (
        db.query(UploadedDocument)
        .filter(UploadedDocument.company_id == cid)
        .order_by(UploadedDocument.created_at.desc())
        .limit(100)
        .all()
    )
    return {
        "documents": [
            {
                "id": d.id,
                "filename": d.filename,
                "file_ext": d.file_ext,
                "file_size_bytes": d.file_size_bytes,
                "status": d.status,
                "business_unit_id": d.business_unit_id,
                "summary": json.loads(d.summary_json or "{}"),
                "missing_fields": json.loads(d.missing_fields_json or "[]"),
                "created_at": d.created_at.isoformat(),
            }
            for d in docs
        ]
    }


@router.get("/review-queue")
def get_review_queue(
    status_filter: str = "pending_review",
    ctx: Dict[str, Any] = Depends(get_current_context),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    cid = ctx["company"].id
    q = db.query(IngestionItem).filter(IngestionItem.company_id == cid)
    if status_filter != "all":
        q = q.filter(IngestionItem.status == status_filter)
    items = q.order_by(IngestionItem.created_at.desc()).limit(200).all()
    docs = {d.id: d.filename for d in db.query(UploadedDocument).filter(UploadedDocument.company_id == cid).all()}
    return {
        "items": [
            {
                "id": it.id,
                "document_id": it.document_id,
                "document_filename": docs.get(it.document_id, ""),
                "business_unit_id": it.business_unit_id,
                "item_type": it.item_type,
                "status": it.status,
                "confidence": float(it.confidence or 0),
                "ambiguity_reason": it.ambiguity_reason,
                "payload": json.loads(it.payload_json or "{}"),
                "created_at": it.created_at.isoformat(),
            }
            for it in items
        ]
    }


@router.post("/review-queue/{item_id}/confirm")
def confirm_item(
    item_id: int,
    body: ConfirmItemRequest,
    ctx: Dict[str, Any] = Depends(require_role("owner", "manager", "accountant")),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    try:
        res = confirm_ingestion_item(db, ctx["company"], item_id, body.payload, body.business_unit_id)
        log_audit(db, ctx["company"].id, ctx["user"].id, "confirm_ingestion_item", "ingestion_item", item_id, res)
        db.commit()
        return res
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc))


@router.post("/review-queue/{item_id}/reject")
def reject_item(
    item_id: int,
    ctx: Dict[str, Any] = Depends(require_role("owner", "manager", "accountant")),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    item = db.query(IngestionItem).filter(IngestionItem.id == item_id, IngestionItem.company_id == ctx["company"].id).first()
    if not item:
        raise HTTPException(status_code=404, detail="Elemento non trovato.")
    item.status = "rejected"
    db.commit()
    return {"ok": True}


@router.get("/templates/{kind}")
def download_template(kind: str) -> Response:
    if kind == "xml":
        content = """<?xml version="1.0" encoding="UTF-8"?>
<p:FatturaElettronica versione="FPR12" xmlns:p="http://ivaservizi.agenziaentrate.gov.it/docs/xsd/fatture/v1.2">
  <FatturaElettronicaHeader>
    <CedentePrestatore>
      <DatiAnagrafici>
        <IdFiscaleIVA><IdPaese>IT</IdPaese><IdCodice>01234567890</IdCodice></IdFiscaleIVA>
        <Anagrafica><Denominazione>Fornitore Esempio Srl</Denominazione></Anagrafica>
      </DatiAnagrafici>
    </CedentePrestatore>
    <CessionarioCommittente>
      <DatiAnagrafici>
        <IdFiscaleIVA><IdPaese>IT</IdPaese><IdCodice>99999999999</IdCodice></IdFiscaleIVA>
        <Anagrafica><Denominazione>POSELLA WORLD S.r.l.</Denominazione></Anagrafica>
      </DatiAnagrafici>
    </CessionarioCommittente>
  </FatturaElettronicaHeader>
  <FatturaElettronicaBody>
    <DatiGenerali>
      <DatiGeneraliDocumento>
        <TipoDocumento>TD01</TipoDocumento>
        <Divisa>EUR</Divisa>
        <Data>2026-12-01</Data>
        <Numero>ESEMPIO-001</Numero>
        <ImportoTotaleDocumento>1220.00</ImportoTotaleDocumento>
      </DatiGeneraliDocumento>
    </DatiGenerali>
    <DatiBeniServizi>
      <DettaglioLinee>
        <NumeroLinea>1</NumeroLinea>
        <Descrizione>Fornitura abbigliamento stagione autunno/inverno</Descrizione>
        <Quantita>10.00</Quantita>
        <PrezzoUnitario>100.00</PrezzoUnitario>
        <PrezzoTotale>1000.00</PrezzoTotale>
        <AliquotaIVA>22.00</AliquotaIVA>
      </DettaglioLinee>
      <DatiRiepilogo>
        <AliquotaIVA>22.00</AliquotaIVA>
        <ImponibileImporto>1000.00</ImponibileImporto>
        <Imposta>220.00</Imposta>
      </DatiRiepilogo>
    </DatiBeniServizi>
    <DatiPagamento>
      <DettaglioPagamento>
        <DataScadenzaPagamento>2027-01-31</DataScadenzaPagamento>
        <ImportoPagamento>1220.00</ImportoPagamento>
      </DettaglioPagamento>
    </DatiPagamento>
  </FatturaElettronicaBody>
</p:FatturaElettronica>
"""
        return Response(content=content.encode("utf-8"), media_type="application/xml", headers={"Content-Disposition": 'attachment; filename="modello_fattura_pa.xml"'})
    if kind == "costi":
        content = "data;tipo_costo;categoria;descrizione;fornitore;importo_netto;aliquota;iva\n2026-12-01;fisso;Affitti;Affitto locale;Immobiliare Srl;1800,00;22;396,00\n"
        return Response(content=content.encode("utf-8"), media_type="text/csv", headers={"Content-Disposition": 'attachment; filename="modello_costi.csv"'})
    if kind == "prodotti":
        content = "sku;nome;categoria;costo_acquisto;prezzo_vendita;iva;giacenza;venduti;fornitore\nART-001;Giacca Invernale;Capospalla;25,00;55,00;22;20;8;Fornitore Modello\n"
        return Response(content=content.encode("utf-8"), media_type="text/csv", headers={"Content-Disposition": 'attachment; filename="modello_prodotti_margini.csv"'})
    if kind == "ore":
        content = "data;dipendente;ore_ordinarie;ore_straordinarie;costo_orario\n2026-12-01;Nome Cognome;8;1;15,50\n"
        return Response(content=content.encode("utf-8"), media_type="text/csv", headers={"Content-Disposition": 'attachment; filename="modello_ore_personale.csv"'})
    raise HTTPException(status_code=404, detail="Modello non disponibile.")
