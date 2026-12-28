from __future__ import annotations

import json
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any, Dict, List, Optional

import httpx
from sqlalchemy.orm import Session

from ..models import (
    AlertRecord,
    BusinessUnit,
    Company,
    CostEntry,
    ExternalIndicator,
    Invoice,
    Product,
)
from .accounting import (
    D,
    _date_bounds,
    _sum_period_data,
    calculate_pricing_metrics,
    compute_cashflow_report,
    compute_daily_cash_register,
    pct_delta,
    r2,
)


def _upsert_alert(
    db: Session,
    company_id: int,
    fingerprint: str,
    severity: str,
    category: str,
    title: str,
    what_happened: str,
    supporting_data: Dict[str, Any],
    why_important: str,
    consequence: str,
    recommended_action: str,
    business_unit_id: Optional[int] = None,
) -> bool:
    existing = (
        db.query(AlertRecord)
        .filter(
            AlertRecord.company_id == company_id,
            AlertRecord.fingerprint == fingerprint,
            AlertRecord.is_resolved == False,
        )
        .first()
    )
    if existing:
        existing.severity = severity
        existing.title = title
        existing.what_happened = what_happened
        existing.supporting_data_json = json.dumps(supporting_data, ensure_ascii=False, default=str)
        existing.why_important = why_important
        existing.consequence = consequence
        existing.recommended_action = recommended_action
        return False

    db.add(AlertRecord(
        company_id=company_id,
        business_unit_id=business_unit_id,
        fingerprint=fingerprint,
        severity=severity,
        category=category,
        title=title,
        what_happened=what_happened,
        supporting_data_json=json.dumps(supporting_data, ensure_ascii=False, default=str),
        why_important=why_important,
        consequence=consequence,
        recommended_action=recommended_action,
    ))
    return True


def run_alert_analysis(db: Session, company: Company, year: int) -> Dict[str, Any]:
    created = 0
    cid = company.id
    today = date.today()
    y_start, y_end = _date_bounds(year)
    py_start, py_end = _date_bounds(year - 1)

    yr = _sum_period_data(db, cid, y_start, y_end)
    pyr = _sum_period_data(db, cid, py_start, py_end)

    # 1. Revenue vs Purchases / Cost growth (last 3 months or full year YoY)
    if pyr["revenue_net"] > 0 and yr["revenue_net"] > 0:
        rev_dp = pct_delta(yr["revenue_net"], pyr["revenue_net"]) or 0.0
        purch_dp = pct_delta(yr["purchases_net"], pyr["purchases_net"]) or 0.0
        fix_dp = pct_delta(yr["fixed_costs"], pyr["fixed_costs"]) or 0.0

        if purch_dp > rev_dp + 5.0 and pyr["purchases_net"] > 0:
            if _upsert_alert(
                db, cid, f"purch_vs_rev_{year}", "critical", "acquisti_vs_fatturato",
                f"Crescita acquisti superiore al fatturato ({year})",
                f"Gli acquisti sono aumentati del {purch_dp:.1f}% mentre il fatturato è variato del {rev_dp:.1f}% rispetto al {year - 1}.",
                {"acquisti_anno": float(yr["purchases_net"]), "acquisti_prec": float(pyr["purchases_net"]), "fatturato_var_pct": rev_dp, "acquisti_var_pct": purch_dp},
                "Quando gli acquisti crescono più velocemente delle vendite, il margine lordo si erode.",
                "Minore liquidità disponibile e rischio di accumulare scorte invendute nei negozi.",
                "Verifica i listini fornitori, riduci gli ordini di riassortimento sulle categorie lente e valuta un adeguamento dei prezzi di vendita.",
            ):
                created += 1

        if rev_dp < -5.0:
            if _upsert_alert(
                db, cid, f"rev_drop_{year}", "critical", "calo_fatturato",
                f"Riduzione del fatturato ({rev_dp:.1f}% vs {year - 1})",
                f"Il fatturato netto {year} (€{yr['revenue_net']}) risulta inferiore del {abs(rev_dp):.1f}% rispetto al {year - 1} (€{pyr['revenue_net']}).",
                {"fatturato_anno": float(yr["revenue_net"]), "fatturato_prec": float(pyr["revenue_net"]), "delta_pct": rev_dp},
                "Il calo del fatturato aumenta automaticamente il peso percentuale dei costi fissi.",
                "Compressione del margine operativo e potenziale tensione di cassa nei mesi successivi.",
                "Analizza quali categorie o periodi stanno rallentando e pianifica azioni commerciali mirate.",
            ):
                created += 1

        if fix_dp > 8.0 and pyr["fixed_costs"] > 0:
            if _upsert_alert(
                db, cid, f"fixed_spike_{year}", "warning", "aumento_costi_fissi",
                f"Aumento significativo dei costi fissi (+{fix_dp:.1f}%)",
                f"I costi fissi sono saliti da €{pyr['fixed_costs']} ({year - 1}) a €{yr['fixed_costs']} ({year}).",
                {"costi_fissi_anno": float(yr["fixed_costs"]), "costi_fissi_prec": float(pyr["fixed_costs"]), "delta_pct": fix_dp},
                "I costi fissi restano dovuti anche in caso di calo delle vendite.",
                "Aumento del punto di pareggio (break-even) aziendale.",
                "Rivedi canoni, abbonamenti, contratti energetici e condizioni bancarie per individuare voci comprimibili.",
            ):
                created += 1

        if yr["operating_margin"] < pyr["operating_margin"]:
            if _upsert_alert(
                db, cid, f"op_margin_down_{year}", "warning", "riduzione_margini",
                f"Margine operativo in calo rispetto al {year - 1}",
                f"Il margine operativo è sceso da €{pyr['operating_margin']} a €{yr['operating_margin']}.",
                {"margine_op_anno": float(yr["operating_margin"]), "margine_op_prec": float(pyr["operating_margin"])},
                "Misura la reale capacità del core business di generare utile.",
                "Minore capacità di autofinanziamento e di copertura delle imposte.",
                "Analizza il mix vendite/sconti per categoria e controlla le spese energetiche e del personale.",
            ):
                created += 1

    # 2. Energy cost spikes
    energy_costs = (
        db.query(CostEntry)
        .filter(CostEntry.company_id == cid, CostEntry.category == "Utenze ricorrenti", CostEntry.entry_date >= y_start)
        .order_by(CostEntry.entry_date.asc())
        .all()
    )
    if len(energy_costs) >= 2:
        last_e = energy_costs[-1]
        prev_avg = sum((D(e.amount_net) for e in energy_costs[:-1]), Decimal("0")) / Decimal(len(energy_costs) - 1)
        if prev_avg > 0 and D(last_e.amount_net) > prev_avg * Decimal("1.20"):
            spike = r2(((D(last_e.amount_net) - prev_avg) / prev_avg) * Decimal("100"))
            if _upsert_alert(
                db, cid, f"energy_spike_{last_e.id}", "warning", "energia_utenze",
                f"Aumento anomalo costi energetici/utenze (+{spike}%)",
                f"La voce '{last_e.description}' (€{last_e.amount_net}) supera del {spike}% la media precedente (€{r2(prev_avg)}).",
                {"ultimo_importo": float(last_e.amount_net), "media_precedente": float(r2(prev_avg)), "spike_pct": float(spike)},
                "Le utenze pesano in modo strutturale sui negozi fisici di abbigliamento.",
                "Aumento dei costi fissi mensili e riduzione del margine netto per punto vendita.",
                "Verifica il contratto luce/gas attuale, confronta tariffe fisse/indicizzate e controlla consumi HVAC/illuminazione.",
                business_unit_id=last_e.business_unit_id,
            ):
                created += 1

    # 3. Cash Flow crunch forecast
    cf = compute_cashflow_report(db, cid, year)
    if cf["critical_periods"]:
        first_crit = cf["critical_periods"][0]
        if _upsert_alert(
            db, cid, f"cash_crunch_{first_crit['date']}", "critical", "liquidita",
            "Rischio tensione di liquidità nei prossimi 90 giorni",
            f"Considerando saldo disponibile e scadenze registrate, la cassa potrebbe scendere a €{first_crit['projected_balance']} entro il {first_crit['date']}.",
            {"saldo_attuale": cf["summary"]["liquidity_available"], "data_critica": first_crit["date"], "saldo_previsto": first_crit["projected_balance"]},
            "La mancanza di liquidità può bloccare pagamenti a fornitori, stipendi e F24 anche in presenza di utili.",
            "Interessi di mora, perdita sconti fornitori o necessità di scoperto bancario urgente.",
            "Sollecita i crediti in scadenza, pianifica una rateizzazione o sposta acquisti non urgenti dopo la finestra critica.",
        ):
            created += 1

    # 4. Overdue receivables
    overdue = (
        db.query(Invoice)
        .filter(
            Invoice.company_id == cid,
            Invoice.direction == "sale",
            Invoice.payment_status != "paid",
            Invoice.due_date != None,
            Invoice.due_date < today,
        )
        .all()
    )
    if overdue:
        tot_ov = sum((max(Decimal("0"), D(i.total_amount) - D(i.paid_amount)) for i in overdue), Decimal("0"))
        if _upsert_alert(
            db, cid, f"overdue_rec_{today.isoformat()}", "warning", "ritardi_incassi",
            f"{len(overdue)} fatture di vendita scadute non incassate",
            f"Risultano {len(overdue)} crediti scaduti per un totale residuo di €{r2(tot_ov)}.",
            {"numero_fatture": len(overdue), "totale_scaduto": float(r2(tot_ov)), "clienti": list({i.counterparty_name for i in overdue})[:5]},
            "I ritardi di incasso trasformano i ricavi contabili in mancata liquidità reale.",
            "Aumento dello scoperto operativo e difficoltà a rispettare le scadenze passive.",
            "Invia un promemoria formale ai clienti insolventi e valuta acconti o pagamenti tracciati alla consegna.",
        ):
            created += 1

    # 5. Low-margin products
    threshold = D(company.low_margin_threshold_pct or 30)
    prods = db.query(Product).filter(Product.company_id == cid).all()
    low_prods = []
    for p in prods:
        m = calculate_pricing_metrics(p.purchase_cost_net, p.sale_price_net, p.target_margin_pct or threshold, p.vat_rate)
        if m["margin_pct"] is not None and Decimal(str(m["margin_pct"])) < threshold:
            low_prods.append((p, m))

    if low_prods:
        names_sample = ", ".join(p.name for p, _ in low_prods[:4])
        if _upsert_alert(
            db, cid, f"low_margin_{len(low_prods)}_{int(threshold)}", "warning", "marginalita_prodotti",
            f"{len(low_prods)} prodotti sotto la soglia di margine ({threshold}%)",
            f"Articoli con margine inferiore al {threshold}%: {names_sample}.",
            {"count": len(low_prods), "threshold_pct": float(threshold), "examples": [{"name": p.name, "margin_pct": m["margin_pct"], "suggested_price_net": m["suggested_sale_price_net"]} for p, m in low_prods[:5]]},
            "Vendere capi con margine troppo basso riduce le risorse per coprire affitto e personale.",
            "Fatturato apparentemente alto ma utile effettivo insufficiente.",
            "Rivedi il prezzo di vendita usando il simulatore in 'Margini & Ricarichi' o rinegozia il costo con il fornitore.",
        ):
            created += 1

    # 6. Daily Cash Register negative balance alert (Prima Nota Cassa)
    for m in range(1, 13):
        reg = compute_daily_cash_register(db, cid, year, m)
        if reg["monthly_totals"]["negative_days_count"] > 0:
            first_neg = next((d for d in reg["days"] if d["is_negative"]), None)
            if first_neg and _upsert_alert(
                db, cid, f"daily_cash_neg_{year}_{m:02d}", "critical", "cassa_negativa",
                f"Cassa contanti negativa in {reg['month_name']} {year} ({reg['monthly_totals']['negative_days_count']} giorni)",
                f"Dal giorno {first_neg['day']} ({first_neg['date']}) la cassa progressiva contanti è scesa a €{first_neg['progressive_cash']:.2f}.",
                {"mese": m, "giorni_negativi": reg["monthly_totals"]["negative_days_count"], "primo_saldo_negativo": first_neg["progressive_cash"]},
                "I pagamenti in contanti superano i contanti incassati disponibili nel cassetto.",
                "Rischio squilibrio cassa fisica o mancata quadratura con i versamenti bancari/POS.",
                "Verifica i prelievi/pagamenti contanti registrati e inserisci l'eventuale riporto iniziale contanti del mese precedente.",
            ):
                created += 1

    # 7. Informational alert when company has zero records yet
    if yr["counts"]["invoices"] == 0 and yr["counts"]["costs"] == 0 and not prods:
        if _upsert_alert(
            db, cid, "onboarding_no_data", "info", "configurazione",
            "In attesa dei primi documenti reali",
            "L'ambiente aziendale è pronto ma non contiene ancora fatture, costi o listini reali (nessun dato fittizio inserito).",
            {"documenti_caricati": 0},
            "Senza documenti reali i calcoli economici e le analisi AI restano marcati come 'DATO MANCANTE'.",
            "Nessuna previsione attendibile finché non vengono caricati i primi documenti.",
            "Apri 'Caricamento Documenti' e importa XML FatturaPA, file Excel/CSV o PDF aziendali.",
        ):
            created += 1

    db.commit()
    return {"ok": True, "new_alerts": created, "total_open": db.query(AlertRecord).filter(AlertRecord.company_id == cid, AlertRecord.is_resolved == False).count()}


def refresh_external_indicators(db: Session) -> Dict[str, Any]:
    """
    Recupera indicatori macroeconomici pubblici gratuiti (BCE/Eurostat) senza mai inventare dati.
    Se la rete non è raggiungibile, segnala esplicitamente lo stato offline.
    """
    fetched = 0
    errors: List[str] = []

    # Try ECB Data Portal public CSV API (free, no key) for Euro area HICP inflation & EURIBOR/policy rate
    sources = [
        {
            "code": "ECB_HICP_IT_YOY",
            "title": "Inflazione Italia (HICP variazione annua)",
            "category": "inflation",
            "url": "https://data-api.ecb.europa.eu/service/data/ICP/M.IT.N.000000.4.ANR?lastNObservations=1&format=csvdata",
            "source_name": "Banca Centrale Europea (BCE) — Data Portal",
            "source_url": "https://data.ecb.europa.eu/",
            "relevance_note": "Dato macroeconomico generale: non modifica i dati contabili di POSELLA WORLD, utile per valutare pressione su prezzi al consumo e listini.",
        },
        {
            "code": "ECB_MRR_RATE",
            "title": "Tasso di riferimento BCE (Operazioni principali)",
            "category": "regulation",
            "url": "https://data-api.ecb.europa.eu/service/data/FM/B.U2.EUR.4F.KR.MRR_FR.LEV?lastNObservations=1&format=csvdata",
            "source_name": "Banca Centrale Europea (BCE) — Data Portal",
            "source_url": "https://data.ecb.europa.eu/",
            "relevance_note": "Riferimento generale per stimare l'andamento del costo di finanziamenti, fidi e leasing.",
        },
    ]

    with httpx.Client(timeout=5.0) as client:
        for src in sources:
            try:
                resp = client.get(src["url"])
                if resp.status_code == 200 and "OBS_VALUE" in resp.text:
                    lines = [ln for ln in resp.text.strip().splitlines() if ln.strip()]
                    if len(lines) >= 2:
                        headers = lines[0].split(",")
                        vals = lines[-1].split(",")
                        row = dict(zip(headers, vals))
                        obs_val = row.get("OBS_VALUE", "").strip()
                        time_period = row.get("TIME_PERIOD", "").strip()
                        if obs_val:
                            existing = db.query(ExternalIndicator).filter(ExternalIndicator.indicator_code == src["code"]).first()
                            val_txt = f"{float(obs_val):.2f}%"
                            if not existing:
                                existing = ExternalIndicator(
                                    indicator_code=src["code"],
                                    title=src["title"],
                                    category=src["category"],
                                    value_text=val_txt,
                                    numeric_value=Decimal(obs_val),
                                    period_label=time_period or "Ultimo disponibile",
                                    source_name=src["source_name"],
                                    source_url=src["source_url"],
                                    observed_date=date.today(),
                                    relevance_note=src["relevance_note"],
                                )
                                db.add(existing)
                            else:
                                existing.value_text = val_txt
                                existing.numeric_value = Decimal(obs_val)
                                existing.period_label = time_period or existing.period_label
                                existing.fetched_at = datetime.utcnow()
                            fetched += 1
                            continue
                errors.append(f"{src['code']}: HTTP {resp.status_code}")
            except Exception as exc:
                errors.append(f"{src['code']}: {str(exc)[:100]}")

    # Ensure honest reference cards exist for official Italian sources (without invented values)
    reference_links = [
        {
            "code": "REF_ISTAT_PREZZI",
            "title": "ISTAT — Indice Prezzi al Consumo & Abbigliamento",
            "category": "inflation",
            "value_text": "Consultazione diretta portale ufficiale (no dato stimato)",
            "period_label": "Riferimento ufficiale",
            "source_name": "ISTAT",
            "source_url": "https://www.istat.it/statistiche-per-temi/prezzi/",
            "relevance_note": "Verifica periodica delle variazioni dei prezzi nel settore moda/abbigliamento rispetto ai listini POSELLA WORLD.",
        },
        {
            "code": "REF_ARERA_ENERGIA",
            "title": "ARERA — Andamento Prezzi Energia Elettrica e Gas",
            "category": "energy",
            "value_text": "Consultazione diretta portale ufficiale (no dato stimato)",
            "period_label": "Riferimento ufficiale",
            "source_name": "ARERA",
            "source_url": "https://www.arera.it/",
            "relevance_note": "Confronta i prezzi di mercato energia con le bollette effettive registrate in 'Costi Fissi → Utenze ricorrenti'.",
        },
    ]
    for ref in reference_links:
        if not db.query(ExternalIndicator).filter(ExternalIndicator.indicator_code == ref["code"]).first():
            db.add(ExternalIndicator(
                indicator_code=ref["code"],
                title=ref["title"],
                category=ref["category"],
                value_text=ref["value_text"],
                numeric_value=None,
                period_label=ref["period_label"],
                source_name=ref["source_name"],
                source_url=ref["source_url"],
                observed_date=date.today(),
                relevance_note=ref["relevance_note"],
            ))

    db.commit()
    return {"ok": True, "fetched_live": fetched, "errors": errors}
