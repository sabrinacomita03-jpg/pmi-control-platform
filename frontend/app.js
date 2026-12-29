'use strict';

(() => {
  const state = {
    token: localStorage.getItem('pmi_token') || null,
    user: null,
    company: null,
    role: null,
    businessUnits: [],
    currentView: 'dashboard',
    selectedUnitId: '',
    selectedYear: 2026,
    selectedMonth: new Date().getMonth() + 1,
    charts: [],
  };

  const $ = (id) => document.getElementById(id);
  const esc = (s) => String(s ?? '').replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
  const eur = (v) => (v === null || v === undefined || Number.isNaN(Number(v)))
    ? '—'
    : `€ ${Number(v).toLocaleString('it-IT', { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
  const pct = (v) => (v === null || v === undefined) ? '—' : `${Number(v) >= 0 ? '+' : ''}${Number(v).toFixed(2)}%`;
  const pctPlain = (v) => (v === null || v === undefined) ? '—' : `${Number(v).toFixed(2)}%`;

  function statusPill(status) {
    const map = {
      actual: ['pill-actual', 'Effettivo'],
      estimated: ['pill-estimated', 'Stimato'],
      forecast: ['pill-forecast', 'Previsionale'],
      missing: ['pill-missing', 'Dato mancante'],
      critical: ['pill-critical', 'Critico'],
      warning: ['pill-warning', 'Attenzione'],
      info: ['pill-info', 'Info'],
    };
    const [cls, txt] = map[status] || ['pill-missing', status || 'N/D'];
    return `<span class="pill ${cls}">${esc(txt)}</span>`;
  }

  function toast(msg, type = 'info') {
    const el = document.createElement('div');
    el.className = `toast ${type === 'error' ? 'error' : ''}`;
    el.textContent = msg;
    $('toastContainer').appendChild(el);
    setTimeout(() => el.remove(), 4200);
  }

  async function api(path, options = {}) {
    const headers = Object.assign({}, options.headers || {});
    if (state.token) headers['Authorization'] = `Bearer ${state.token}`;
    const res = await fetch(path, { ...options, headers, credentials: 'include' });
    if (res.status === 401 && !path.includes('/auth/login')) {
      logoutLocal();
      throw new Error('Sessione scaduta, effettua di nuovo l’accesso.');
    }
    const ct = res.headers.get('content-type') || '';
    if (!res.ok) {
      let msg = `Errore HTTP ${res.status}`;
      if (ct.includes('json')) {
        const j = await res.json().catch(() => ({}));
        msg = j.detail || j.error || msg;
      }
      throw new Error(msg);
    }
    return ct.includes('json') ? res.json() : res;
  }

  function unitQuery() {
    return state.selectedUnitId ? `&business_unit_id=${encodeURIComponent(state.selectedUnitId)}` : '';
  }

  function destroyCharts() {
    state.charts.forEach((c) => { try { c.destroy(); } catch {} });
    state.charts = [];
  }

  function renderBarChart(canvasId, labels, datasets) {
    const canvas = document.getElementById(canvasId);
    if (!canvas) return;
    if (window.Chart) {
      const ch = new window.Chart(canvas, {
        type: 'bar',
        data: { labels, datasets },
        options: {
          responsive: true,
          maintainAspectRatio: false,
          plugins: { legend: { position: 'bottom' } },
          scales: { y: { beginAtZero: true } },
        },
      });
      state.charts.push(ch);
      return;
    }
    // Lightweight SVG fallback if CDN unreachable
    const wrap = canvas.parentElement;
    const maxV = Math.max(1, ...datasets.flatMap((d) => d.data.map((v) => Math.abs(Number(v) || 0))));
    const w = 640, h = 210, pad = 28;
    const groupW = (w - pad * 2) / Math.max(1, labels.length);
    const barW = Math.max(6, (groupW - 6) / Math.max(1, datasets.length));
    let bars = '';
    labels.forEach((lbl, i) => {
      datasets.forEach((d, di) => {
        const v = Number(d.data[i]) || 0;
        const bh = Math.max(2, (Math.abs(v) / maxV) * (h - pad * 2));
        const x = pad + i * groupW + di * barW + 3;
        const y = h - pad - bh;
        bars += `<rect x="${x}" y="${y}" width="${barW - 2}" height="${bh}" rx="3" fill="${d.backgroundColor || '#2563EB'}"><title>${esc(lbl)} · ${esc(d.label)}: ${eur(v)}</title></rect>`;
      });
      bars += `<text x="${pad + i * groupW + groupW / 2}" y="${h - 8}" text-anchor="middle" font-size="10" fill="#64748B">${esc(lbl)}</text>`;
    });
    wrap.innerHTML = `<svg viewBox="0 0 ${w} ${h}" class="svg-chart">${bars}</svg>`;
  }

  function renderLineChart(canvasId, labels, datasets) {
    const canvas = document.getElementById(canvasId);
    if (!canvas) return;
    if (window.Chart) {
      const ch = new window.Chart(canvas, {
        type: 'line',
        data: { labels, datasets },
        options: {
          responsive: true,
          maintainAspectRatio: false,
          plugins: { legend: { position: 'bottom' } },
          interaction: { mode: 'index', intersect: false },
        },
      });
      state.charts.push(ch);
      return;
    }
    renderBarChart(canvasId, labels, datasets.map((d) => ({ ...d, backgroundColor: d.borderColor })));
  }

  const hasMultiUnits = () => (state.businessUnits || []).length > 1;

  function populateUnitSelects() {
    const globalSel = $('globalUnitSelect');
    if (!hasMultiUnits()) {
      state.selectedUnitId = '';
      globalSel.innerHTML = '';
      globalSel.classList.add('hidden');
      return;
    }
    const prev = state.selectedUnitId;
    globalSel.classList.remove('hidden');
    globalSel.innerHTML = `<option value="">🏢 Tutta l'azienda (${esc(state.company?.name || '')})</option>` +
      state.businessUnits.map((u) => `<option value="${u.id}">${esc(u.name)}</option>`).join('');
    globalSel.value = prev;
  }

  function unitOptionsHtml(includeEmpty = true) {
    return (includeEmpty ? `<option value="">— Automatico / Sede —</option>` : '') +
      state.businessUnits.map((u) => `<option value="${u.id}">${esc(u.name)}</option>`).join('');
  }

  function setSession(data) {
    if (data.access_token) {
      state.token = data.access_token;
      localStorage.setItem('pmi_token', data.access_token);
    }
    state.user = data.user;
    state.company = data.company;
    state.role = data.role;
    state.businessUnits = data.business_units || [];

    $('sidebarCompanyName').textContent = state.company.name;
    $('sidebarUserRole').textContent = `${state.role.toUpperCase()} · ${state.user.full_name}`;
    populateUnitSelects();
    $('authScreen').classList.add('hidden');
    $('appShell').classList.remove('hidden');
    loadAlertBadge();
    renderView(state.currentView);
  }

  function logoutLocal() {
    state.token = null;
    localStorage.removeItem('pmi_token');
    $('appShell').classList.add('hidden');
    $('authScreen').classList.remove('hidden');
  }

  async function loadAlertBadge() {
    try {
      const data = await api('/api/intelligence/alerts');
      const n = (data.alerts || []).length;
      const b1 = $('navAlertBadge');
      const b2 = $('bellBadge');
      b1.textContent = n; b1.classList.toggle('hidden', n === 0);
      b2.textContent = n; b2.classList.toggle('hidden', n === 0);
    } catch {}
  }

  const VIEW_META = {
    dashboard: ['Dashboard Principale', 'Stato di salute economico, finanziario e operativo in tempo reale'],
    documents: ['Caricamento Documenti & Onboarding', 'Importa XML FatturaPA, ZIP, Excel, CSV, PDF e Word con verifica e deduplica'],
    vat: ['Controllo IVA & Agenzia delle Entrate', 'IVA a debito/credito, scadenze fiscali, riconciliazione e stato integrazione AdE'],
    margins: ['Margini, Ricarichi & Magazzino', 'Distinzione netta tra ricarico % e margine %, redditività prodotti e alert prezzi'],
    costs: ['Costi Fissi & Variabili', 'Classificazione automatica/manuale, incidenza sul fatturato e anomalie'],
    cashflow: ['Cash Flow & Liquidità', 'Entrate/uscite effettive, saldi banca/cassa e previsione liquidità a 90 giorni'],
    dailycash: ['Prima Nota Cassa Giornaliera', 'Incassi contanti, POS/elettronici, pagamenti contanti, cassa progressiva e contanti da versare'],
    staff: ['Personale & Ore Lavorate', 'Ore ordinarie/straordinarie, costo medio orario e produttività €/ora'],
    compare: ['Confronto Annuale', 'Confronto libero tra esercizi (es. 2025 vs 2026) con spiegazione delle variazioni'],
    alerts: ['AI Alert & Scenario Macroeconomico', 'Analisi anomalie a 5 punti e indicatori esterni con fonte e data'],
    obsidian: ['Second Brain Aziendale (Obsidian)', 'Collegamento bidirezionale al vault dedicato POSELLA WORLD S.r.l.'],
    settings: ['Azienda, Utenti & Sicurezza', 'Multi-azienda, ruoli RBAC, consensi GDPR, audit log e backup'],
  };

  async function renderView(view) {
    state.currentView = view;
    destroyCharts();
    document.querySelectorAll('.nav-item').forEach((b) => b.classList.toggle('active', b.dataset.view === view));
    const [title, sub] = VIEW_META[view] || VIEW_META.dashboard;
    $('viewTitle').textContent = title;
    $('viewSubtitle').textContent = sub;
    $('sidebar').classList.remove('open');
    $('sidebarBackdrop').classList.add('hidden');
    $('viewContainer').innerHTML = `<div class="loading-state">Caricamento...</div>`;

    try {
      const renderers = {
        dashboard: viewDashboard,
        documents: viewDocuments,
        vat: viewVat,
        margins: viewMargins,
        costs: viewCosts,
        cashflow: viewCashflow,
        dailycash: viewDailyCash,
        staff: viewStaff,
        compare: viewCompare,
        alerts: viewAlerts,
        obsidian: viewObsidian,
        settings: viewSettings,
      };
      await (renderers[view] || viewDashboard)();
    } catch (err) {
      $('viewContainer').innerHTML = `<div class="warn-banner"><strong>Errore:</strong> ${esc(err.message)}</div>`;
    }
  }

  // 1. DASHBOARD
  async function viewDashboard() {
    const data = await api(`/api/analytics/dashboard?year=${state.selectedYear}${unitQuery()}`);
    const emptyBanner = !data.has_any_data
      ? `<div class="info-banner">
           <strong>🚀 Ambiente pronto e pulito — Zero dati inventati.</strong>
           Carica le prime fatture XML FatturaPA, fogli Excel/CSV o PDF di <strong>${esc(state.company.name)}</strong> in
           <em>Documenti & Onboarding</em> per popolare automaticamente tutti gli indicatori.
           <button class="btn btn-accent btn-sm" style="margin-left:10px" id="goUploadBtn">Carica primi documenti</button>
         </div>`
      : '';

    const kpiHtml = data.kpis.map((k) => `
      <div class="kpi-card">
        <div class="kpi-top">
          <span class="kpi-label">${esc(k.label)}</span>
          ${statusPill(k.status)}
        </div>
        <div class="kpi-value ${k.status === 'missing' ? 'missing' : ''}">
          ${k.status === 'missing' ? 'Dato mancante' : eur(k.value)}
        </div>
        ${k.delta_pct !== null ? `<div class="kpi-delta ${k.health}">${pct(k.delta_pct)} vs periodo prec.</div>` : ''}
        <div class="kpi-exp">${esc(k.status === 'missing' && k.missing_reason ? k.missing_reason : k.explanation)}</div>
      </div>
    `).join('');

    const storesHtml = (data.store_breakdown || []).map((s) => `
      <div class="store-card" style="border-top-color:${esc(s.color)}">
        <h4>${esc(s.name)}</h4>
        <div class="store-meta">${esc(s.category_focus || s.unit_type)}</div>
        <div class="store-stats">
          <div><span>Fatturato</span><strong>${eur(s.revenue_net)}</strong></div>
          <div><span>Margine Op.</span><strong>${eur(s.operating_margin)}</strong></div>
          <div><span>Costi Fissi</span><strong>${eur(s.fixed_costs)}</strong></div>
          <div><span>Costi Variabili</span><strong>${eur(s.variable_costs)}</strong></div>
        </div>
      </div>
    `).join('');

    $('viewContainer').innerHTML = `
      ${emptyBanner}
      <div class="kpi-grid">${kpiHtml}</div>
      <div class="grid-2">
        <div class="card">
          <div class="card-header"><div><h3>Andamento Economico Mensile (${state.selectedYear})</h3><p>Fatturato netto vs Acquisti vs Margine Operativo</p></div></div>
          <div class="chart-box"><canvas id="dashEconChart"></canvas></div>
        </div>
        <div class="card">
          <div class="card-header"><div><h3>Flussi di Cassa Mensili (${state.selectedYear})</h3><p>Entrate effettive vs Uscite effettive</p></div></div>
          <div class="chart-box"><canvas id="dashCashChart"></canvas></div>
        </div>
      </div>
      <div class="card">
        <div class="card-header"><div><h3>Break-Even, ROS & Indici su €100 di Fatturato (${state.selectedYear})</h3><p>Modello economico derivato dalla struttura del tuo foglio di controllo di gestione</p></div></div>
        ${(() => {
          const be = data.breakeven_summary;
          if (!be || be.status === 'missing') {
            return '<p style="color:#64748B;margin:0">Dato mancante: carica ricavi, costi variabili e costi fissi per calcolare Break-Even, Previsione Anno, ROS e Ricarico di pareggio.</p>';
          }
          const ann = be.annual, ind = be.indices_per_100, ma = be.monthly_avg;
          const ctrlCls = ann.margin_control === 'OK' ? 'pill-actual' : 'pill-critical';
          return `
            <div class="kpi-grid" style="margin-bottom:10px">
              <div class="kpi-card"><div class="kpi-top"><span class="kpi-label">Break-Even (Ricavi necessari)</span><span class="pill ${ctrlCls}">${esc(ann.margin_control)}</span></div><div class="kpi-value">${eur(ann.breakeven_revenue)}</div><div class="kpi-exp">Margine %: ${pctPlain(ann.margin_pct)} (soglia ${be.low_margin_threshold_pct}%)</div></div>
              <div class="kpi-card"><div class="kpi-top"><span class="kpi-label">Previsione Ricavi Anno</span>${statusPill('forecast')}</div><div class="kpi-value">${eur(ann.annual_revenue_forecast)}</div><div class="kpi-exp">Media mensile: ${eur(ma.revenue)}</div></div>
              <div class="kpi-card"><div class="kpi-top"><span class="kpi-label">ROS (Utile / Fatturato)</span></div><div class="kpi-value">${pctPlain(ind.ros_pct)}</div><div class="kpi-exp">Risultato medio mensile: ${eur(ma.operating_result)}</div></div>
              <div class="kpi-card"><div class="kpi-top"><span class="kpi-label">Magazzino Medio</span></div><div class="kpi-value">${ann.avg_inventory_value !== null ? eur(ann.avg_inventory_value) : 'Dato mancante'}</div><div class="kpi-exp">Ammortamenti: ${eur(be.depreciation_total)} · TFM: ${eur(be.tfm_total)}</div></div>
            </div>
            <div class="info-banner" style="margin:0">
              <strong>Su €100 di fatturato:</strong>
              Costi variabili <strong>${eur(ind.variable_costs_pct)}</strong> ·
              Costi fissi <strong>${eur(ind.fixed_costs_pct)}</strong> ·
              Margine di contribuzione <strong>${eur(ind.contribution_margin_pct)}</strong> ·
              ROS (utile operativo) <strong>${eur(ind.ros_pct)}</strong>
            </div>
          `;
        })()}
      </div>
      ${hasMultiUnits() && (data.store_breakdown || []).length > 1 ? `
      <div class="card">
        <div class="card-header"><div><h3>Ripartizione Centri Operativi — ${esc(state.company.name)}</h3><p>Vista separata e immediata delle unità operative</p></div></div>
        <div class="grid-3">${storesHtml}</div>
      </div>` : ''}
    `;

    $('goUploadBtn')?.addEventListener('click', () => renderView('documents'));
    const labels = data.monthly_series.map((m) => m.label);
    renderBarChart('dashEconChart', labels, [
      { label: 'Fatturato Netto', data: data.monthly_series.map((m) => m.revenue), backgroundColor: '#2563EB' },
      { label: 'Acquisti', data: data.monthly_series.map((m) => m.purchases), backgroundColor: '#F59E0B' },
      { label: 'Margine Op.', data: data.monthly_series.map((m) => m.operating_margin), backgroundColor: '#059669' },
    ]);
    renderBarChart('dashCashChart', labels, [
      { label: 'Entrate Effettive', data: data.monthly_series.map((m) => m.cash_in), backgroundColor: '#059669' },
      { label: 'Uscite Effettive', data: data.monthly_series.map((m) => m.cash_out), backgroundColor: '#DC2626' },
    ]);
  }

  // 2. DOCUMENTS & ONBOARDING
  async function viewDocuments() {
    const [docsData, queueData] = await Promise.all([
      api('/api/documents'),
      api('/api/documents/review-queue?status_filter=pending_review'),
    ]);

    $('viewContainer').innerHTML = `
      <div class="card">
        <div class="card-header">
          <div>
            <h3>Carica Documenti Aziendali</h3>
            <p>Supporto: FatturePA <code>.xml</code> / <code>.xml.p7m</code> / <code>.zip</code>, Excel multi-foglio (<em>Input Dati</em>, <em>Prima Nota Cassa 12 mesi</em>, <em>Registro IVA 12 mesi</em>), <code>.csv</code>, <code>.pdf</code> e Word <code>.docx</code>. Archiviazione cifrata con deduplica SHA-256.</p>
          </div>
          <div style="display:flex;gap:6px;flex-wrap:wrap">
            <a class="btn btn-secondary btn-sm" href="/api/documents/templates/xml">Modello XML</a>
            <a class="btn btn-secondary btn-sm" href="/api/documents/templates/costi">Modello Costi CSV</a>
            <a class="btn btn-secondary btn-sm" href="/api/documents/templates/prodotti">Modello Prodotti CSV</a>
            <a class="btn btn-secondary btn-sm" href="/api/documents/templates/ore">Modello Ore CSV</a>
          </div>
        </div>
        <div class="${hasMultiUnits() ? 'grid-2' : ''}" style="margin-bottom:12px">
          ${hasMultiUnits() ? `<label class="field"><span>Centro operativo di default</span><select id="uploadUnitSel">${unitOptionsHtml()}</select></label>` : ''}
          <label class="checkbox-field" style="align-self:end;padding-bottom:8px">
            <input type="checkbox" id="autoConfirmChk" checked>
            <span>Conferma automaticamente righe ad alta affidabilità (XML FatturaPA completi e CSV validati senza ambiguità)</span>
          </label>
        </div>
        <div id="docDropzone" class="dropzone">
          <strong>Trascina qui i tuoi documenti</strong> oppure clicca per selezionare<br>
          <span style="font-size:0.82rem;color:#64748B">Max 25 MB per file · i dati incerti finiscono sempre nella Coda di Conferma</span>
          <input id="docFileInput" type="file" multiple class="hidden" accept=".xml,.p7m,.zip,.csv,.xlsx,.xlsm,.pdf,.docx">
        </div>
        <div id="uploadResultBox" style="margin-top:12px"></div>
      </div>

      <div class="card">
        <div class="card-header"><div><h3>Coda di Conferma Dati (${queueData.items.length})</h3><p>Verifica voci ambigue, PDF testuali o classificazioni automatiche prima di contabilizzarle</p></div></div>
        <div class="table-wrap">
          <table>
            <thead><tr><th>Documento</th><th>Tipo</th><th>Dettagli estratti</th><th>Confidenza</th><th>Motivo verifica</th><th>Azioni</th></tr></thead>
            <tbody>
              ${queueData.items.length === 0 ? '<tr><td colspan="6" style="color:#64748B">Nessuna voce in attesa di conferma.</td></tr>' :
                queueData.items.map((it) => `
                  <tr>
                    <td>${esc(it.document_filename)}</td>
                    <td>${statusPill(it.item_type)}</td>
                    <td><code style="font-size:0.74rem">${esc(JSON.stringify(it.payload).slice(0, 140))}</code></td>
                    <td>${Math.round(it.confidence * 100)}%</td>
                    <td style="max-width:260px;font-size:0.8rem">${esc(it.ambiguity_reason || 'Verifica richiesta')}</td>
                    <td style="white-space:nowrap">
                      <button class="btn btn-success btn-sm confirm-item-btn" data-id="${it.id}">Conferma</button>
                      <button class="btn btn-danger btn-sm reject-item-btn" data-id="${it.id}">Scarta</button>
                    </td>
                  </tr>
                `).join('')}
            </tbody>
          </table>
        </div>
      </div>

      <div class="card">
        <div class="card-header"><div><h3>Archivio Documenti Caricati</h3><p>Storico file elaborati e anomalie rilevate</p></div></div>
        <div class="table-wrap">
          <table>
            <thead><tr><th>File</th><th>Formato</th><th>Stato</th><th>Estratti / Confermati / Duplicati</th><th>Data</th></tr></thead>
            <tbody>
              ${docsData.documents.length === 0 ? '<tr><td colspan="5" style="color:#64748B">Nessun documento caricato.</td></tr>' :
                docsData.documents.map((d) => `
                  <tr>
                    <td>${esc(d.filename)}</td>
                    <td><code>${esc(d.file_ext)}</code></td>
                    <td>${statusPill(d.status === 'applied' ? 'actual' : d.status === 'needs_review' ? 'warning' : 'missing')} ${esc(d.status)}</td>
                    <td>${d.summary.extracted_count ?? 0} / ${d.summary.auto_confirmed ?? 0} / ${d.summary.duplicates ?? 0}</td>
                    <td>${esc(d.created_at.slice(0, 16).replace('T', ' '))}</td>
                  </tr>
                `).join('')}
            </tbody>
          </table>
        </div>
      </div>
    `;

    const dz = $('docDropzone');
    const fi = $('docFileInput');
    dz.addEventListener('click', () => fi.click());
    dz.addEventListener('dragover', (e) => { e.preventDefault(); dz.classList.add('drag'); });
    dz.addEventListener('dragleave', () => dz.classList.remove('drag'));
    dz.addEventListener('drop', (e) => { e.preventDefault(); dz.classList.remove('drag'); handleFiles(e.dataTransfer.files); });
    fi.addEventListener('change', () => handleFiles(fi.files));

    async function handleFiles(files) {
      if (!files || !files.length) return;
      const box = $('uploadResultBox');
      box.innerHTML = '';
      for (const file of files) {
        const fd = new FormData();
        fd.append('file', file);
        if ($('uploadUnitSel')?.value) fd.append('business_unit_id', $('uploadUnitSel').value);
        fd.append('auto_confirm', $('autoConfirmChk').checked ? 'true' : 'false');
        try {
          const r = await api('/api/documents/upload', { method: 'POST', body: fd });
          box.innerHTML += `<div class="info-banner" style="margin-bottom:8px"><strong>${esc(file.name)}:</strong> estratti ${r.extracted_count}, confermati ${r.auto_confirmed}, in revisione ${r.pending_review}, duplicati ${r.duplicates}${r.duplicate_file ? ' (file duplicato bloccato)' : ''}.</div>`;
        } catch (err) {
          box.innerHTML += `<div class="warn-banner" style="margin-bottom:8px"><strong>${esc(file.name)}:</strong> ${esc(err.message)}</div>`;
        }
      }
      toast('Elaborazione documenti completata.');
      viewDocuments();
    }

    document.querySelectorAll('.confirm-item-btn').forEach((b) => b.addEventListener('click', async () => {
      await api(`/api/documents/review-queue/${b.dataset.id}/confirm`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({}) });
      toast('Voce confermata e registrata in contabilità.');
      viewDocuments();
    }));
    document.querySelectorAll('.reject-item-btn').forEach((b) => b.addEventListener('click', async () => {
      await api(`/api/documents/review-queue/${b.dataset.id}/reject`, { method: 'POST' });
      toast('Voce scartata.');
      viewDocuments();
    }));
  }

  // 3. VAT & ADE
  async function viewVat() {
    const [vat, invData, adeData] = await Promise.all([
      api(`/api/analytics/vat?year=${state.selectedYear}&month=${state.selectedMonth}${unitQuery()}`),
      api(`/api/records/invoices?year=${state.selectedYear}${unitQuery()}`),
      api('/api/integrations/ade'),
    ]);
    const ade = adeData.status || vat.ade_integration;
    const ac = adeData.config;
    const monthsNames = ['Gennaio','Febbraio','Marzo','Aprile','Maggio','Giugno','Luglio','Agosto','Settembre','Ottobre','Novembre','Dicembre'];

    const channelBadge = (m) => {
      if (m === 'pec_imap' || m === 'watch_folder') return '<span class="pill pill-actual">€0 Automatico</span>';
      if (m === 'fatture_in_cloud_api') return '<span class="pill pill-forecast">API Provider</span>';
      if (m === 'sdicoop_direct') return '<span class="pill pill-warning">Accreditamento AdE</span>';
      return '<span class="pill pill-missing">Manuale</span>';
    };

    $('viewContainer').innerHTML = `
      <div class="info-banner">
        <strong>Stato Agenzia delle Entrate:</strong> ${esc(ade.mode_label)} ${channelBadge(ac.channel_mode)} · <strong>Esito anno:</strong> ${statusPill(vat.has_data && vat.summary.vat_balance_estimated > 0 ? 'warning' : 'actual')} <strong>${esc(vat.annual_suggestion)}</strong><br>
        <span style="font-size:0.82rem">${esc(ade.honest_notice)}</span>
      </div>

      <div class="card">
        <div class="card-header">
          <div>
            <h3>Collegamento Automatico Agenzia delle Entrate (Fatture & Corrispettivi)</h3>
            <p>Scarico autonomo reale di FatturaPA XML/P7M e DatiCorrispettivi RT senza simulazioni · Ultima sincronizzazione: <strong>${ac.last_sync_at ? esc(ac.last_sync_at.slice(0, 16).replace('T', ' ')) + ' (' + esc(ac.last_sync_status) + ')' : 'Mai eseguita'}</strong></p>
          </div>
          <a class="btn btn-secondary btn-sm" href="${esc(ade.official_portal_url)}" target="_blank" rel="noopener">Portale AdE ↗</a>
        </div>

        <form id="adeConfigForm">
          <div class="grid-4" style="margin-bottom:12px">
            <label class="field" style="grid-column:span 2"><span>Canale di Acquisizione</span>
              <select id="adeChannelSel" name="channel_mode">
                <option value="pec_imap" ${ac.channel_mode === 'pec_imap' ? 'selected' : ''}>PEC Aziendale (IMAP — €0 automatico SdI)</option>
                <option value="watch_folder" ${ac.channel_mode === 'watch_folder' ? 'selected' : ''}>Cartella Sincronizzata (Auto-Watch — €0 automatico)</option>
                <option value="fatture_in_cloud_api" ${ac.channel_mode === 'fatture_in_cloud_api' ? 'selected' : ''}>Provider Certificato (Fatture in Cloud API v2)</option>
                <option value="sdicoop_direct" ${ac.channel_mode === 'sdicoop_direct' ? 'selected' : ''}>Canale Diretto SdICoop (Accreditamento AdE)</option>
                <option value="xml_import_mode" ${ac.channel_mode === 'xml_import_mode' ? 'selected' : ''}>Solo Upload Manuale XML/ZIP</option>
              </select>
            </label>
            <label class="field"><span>Partita IVA Aziendale</span><input name="vat_number" value="${esc(ac.vat_number)}" placeholder="01234567890"></label>
            <label class="field"><span>Codice Destinatario SdI (opz.)</span><input name="sdi_recipient_code" value="${esc(ac.sdi_recipient_code)}" placeholder="Es. M5UXCR1" maxlength="16"></label>
          </div>

          <div id="adeFieldsPec" class="grid-4 ${ac.channel_mode === 'pec_imap' ? '' : 'hidden'}" style="margin-bottom:12px">
            <label class="field"><span>Indirizzo PEC</span><input name="pec_address" type="email" value="${esc(ac.pec_address)}" placeholder="azienda@pec.it"></label>
            <label class="field"><span>Server IMAP PEC</span><input name="pec_imap_host" value="${esc(ac.pec_imap_host)}" placeholder="imaps.pec.aruba.it"></label>
            <label class="field"><span>Porta IMAP</span><input name="pec_imap_port" type="number" value="${ac.pec_imap_port || 993}"></label>
            <label class="field"><span>Cartella IMAP</span><input name="pec_folder" value="${esc(ac.pec_folder || 'INBOX')}"></label>
            <label class="field" style="grid-column:span 2"><span>Username PEC</span><input name="pec_username" value="${esc(ac.pec_username)}" placeholder="azienda@pec.it"></label>
            <label class="field" style="grid-column:span 2"><span>Password PEC ${ac.has_pec_password ? '(salvata cifrata)' : ''}</span><input name="pec_password" type="password" placeholder="${ac.has_pec_password ? 'Lascia vuoto per mantenere' : 'Inserisci password PEC'}"></label>
          </div>

          <div id="adeFieldsWatch" class="${ac.channel_mode === 'watch_folder' ? '' : 'hidden'}" style="margin-bottom:12px">
            <label class="field"><span>Percorso Cartella Auto-Watch (copia qui XML FatturaPA, DatiCorrispettivi RT, ZIP, CSV o XLSX)</span>
              <input name="watch_folder_path" value="${esc(ac.watch_folder_path || ac.default_watch_folder)}">
            </label>
          </div>

          <div id="adeFieldsFic" class="grid-2 ${ac.channel_mode === 'fatture_in_cloud_api' ? '' : 'hidden'}" style="margin-bottom:12px">
            <label class="field"><span>Company ID Fatture in Cloud</span><input name="provider_company_id" value="${esc(ac.provider_company_id)}" placeholder="Es. 123456"></label>
            <label class="field"><span>Access Token API v2 ${ac.has_provider_token ? '(salvato cifrato)' : ''}</span><input name="provider_api_token" type="password" placeholder="${ac.has_provider_token ? 'Lascia vuoto per mantenere' : 'Bearer token personale'}"></label>
          </div>

          <div id="adeFieldsSdi" class="warn-banner ${ac.channel_mode === 'sdicoop_direct' ? '' : 'hidden'}" style="margin-bottom:12px">
            <strong>Requisiti ufficiali canale diretto SdICoop (nessuna simulazione attiva):</strong>
            <ul style="margin:6px 0 0 18px;font-size:0.82rem">${(ade.prerequisites_for_direct_api || []).map((p) => `<li>${esc(p)}</li>`).join('')}</ul>
          </div>

          <div class="grid-4" style="margin-bottom:12px;align-items:end">
            <label class="checkbox-field" style="padding-bottom:6px">
              <input type="checkbox" name="auto_sync_enabled" ${ac.auto_sync_enabled ? 'checked' : ''}>
              <span>Sincronizzazione automatica attiva</span>
            </label>
            <label class="field"><span>Intervallo</span>
              <select name="sync_interval_hours">
                <option value="6" ${ac.sync_interval_hours === 6 ? 'selected' : ''}>Ogni 6 ore</option>
                <option value="12" ${ac.sync_interval_hours === 12 ? 'selected' : ''}>Ogni 12 ore</option>
                <option value="24" ${ac.sync_interval_hours === 24 ? 'selected' : ''}>Ogni 24 ore</option>
              </select>
            </label>
            <label class="checkbox-field" style="padding-bottom:6px">
              <input type="checkbox" name="delegation_registered" ${ac.delegation_registered ? 'checked' : ''}>
              <span>Delega Fatture e Corrispettivi registrata</span>
            </label>
            <label class="field"><span>Data Delega (opz.)</span><input name="delegation_date" type="date" value="${esc(ac.delegation_date || '')}"></label>
          </div>

          <div style="display:flex;gap:8px;flex-wrap:wrap">
            <button class="btn btn-primary btn-sm" type="submit">Salva Configurazione AdE</button>
            <button id="adeTestBtn" class="btn btn-secondary btn-sm" type="button">Testa Connessione</button>
            <button id="adeSyncNowBtn" class="btn btn-success btn-sm" type="button">↻ Sincronizza Ora</button>
          </div>
          <div id="adeActionResult" style="margin-top:10px"></div>
        </form>

        ${adeData.logs.length ? `
          <div style="margin-top:14px">
            <h4 style="margin:0 0 8px;font-size:0.88rem">Storico Sincronizzazioni AdE</h4>
            <div class="table-wrap"><table><thead><tr><th>Data/Ora</th><th>Canale</th><th>Trigger</th><th>Esito</th><th class="num">Analizzati</th><th class="num">Importati</th><th class="num">Duplicati</th></tr></thead><tbody>
              ${adeData.logs.map((l) => `<tr><td>${esc(l.created_at.slice(0, 19).replace('T', ' '))}</td><td><code>${esc(l.channel_mode)}</code></td><td>${esc(l.trigger_source)}</td><td>${statusPill(l.status === 'ok' ? 'actual' : l.status === 'partial' ? 'warning' : 'critical')}</td><td class="num">${l.files_scanned}</td><td class="num">${l.imported_count}</td><td class="num">${l.duplicates_count}</td></tr>`).join('')}
            </tbody></table></div>
          </div>` : ''}
      </div>

      <div class="kpi-grid">
        <div class="kpi-card"><div class="kpi-top"><span class="kpi-label">IVA Vendite (Debito)</span>${statusPill(vat.summary.status)}</div><div class="kpi-value">${vat.has_data ? eur(vat.summary.vat_sales) : 'Dato mancante'}</div></div>
        <div class="kpi-card"><div class="kpi-top"><span class="kpi-label">IVA Acquisti (Credito)</span>${statusPill(vat.summary.status)}</div><div class="kpi-value">${vat.has_data ? eur(vat.summary.vat_purchases) : 'Dato mancante'}</div></div>
        <div class="kpi-card"><div class="kpi-top"><span class="kpi-label">Saldo IVA Stimato</span>${statusPill(vat.summary.status)}</div><div class="kpi-value">${vat.has_data ? eur(vat.summary.vat_balance_estimated) : 'Dato mancante'}</div><div class="kpi-exp">Positivo = da versare · Negativo = credito</div></div>
        <div class="kpi-card"><div class="kpi-top"><span class="kpi-label">Emesso vs Incassato</span>${statusPill('actual')}</div><div class="kpi-value">${eur(vat.reconciliation.differenza_emesso_vs_incassato)}</div><div class="kpi-exp">Emesso lordo ${eur(vat.reconciliation.fatture_emesse_lordo)} − Incassi ${eur(vat.reconciliation.incassi_effettivi)}</div></div>
      </div>

      <div class="grid-2">
        <div class="card"><div class="card-header"><h3>IVA Trimestrale (${state.selectedYear})</h3></div><div class="chart-box"><canvas id="vatQChart"></canvas></div></div>
        <div class="card">
          <div class="card-header"><h3>Nuova Fattura Manuale</h3></div>
          <form id="invForm" class="grid-2">
            <label class="field"><span>Direzione</span><select name="direction"><option value="sale">Vendita</option><option value="purchase">Acquisto</option></select></label>
            ${hasMultiUnits() ? `<label class="field"><span>Centro operativo</span><select name="business_unit_id">${unitOptionsHtml(false)}</select></label>` : ''}
            <label class="field"><span>Numero Fattura</span><input name="invoice_number" required placeholder="FT-001"></label>
            <label class="field"><span>Data</span><input name="invoice_date" type="date" required value="${state.selectedYear}-12-01"></label>
            <label class="field"><span>Cliente / Fornitore</span><input name="counterparty_name" required></label>
            <label class="field"><span>Scadenza</span><input name="due_date" type="date"></label>
            <label class="field"><span>Imponibile (€)</span><input name="taxable_amount" type="number" step="0.01" required></label>
            <label class="field"><span>Aliquota IVA %</span><input name="vat_rate" type="number" step="0.01" value="22"></label>
            <div style="grid-column:1/-1"><button class="btn btn-primary" type="submit">Registra Fattura</button></div>
          </form>
        </div>
      </div>

      <div class="card">
        <div class="card-header">
          <div><h3>Registro IVA Giornaliero — ${monthsNames[state.selectedMonth - 1]} ${state.selectedYear}</h3><p>Inserisci vendite (anche lorde: scorporo automatico <code>/ 1,22</code>) e acquisti del giorno</p></div>
          <select id="vatMonthSel" class="control-select">${monthsNames.map((n, i) => `<option value="${i + 1}" ${i + 1 === state.selectedMonth ? 'selected' : ''}>${n}</option>`).join('')}</select>
        </div>
        <form id="dailyVatForm" class="grid-4" style="margin-bottom:14px">
          <label class="field"><span>Data</span><input name="entry_date" type="date" required value="${state.selectedYear}-${String(state.selectedMonth).padStart(2,'0')}-01"></label>
          ${hasMultiUnits() ? `<label class="field"><span>Centro operativo</span><select name="business_unit_id">${unitOptionsHtml()}</select></label>` : ''}
          <label class="field"><span>Vendite (€)</span><input name="sales_val" type="number" step="0.01" value="0"></label>
          <label class="field"><span>Acquisti netti (€)</span><input name="purchases_net" type="number" step="0.01" value="0"></label>
          <label class="field"><span>Aliquota IVA %</span><input name="vat_rate" type="number" step="0.1" value="22"></label>
          <label class="checkbox-field" style="align-self:end;padding-bottom:8px"><input type="checkbox" name="is_gross" checked><span>Vendite inserite già lorde (scorpora IVA)</span></label>
          <label class="field"><span>IVA acquisti (opz. €)</span><input name="purchases_vat" type="number" step="0.01" placeholder="Auto 22%"></label>
          <div style="align-self:end"><button class="btn btn-primary btn-full" type="submit">Salva Riga IVA</button></div>
        </form>
        <div class="table-wrap"><table><thead><tr><th>Data</th><th class="num">Imponibile Vendite</th><th class="num">IVA Vendite</th><th class="num">Acquisti Netti</th><th class="num">IVA Acquisti</th><th>Azioni</th></tr></thead><tbody>
          ${(vat.daily_entries || []).length === 0 ? '<tr><td colspan="6" style="color:#64748B">Nessuna riga giornaliera per questo mese.</td></tr>' :
            vat.daily_entries.map((r) => `<tr><td>${esc(r.entry_date)}</td><td class="num">${eur(r.sales_net)}</td><td class="num">${eur(r.sales_vat)}</td><td class="num">${eur(r.purchases_net)}</td><td class="num">${eur(r.purchases_vat)}</td><td><button class="btn btn-danger btn-sm del-dvat-btn" data-id="${r.id}" title="Elimina riga">🗑️</button></td></tr>`).join('')}
        </tbody></table></div>
      </div>

      <div class="card">
        <div class="card-header"><h3>Scadenze Fiscali IVA (${esc(vat.vat_regime)})</h3></div>
        <div class="table-wrap"><table><thead><tr><th>Scadenza</th><th>Adempimento</th><th>Tipo</th><th>Stato</th></tr></thead><tbody>
          ${vat.deadlines.map((d) => `<tr><td><code>${esc(d.due_date)}</code></td><td>${esc(d.title)}</td><td>${esc(d.category)}</td><td>${statusPill(d.status === 'upcoming' ? 'forecast' : 'missing')}</td></tr>`).join('')}
        </tbody></table></div>
      </div>

      <div class="card">
        <div class="card-header"><h3>Registro Fatture (${invData.invoices.length})</h3></div>
        <div class="table-wrap"><table><thead><tr><th>Data</th><th>N°</th><th>Tipo</th>${hasMultiUnits() ? '<th>Centro</th>' : ''}<th>Controparte</th><th class="num">Imponibile</th><th class="num">IVA</th><th class="num">Totale</th><th>Pagamento</th><th>Azioni</th></tr></thead><tbody>
          ${invData.invoices.length === 0 ? `<tr><td colspan="${hasMultiUnits() ? 10 : 9}" style="color:#64748B">Nessuna fattura registrata.</td></tr>` :
            invData.invoices.map((i) => `
              <tr>
                <td>${esc(i.invoice_date)}</td><td>${esc(i.invoice_number)}</td>
                <td>${i.direction === 'sale' ? 'Vendita' : 'Acquisto'}</td>
                ${hasMultiUnits() ? `<td>${esc(i.business_unit_name)}</td>` : ''}<td>${esc(i.counterparty_name)}</td>
                <td class="num">${eur(i.taxable_amount)}</td><td class="num">${eur(i.vat_amount)} (${i.vat_rate}%)</td><td class="num"><strong>${eur(i.total_amount)}</strong></td>
                <td>${i.payment_status === 'paid' ? statusPill('actual') + ' Pagata' : `<button class="btn btn-secondary btn-sm mark-paid-btn" data-id="${i.id}">Segna pagata</button>`}</td>
                <td><button class="btn btn-danger btn-sm del-inv-btn" data-id="${i.id}" title="Elimina fattura e movimenti collegati">🗑️</button></td>
              </tr>
            `).join('')}
        </tbody></table></div>
      </div>
    `;

    renderBarChart('vatQChart', vat.quarterly.map((q) => q.quarter), [
      { label: 'IVA Vendite', data: vat.quarterly.map((q) => q.vat_sales), backgroundColor: '#DC2626' },
      { label: 'IVA Acquisti', data: vat.quarterly.map((q) => q.vat_purchases), backgroundColor: '#059669' },
      { label: 'Saldo IVA', data: vat.quarterly.map((q) => q.vat_balance), backgroundColor: '#2563EB' },
    ]);

    $('invForm').addEventListener('submit', async (e) => {
      e.preventDefault();
      const fd = Object.fromEntries(new FormData(e.target).entries());
      if (fd.business_unit_id) fd.business_unit_id = Number(fd.business_unit_id); else delete fd.business_unit_id;
      fd.taxable_amount = Number(fd.taxable_amount);
      fd.vat_rate = Number(fd.vat_rate);
      if (!fd.due_date) delete fd.due_date;
      await api('/api/records/invoices', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(fd) });
      toast('Fattura registrata!');
      viewVat();
    });

    document.querySelectorAll('.mark-paid-btn').forEach((b) => b.addEventListener('click', async () => {
      await api(`/api/records/invoices/${b.dataset.id}/payment`, { method: 'PATCH', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ payment_status: 'paid' }) });
      toast('Fattura segnata come pagata e aggiornata in Cash Flow.');
      viewVat();
    }));
    document.querySelectorAll('.del-inv-btn').forEach((b) => b.addEventListener('click', async () => {
      if (!confirm('Eliminare questa fattura e i movimenti collegati in Costi/Cash Flow?')) return;
      await api(`/api/records/invoices/${b.dataset.id}`, { method: 'DELETE' });
      toast('Fattura eliminata.'); viewVat();
    }));
    document.querySelectorAll('.del-dvat-btn').forEach((b) => b.addEventListener('click', async () => {
      if (!confirm('Eliminare questa riga dal Registro IVA giornaliero?')) return;
      await api(`/api/records/daily-vat/${b.dataset.id}`, { method: 'DELETE' });
      toast('Riga IVA eliminata.'); viewVat();
    }));

    $('vatMonthSel')?.addEventListener('change', (e) => { state.selectedMonth = Number(e.target.value); viewVat(); });
    $('dailyVatForm')?.addEventListener('submit', async (e) => {
      e.preventDefault();
      const raw = new FormData(e.target);
      const isGross = raw.get('is_gross') === 'on';
      const salesVal = Number(raw.get('sales_val') || 0);
      const body = {
        business_unit_id: raw.get('business_unit_id') ? Number(raw.get('business_unit_id')) : null,
        entry_date: raw.get('entry_date'),
        sales_vat_rate: Number(raw.get('vat_rate') || 22),
        purchases_vat_rate: Number(raw.get('vat_rate') || 22),
        purchases_net: Number(raw.get('purchases_net') || 0),
        sales_gross_input: isGross ? salesVal : null,
        sales_net: isGross ? 0 : salesVal,
        purchases_vat: raw.get('purchases_vat') !== '' ? Number(raw.get('purchases_vat')) : null,
      };
      const res = await api('/api/records/daily-vat', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
      toast(`Riga IVA salvata (Vendite nette ${eur(res.sales_net)}, IVA ${eur(res.sales_vat)}).`);
      viewVat();
    });

    const toggleAdeFields = () => {
      const m = $('adeChannelSel')?.value;
      $('adeFieldsPec')?.classList.toggle('hidden', m !== 'pec_imap');
      $('adeFieldsWatch')?.classList.toggle('hidden', m !== 'watch_folder');
      $('adeFieldsFic')?.classList.toggle('hidden', m !== 'fatture_in_cloud_api');
      $('adeFieldsSdi')?.classList.toggle('hidden', m !== 'sdicoop_direct');
    };
    $('adeChannelSel')?.addEventListener('change', toggleAdeFields);

    $('adeConfigForm')?.addEventListener('submit', async (e) => {
      e.preventDefault();
      const raw = new FormData(e.target);
      const body = {
        channel_mode: raw.get('channel_mode'),
        auto_sync_enabled: raw.get('auto_sync_enabled') === 'on',
        sync_interval_hours: Number(raw.get('sync_interval_hours') || 24),
        vat_number: raw.get('vat_number') || '',
        sdi_recipient_code: raw.get('sdi_recipient_code') || '',
        pec_address: raw.get('pec_address') || '',
        pec_imap_host: raw.get('pec_imap_host') || '',
        pec_imap_port: Number(raw.get('pec_imap_port') || 993),
        pec_username: raw.get('pec_username') || '',
        pec_password: raw.get('pec_password') || '',
        pec_folder: raw.get('pec_folder') || 'INBOX',
        watch_folder_path: raw.get('watch_folder_path') || '',
        provider_company_id: raw.get('provider_company_id') || '',
        provider_api_token: raw.get('provider_api_token') || '',
        delegation_registered: raw.get('delegation_registered') === 'on',
        delegation_date: raw.get('delegation_date') || null,
      };
      await api('/api/integrations/ade', { method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
      toast('Configurazione Agenzia delle Entrate salvata.');
      viewVat();
    });

    $('adeTestBtn')?.addEventListener('click', async () => {
      const r = await api('/api/integrations/ade/test', { method: 'POST' });
      $('adeActionResult').innerHTML = `<div class="${r.ok ? 'info-banner' : 'warn-banner'}" style="margin:0"><strong>Test connessione:</strong> ${esc(r.message)}</div>`;
      toast(r.ok ? 'Test connessione superato!' : 'Verifica configurazione richiesta.', r.ok ? 'info' : 'error');
    });

    $('adeSyncNowBtn')?.addEventListener('click', async () => {
      const r = await api('/api/integrations/ade/sync', { method: 'POST' });
      $('adeActionResult').innerHTML = `<div class="${r.ok ? 'info-banner' : 'warn-banner'}" style="margin:0"><strong>Esito sync:</strong> ${esc(r.message)}</div>`;
      toast(r.message, r.ok ? 'info' : 'error');
      setTimeout(() => viewVat(), 900);
    });
  }

  // 4. MARGINS & MARKUP
  async function viewMargins() {
    const [data, beData] = await Promise.all([
      api(`/api/analytics/margins?year=${state.selectedYear}${unitQuery()}`),
      api(`/api/analytics/breakeven?year=${state.selectedYear}${unitQuery()}`),
    ]);
    const s = data.summary;
    const monthsNames = ['Gennaio','Febbraio','Marzo','Aprile','Maggio','Giugno','Luglio','Agosto','Settembre','Ottobre','Novembre','Dicembre'];

    $('viewContainer').innerHTML = `
      <div class="kpi-grid">
        <div class="kpi-card"><div class="kpi-top"><span class="kpi-label">Margine Lordo</span>${statusPill(s.status)}</div><div class="kpi-value">${s.gross_margin !== null ? eur(s.gross_margin) : 'Dato mancante'}</div><div class="kpi-exp">${pctPlain(s.gross_margin_pct)} sul fatturato</div></div>
        <div class="kpi-card"><div class="kpi-top"><span class="kpi-label">Margine Contribuzione</span>${statusPill(s.status)}</div><div class="kpi-value">${s.contribution_margin !== null ? eur(s.contribution_margin) : 'Dato mancante'}</div><div class="kpi-exp">${pctPlain(s.contribution_margin_pct)}</div></div>
        <div class="kpi-card"><div class="kpi-top"><span class="kpi-label">Margine Operativo</span>${statusPill(s.status)}</div><div class="kpi-value">${s.operating_margin !== null ? eur(s.operating_margin) : 'Dato mancante'}</div><div class="kpi-exp">${pctPlain(s.operating_margin_pct)}</div></div>
        <div class="kpi-card"><div class="kpi-top"><span class="kpi-label">Ricarico Medio Listino</span>${statusPill(s.avg_markup_pct !== null ? 'actual' : 'missing')}</div><div class="kpi-value">${pctPlain(s.avg_markup_pct)}</div><div class="kpi-exp">Distinto dal margine %: calcolato su costo</div></div>
      </div>

      <div class="grid-2">
        <div class="card">
          <div class="card-header"><div><h3>Calcolatore Istantaneo: Ricarico vs Margine</h3><p>Inserisci costo e prezzo netto IVA</p></div></div>
          <div class="grid-2">
            <label class="field"><span>Costo Acquisto Netto (€)</span><input id="calcCost" type="number" step="0.01" value="25"></label>
            <label class="field"><span>Prezzo Vendita Netto (€)</span><input id="calcPrice" type="number" step="0.01" value="55"></label>
            <label class="field"><span>Margine Obiettivo %</span><input id="calcTarget" type="number" step="0.1" value="50"></label>
            <label class="field"><span>IVA %</span><input id="calcVat" type="number" step="0.1" value="22"></label>
          </div>
          <div id="calcOut" class="info-banner" style="margin-top:12px;margin-bottom:0"></div>
        </div>

        <div class="card">
          <div class="card-header"><h3>Aggiungi Prodotto / Articolo</h3></div>
          <form id="prodForm" class="grid-2">
            ${hasMultiUnits() ? `<label class="field"><span>Centro operativo</span><select name="business_unit_id">${unitOptionsHtml(false)}</select></label>` : ''}
            <label class="field"><span>Categoria</span><input name="category" value="Abbigliamento" required></label>
            <label class="field"><span>Nome Articolo</span><input name="name" required placeholder="Es. Giubbotto Invernale"></label>
            <label class="field"><span>SKU</span><input name="sku" placeholder="ART-001"></label>
            <label class="field"><span>Costo Acquisto Netto (€)</span><input name="purchase_cost_net" type="number" step="0.01" required></label>
            <label class="field"><span>Prezzo Vendita Netto (€)</span><input name="sale_price_net" type="number" step="0.01" required></label>
            <label class="field"><span>Giacenza (pz)</span><input name="stock_qty" type="number" step="1" value="0"></label>
            <label class="field"><span>Pz Venduti</span><input name="units_sold" type="number" step="1" value="0"></label>
            <div style="grid-column:1/-1"><button class="btn btn-primary" type="submit">Salva Prodotto</button></div>
          </form>
        </div>
      </div>

      ${data.low_margin_products.length ? `<div class="warn-banner"><strong>⚠️ ${data.low_margin_products.length} prodotti sotto la soglia di margine (${data.low_margin_threshold_pct}%):</strong> controlla la colonna "Prezzo consigliato" qui sotto.</div>` : ''}

      <div class="grid-2">
        <div class="card">
          <div class="card-header"><div><h3>Determinazione Prezzi & Break-Even (Simulatore Prodotto €10)</h3><p>Ricarico attuale, ricarico minimo di pareggio e prezzo obiettivo</p></div></div>
          <div class="grid-2" style="margin-bottom:10px">
            <label class="field"><span>Utile op. mensile obiettivo (€)</span><input id="beTargetProfit" type="number" step="50" value="${beData.target_monthly_profit || 1500}"></label>
            <label class="field"><span>Costo prodotto riferimento (€ netto)</span><input id="beSampleCost" type="number" step="0.5" value="${beData.sample_product_cost || 10}"></label>
          </div>
          <div id="bePricingOut">
            ${beData.status === 'missing' ? '<p style="color:#64748B;font-size:0.84rem">Dato mancante: inserisci ricavi, costi variabili e costi fissi per calcolare il ricarico di pareggio.</p>' : `
              <div class="info-banner" style="margin:0;font-size:0.84rem">
                <strong>Ricarico attuale:</strong> ${pctPlain(beData.pricing.current_markup_pct)} ·
                <strong>Ricarico pareggio:</strong> ${pctPlain(beData.pricing.breakeven_markup_pct)} ·
                <strong>Ricarico per utile target:</strong> ${pctPlain(beData.pricing.target_markup_pct)}<br>
                <strong>Prodotto €${beData.sample_product_cost}:</strong>
                Pareggio <strong>${eur(beData.pricing.breakeven_price_net)}</strong> netto (${eur(beData.pricing.breakeven_price_gross_22)} ivato) ·
                Target <strong>${eur(beData.pricing.target_price_net)}</strong> netto (${eur(beData.pricing.target_price_gross_22)} ivato)<br>
                <strong>Margine necessario:</strong> ${eur(beData.pricing.needed_monthly_margin)} · <strong>Fatturato necessario:</strong> ${eur(beData.pricing.needed_monthly_revenue)}
              </div>
            `}
          </div>
        </div>
        <div class="card">
          <div class="card-header"><div><h3>Magazzino Mensile, Ammortamenti & TFM</h3><p>Registra i valori mensili a supporto di Break-Even e Bilancio gestionale</p></div></div>
          <form id="snapForm" class="grid-2">
            <label class="field"><span>Mese</span><select name="month">${monthsNames.map((n, i) => `<option value="${i + 1}" ${i + 1 === state.selectedMonth ? 'selected' : ''}>${n}</option>`).join('')}</select></label>
            <label class="field"><span>Valore Magazzino (€)</span><input name="inventory_value" type="number" step="0.01" placeholder="Es. valore stock"></label>
            <label class="field"><span>Ammortamento mensile (€)</span><input name="depreciation_monthly" type="number" step="0.01" value="0"></label>
            <label class="field"><span>TFM mensile (€)</span><input name="tfm_monthly" type="number" step="0.01" value="0"></label>
            <div style="grid-column:1/-1"><button class="btn btn-secondary btn-sm" type="submit">Salva Dati Mensili</button></div>
          </form>
        </div>
      </div>

      <div class="card">
        <div class="card-header"><h3>Marginalità per Prodotto & Giacenze (${data.products.length})</h3></div>
        <div class="table-wrap"><table><thead><tr>${hasMultiUnits() ? '<th>Centro</th>' : ''}<th>Articolo</th><th>Categoria</th><th class="num">Costo</th><th class="num">Prezzo</th><th class="num">Ricarico %</th><th class="num">Margine %</th><th class="num">Prezzo Consigliato</th><th class="num">Giacenza</th><th>Azioni</th></tr></thead><tbody>
          ${data.products.length === 0 ? `<tr><td colspan="${hasMultiUnits() ? 10 : 9}" style="color:#64748B">Nessun prodotto registrato. Usa il form sopra o carica il CSV prodotti.</td></tr>` :
            data.products.map((p) => `
              <tr class="${p.is_low_margin ? 'row-warn' : ''}">
                ${hasMultiUnits() ? `<td>${esc(p.business_unit_name)}</td>` : ''}<td><strong>${esc(p.name)}</strong></td><td>${esc(p.category)}</td>
                <td class="num">${eur(p.purchase_cost_net)}</td><td class="num">${eur(p.sale_price_net)}</td>
                <td class="num">${pctPlain(p.markup_pct)}</td><td class="num"><strong>${pctPlain(p.margin_pct)}</strong></td>
                <td class="num">${eur(p.suggested_sale_price_net)}</td><td class="num">${p.stock_qty}</td>
                <td><button class="btn btn-danger btn-sm del-prod-btn" data-id="${p.id}" title="Elimina prodotto">🗑️</button></td>
              </tr>
            `).join('')}
        </tbody></table></div>
      </div>

      <div class="grid-2">
        <div class="card"><div class="card-header"><h3>Marginalità per Categoria</h3></div>
          <div class="table-wrap"><table><thead><tr><th>Categoria</th><th class="num">Articoli</th><th class="num">Ricarico %</th><th class="num">Margine %</th><th class="num">Valore Stock</th></tr></thead><tbody>
            ${data.by_category.map((c) => `<tr><td>${esc(c.category)}</td><td class="num">${c.products_count}</td><td class="num">${pctPlain(c.markup_pct)}</td><td class="num">${pctPlain(c.margin_pct)}</td><td class="num">${eur(c.stock_value_cost)}</td></tr>`).join('') || '<tr><td colspan="5" style="color:#64748B">Nessuna categoria.</td></tr>'}
          </tbody></table></div>
        </div>
        <div class="card"><div class="card-header"><h3>Marginalità per Cliente</h3></div>
          <div class="table-wrap"><table><thead><tr><th>Cliente</th><th class="num">Fatturato</th><th class="num">Quota %</th><th class="num">Margine Stimato</th></tr></thead><tbody>
            ${data.by_customer.map((c) => `<tr><td>${esc(c.customer)}</td><td class="num">${eur(c.revenue_net)}</td><td class="num">${pctPlain(c.share_pct)}</td><td class="num">${eur(c.estimated_contribution_margin)}</td></tr>`).join('') || '<tr><td colspan="4" style="color:#64748B">Nessun cliente da fatture attive.</td></tr>'}
          </tbody></table></div>
        </div>
      </div>
    `;

    async function runCalc() {
      const c = $('calcCost').value, p = $('calcPrice').value, t = $('calcTarget').value, v = $('calcVat').value;
      const r = await api(`/api/analytics/pricing-calculator?purchase_cost_net=${c}&sale_price_net=${p}&target_margin_pct=${t}&vat_rate=${v}`);
      $('calcOut').innerHTML = `<strong>Ricarico (Markup):</strong> ${pctPlain(r.markup_pct)} · <strong>Margine %:</strong> ${pctPlain(r.margin_pct)} · <strong>Utile lordo/pz:</strong> ${eur(r.gross_profit_unit)}<br>
        <strong>Prezzo consigliato per margine ${t}%:</strong> ${eur(r.suggested_sale_price_net)} netto (${eur(r.suggested_sale_price_gross)} ivato, ricarico ${pctPlain(r.suggested_markup_pct)})`;
    }
    ['calcCost', 'calcPrice', 'calcTarget', 'calcVat'].forEach((id) => $(id).addEventListener('input', runCalc));
    runCalc();

    $('prodForm').addEventListener('submit', async (e) => {
      e.preventDefault();
      const fd = Object.fromEntries(new FormData(e.target).entries());
      if (fd.business_unit_id) fd.business_unit_id = Number(fd.business_unit_id); else delete fd.business_unit_id;
      ['purchase_cost_net', 'sale_price_net', 'stock_qty', 'units_sold'].forEach((k) => fd[k] = Number(fd[k]));
      await api('/api/records/products', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(fd) });
      toast('Prodotto aggiunto!');
      viewMargins();
    });
    document.querySelectorAll('.del-prod-btn').forEach((b) => b.addEventListener('click', async () => {
      if (!confirm('Eliminare questo prodotto?')) return;
      await api(`/api/records/products/${b.dataset.id}`, { method: 'DELETE' });
      toast('Prodotto eliminato.'); viewMargins();
    }));

    async function refreshBePricing() {
      const tp = $('beTargetProfit').value || 1500;
      const sc = $('beSampleCost').value || 10;
      const r = await api(`/api/analytics/breakeven?year=${state.selectedYear}&target_monthly_profit=${tp}&sample_product_cost=${sc}${unitQuery()}`);
      if (r.status === 'missing') return;
      $('bePricingOut').innerHTML = `<div class="info-banner" style="margin:0;font-size:0.84rem">
        <strong>Ricarico attuale:</strong> ${pctPlain(r.pricing.current_markup_pct)} ·
        <strong>Ricarico pareggio:</strong> ${pctPlain(r.pricing.breakeven_markup_pct)} ·
        <strong>Ricarico per utile target:</strong> ${pctPlain(r.pricing.target_markup_pct)}<br>
        <strong>Prodotto €${r.sample_product_cost}:</strong>
        Pareggio <strong>${eur(r.pricing.breakeven_price_net)}</strong> netto (${eur(r.pricing.breakeven_price_gross_22)} ivato) ·
        Target <strong>${eur(r.pricing.target_price_net)}</strong> netto (${eur(r.pricing.target_price_gross_22)} ivato)<br>
        <strong>Margine necessario:</strong> ${eur(r.pricing.needed_monthly_margin)} · <strong>Fatturato necessario:</strong> ${eur(r.pricing.needed_monthly_revenue)}
      </div>`;
    }
    ['beTargetProfit', 'beSampleCost'].forEach((id) => $(id)?.addEventListener('change', refreshBePricing));

    $('snapForm')?.addEventListener('submit', async (e) => {
      e.preventDefault();
      const raw = Object.fromEntries(new FormData(e.target).entries());
      const body = {
        year: state.selectedYear,
        month: Number(raw.month),
        business_unit_id: state.selectedUnitId ? Number(state.selectedUnitId) : null,
        inventory_value: raw.inventory_value !== '' ? Number(raw.inventory_value) : null,
        depreciation_monthly: Number(raw.depreciation_monthly || 0),
        tfm_monthly: Number(raw.tfm_monthly || 0),
      };
      await api('/api/records/monthly-snapshot', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
      toast('Valori mensili salvati!');
      viewMargins();
    });
  }

  // 5. COSTS
  async function viewCosts() {
    const data = await api(`/api/analytics/costs?year=${state.selectedYear}${unitQuery()}`);
    $('viewContainer').innerHTML = `
      <div class="kpi-grid">
        <div class="kpi-card"><div class="kpi-top"><span class="kpi-label">Costi Fissi</span></div><div class="kpi-value">${eur(data.summary.fixed_total)}</div><div class="kpi-exp">Incidenza: ${pctPlain(data.summary.fixed_incidence_pct)}</div></div>
        <div class="kpi-card"><div class="kpi-top"><span class="kpi-label">Costi Variabili</span></div><div class="kpi-value">${eur(data.summary.variable_total)}</div><div class="kpi-exp">Incidenza: ${pctPlain(data.summary.variable_incidence_pct)}</div></div>
        <div class="kpi-card"><div class="kpi-top"><span class="kpi-label">Totale Costi</span></div><div class="kpi-value">${eur(data.summary.total_costs)}</div></div>
      </div>

      <div class="card">
        <div class="card-header"><div><h3>Nuova Spesa / Costo</h3><p>Lasciando su <em>Auto</em> viene classificata automaticamente · <em>Stipendi</em> e <em>Contributi</em> aggiornano subito anche <strong>Personale & Ore</strong></p></div></div>
        <form id="costForm" class="grid-4">
          ${hasMultiUnits() ? `<label class="field"><span>Centro operativo</span><select name="business_unit_id">${unitOptionsHtml()}</select></label>` : ''}
          <label class="field"><span>Descrizione</span><input name="description" required placeholder="Es. Stipendio dicembre / Bolletta Enel"></label>
          <label class="field"><span>Fornitore / Dipendente</span><input name="supplier" placeholder="Es. Enel Energia"></label>
          <label class="field"><span>Data</span><input name="entry_date" type="date" required value="${state.selectedYear}-12-01"></label>
          <label class="field"><span>Categoria</span>
            <select name="category">
              <option value="">Auto</option>
              <option value="Stipendi">Stipendi (aggiorna Personale)</option>
              <option value="Contributi">Contributi (aggiorna Personale)</option>
              <option value="Affitti">Affitti</option>
              <option value="Assicurazioni">Assicurazioni</option>
              <option value="Utenze ricorrenti">Utenze ricorrenti</option>
              <option value="Canoni e abbonamenti">Canoni e abbonamenti</option>
              <option value="Rate e finanziamenti">Rate e finanziamenti</option>
              <option value="Acquisto merci">Acquisto merci</option>
              <option value="Materie prime">Materie prime</option>
              <option value="Trasporti">Trasporti</option>
              <option value="Spedizioni">Spedizioni</option>
              <option value="Provvigioni">Provvigioni</option>
              <option value="Costi di produzione">Costi di produzione</option>
              <option value="Altri costi variabili">Altri costi variabili</option>
            </select>
          </label>
          <label class="field"><span>Imponibile (€)</span><input name="amount_net" type="number" step="0.01" required></label>
          <label class="field"><span>IVA %</span><input name="vat_rate" type="number" value="22"></label>
          <label class="field"><span>Tipo (opz.)</span><select name="cost_type"><option value="">Auto</option><option value="fixed">Fisso</option><option value="variable">Variabile</option></select></label>
          <label class="checkbox-field" style="align-self:end;padding-bottom:8px;grid-column:span 2"><input type="checkbox" name="record_cash_outflow"><span>Già pagata (registra anche uscita in Cash Flow)</span></label>
          <div style="align-self:end"><button class="btn btn-primary btn-full" type="submit">Registra Spesa</button></div>
        </form>
      </div>

      <div class="grid-2">
        <div class="card"><div class="card-header"><h3>Costi Fissi per Categoria</h3></div>
          <div class="table-wrap"><table><thead><tr><th>Categoria</th><th class="num">Totale</th><th class="num">% Fatt.</th><th>Stato</th></tr></thead><tbody>
            ${data.fixed_categories.map((c) => `<tr class="${c.anomalous ? 'row-warn' : ''}"><td>${esc(c.category)}</td><td class="num">${eur(c.amount_net)}</td><td class="num">${pctPlain(c.incidence_on_revenue_pct)}</td><td>${c.anomalous ? statusPill('warning') : ''}</td></tr>`).join('')}
          </tbody></table></div>
        </div>
        <div class="card"><div class="card-header"><h3>Costi Variabili per Categoria</h3></div>
          <div class="table-wrap"><table><thead><tr><th>Categoria</th><th class="num">Totale</th><th class="num">% Fatt.</th><th>Stato</th></tr></thead><tbody>
            ${data.variable_categories.map((c) => `<tr class="${c.anomalous ? 'row-warn' : ''}"><td>${esc(c.category)}</td><td class="num">${eur(c.amount_net)}</td><td class="num">${pctPlain(c.incidence_on_revenue_pct)}</td><td>${c.anomalous ? statusPill('warning') : ''}</td></tr>`).join('')}
          </tbody></table></div>
        </div>
      </div>

      <div class="card"><div class="card-header"><h3>Elenco Spese (${data.entries.length})</h3></div>
        <div class="table-wrap"><table><thead><tr><th>Data</th>${hasMultiUnits() ? '<th>Centro</th>' : ''}<th>Tipo</th><th>Categoria</th><th>Descrizione</th><th class="num">Netto</th><th class="num">Lordo</th><th>Azioni</th></tr></thead><tbody>
          ${data.entries.map((e) => `<tr><td>${esc(e.entry_date)}</td>${hasMultiUnits() ? `<td>${esc(e.business_unit_name)}</td>` : ''}<td>${e.cost_type === 'fixed' ? 'Fisso' : 'Variabile'}</td><td>${esc(e.category)} <span style="font-size:0.7rem;color:#64748B">(${e.linked_to_staff ? 'da ore' : esc(e.classification_source)})</span></td><td>${esc(e.description)}</td><td class="num">${eur(e.amount_net)}</td><td class="num">${eur(e.amount_gross)}</td><td><button class="btn btn-danger btn-sm del-cost-btn" data-id="${e.id}" title="Elimina spesa">🗑️</button></td></tr>`).join('') || `<tr><td colspan="${hasMultiUnits() ? 8 : 7}" style="color:#64748B">Nessuna spesa registrata.</td></tr>`}
        </tbody></table></div>
      </div>
    `;

    $('costForm').addEventListener('submit', async (e) => {
      e.preventDefault();
      const raw = new FormData(e.target);
      const fd = Object.fromEntries(raw.entries());
      if (!fd.business_unit_id) delete fd.business_unit_id; else fd.business_unit_id = Number(fd.business_unit_id);
      if (!fd.cost_type) delete fd.cost_type;
      if (!fd.category) delete fd.category;
      fd.record_cash_outflow = raw.get('record_cash_outflow') === 'on';
      fd.amount_net = Number(fd.amount_net); fd.vat_rate = Number(fd.vat_rate);
      const r = await api('/api/records/costs', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(fd) });
      toast(`Spesa salvata (${r.cost_type} → ${r.category})${fd.record_cash_outflow ? ' + uscita in Cash Flow' : ''}.`);
      viewCosts();
    });
    document.querySelectorAll('.del-cost-btn').forEach((b) => b.addEventListener('click', async () => {
      if (!confirm('Eliminare questa spesa (e l\'eventuale movimento/ore collegato)?')) return;
      await api(`/api/records/costs/${b.dataset.id}`, { method: 'DELETE' });
      toast('Spesa eliminata.'); viewCosts();
    }));
  }

  // 6. CASH FLOW
  async function viewCashflow() {
    const cf = await api(`/api/analytics/cashflow?year=${state.selectedYear}${unitQuery()}`);
    const s = cf.summary;
    $('viewContainer').innerHTML = `
      ${cf.critical_periods.length ? `<div class="warn-banner"><strong>⚠️ Rischio tensione di liquidità:</strong> saldo previsto negativo (${eur(cf.critical_periods[0].projected_balance)}) entro il ${esc(cf.critical_periods[0].date)}.</div>` : ''}
      <div class="kpi-grid">
        <div class="kpi-card"><div class="kpi-top"><span class="kpi-label">Liquidità Disponibile</span>${statusPill(s.status)}</div><div class="kpi-value">${s.liquidity_available !== null ? eur(s.liquidity_available) : 'Dato mancante'}</div><div class="kpi-exp">Banca: ${eur(s.bank_balance)} · Cassa: ${eur(s.cash_balance)}</div></div>
        <div class="kpi-card"><div class="kpi-top"><span class="kpi-label">Entrate Effettive</span></div><div class="kpi-value">${eur(s.inflows_actual)}</div></div>
        <div class="kpi-card"><div class="kpi-top"><span class="kpi-label">Uscite Effettive</span></div><div class="kpi-value">${eur(s.outflows_actual)}</div></div>
        <div class="kpi-card"><div class="kpi-top"><span class="kpi-label">Crediti / Debiti</span></div><div class="kpi-value">${eur(s.receivables)}</div><div class="kpi-exp">Debiti fornitori: ${eur(s.payables)}</div></div>
      </div>

      <div class="grid-2">
        <div class="card"><div class="card-header"><div><h3>Previsione Liquidità 90 Giorni</h3><p>${statusPill('forecast')} basata su saldi attuali e scadenze registrate</p></div></div><div class="chart-box"><canvas id="cfForecastChart"></canvas></div></div>
        <div class="card"><div class="card-header"><h3>Flussi Mensili (${state.selectedYear})</h3></div><div class="chart-box"><canvas id="cfMonthlyChart"></canvas></div></div>
      </div>

      <div class="grid-3">
        <div class="card"><div class="card-header"><h3>Nuovo Conto Banca/Cassa</h3></div>
          <form id="accForm" style="display:flex;flex-direction:column;gap:8px">
            <input class="control-select" name="name" placeholder="Es. Conto Intesa POSELLA WORLD S.r.l." required>
            <select class="control-select" name="account_type"><option value="bank">Banca</option><option value="cash">Cassa Aziendale</option></select>
            <input class="control-select" name="opening_balance" type="number" step="0.01" placeholder="Saldo iniziale (€)" required>
            <button class="btn btn-primary btn-sm" type="submit">Aggiungi Conto</button>
          </form>
        </div>
        <div class="card"><div class="card-header"><h3>Registra Movimento Cassa</h3></div>
          <form id="movForm" style="display:flex;flex-direction:column;gap:8px">
            <select class="control-select" name="direction"><option value="inflow">Entrata effettiva</option><option value="outflow">Uscita effettiva</option></select>
            <input class="control-select" name="movement_date" type="date" required value="${state.selectedYear}-12-01">
            <input class="control-select" name="amount" type="number" step="0.01" placeholder="Importo (€)" required>
            <input class="control-select" name="description" placeholder="Causale">
            <button class="btn btn-primary btn-sm" type="submit">Salva Movimento</button>
          </form>
        </div>
        <div class="card"><div class="card-header"><h3>Nuova Scadenza Futura</h3></div>
          <form id="schedForm" style="display:flex;flex-direction:column;gap:8px">
            <select class="control-select" name="direction"><option value="outflow">Pagamento in uscita</option><option value="inflow">Incasso in entrata</option></select>
            <input class="control-select" name="due_date" type="date" required>
            <input class="control-select" name="amount" type="number" step="0.01" placeholder="Importo (€)" required>
            <input class="control-select" name="description" placeholder="Es. F24 / Affitto / Fornitore">
            <button class="btn btn-primary btn-sm" type="submit">Aggiungi Scadenza</button>
          </form>
        </div>
      </div>

      ${(cf.movements.length || cf.scheduled_payments.length) ? `
      <div class="grid-2">
        <div class="card"><div class="card-header"><h3>Movimenti Effettivi (${cf.movements.length})</h3></div>
          <div class="table-wrap"><table><thead><tr><th>Data</th><th>Tipo</th><th>Descrizione</th><th class="num">Importo</th><th>Azioni</th></tr></thead><tbody>
            ${cf.movements.map((m) => `<tr><td>${esc(m.movement_date)}</td><td>${m.direction === 'inflow' ? 'Entrata' : 'Uscita'}</td><td>${esc(m.description || m.category)}</td><td class="num">${eur(m.amount)}</td><td><button class="btn btn-danger btn-sm del-cm-btn" data-id="${m.id}" title="Elimina movimento">🗑️</button></td></tr>`).join('') || '<tr><td colspan="5" style="color:#64748B">Nessun movimento.</td></tr>'}
          </tbody></table></div>
        </div>
        <div class="card"><div class="card-header"><h3>Scadenze Future (${cf.scheduled_payments.length})</h3></div>
          <div class="table-wrap"><table><thead><tr><th>Scadenza</th><th>Tipo</th><th>Descrizione</th><th class="num">Importo</th><th>Azioni</th></tr></thead><tbody>
            ${cf.scheduled_payments.map((sp) => `<tr><td>${esc(sp.due_date)}</td><td>${sp.direction === 'inflow' ? 'Entrata' : 'Uscita'}</td><td>${esc(sp.description || sp.category)}</td><td class="num">${eur(sp.amount)}</td><td><button class="btn btn-danger btn-sm del-sp-btn" data-id="${sp.id}" title="Elimina scadenza">🗑️</button></td></tr>`).join('') || '<tr><td colspan="5" style="color:#64748B">Nessuna scadenza.</td></tr>'}
          </tbody></table></div>
        </div>
      </div>` : ''}
    `;

    renderLineChart('cfForecastChart', cf.forecast_90d.map((p) => p.label), [
      { label: 'Saldo Previsto €', data: cf.forecast_90d.map((p) => p.projected_balance), borderColor: '#2563EB', backgroundColor: 'rgba(37,99,235,0.1)', fill: true, tension: 0.3 },
    ]);
    renderBarChart('cfMonthlyChart', cf.monthly.map((m) => m.label), [
      { label: 'Entrate', data: cf.monthly.map((m) => m.inflows), backgroundColor: '#059669' },
      { label: 'Uscite', data: cf.monthly.map((m) => m.outflows), backgroundColor: '#DC2626' },
    ]);

    $('accForm').addEventListener('submit', async (e) => {
      e.preventDefault();
      const fd = Object.fromEntries(new FormData(e.target).entries());
      fd.opening_balance = Number(fd.opening_balance);
      await api('/api/records/cash-accounts', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(fd) });
      toast('Conto salvato.'); viewCashflow();
    });
    $('movForm').addEventListener('submit', async (e) => {
      e.preventDefault();
      const fd = Object.fromEntries(new FormData(e.target).entries());
      fd.amount = Number(fd.amount);
      await api('/api/records/cash-movements', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(fd) });
      toast('Movimento registrato.'); viewCashflow();
    });
    $('schedForm').addEventListener('submit', async (e) => {
      e.preventDefault();
      const fd = Object.fromEntries(new FormData(e.target).entries());
      fd.amount = Number(fd.amount);
      await api('/api/records/scheduled-payments', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(fd) });
      toast('Scadenza aggiunta alla previsione.'); viewCashflow();
    });
    document.querySelectorAll('.del-cm-btn').forEach((b) => b.addEventListener('click', async () => {
      if (!confirm('Eliminare questo movimento di cassa?')) return;
      await api(`/api/records/cash-movements/${b.dataset.id}`, { method: 'DELETE' });
      toast('Movimento eliminato.'); viewCashflow();
    }));
    document.querySelectorAll('.del-sp-btn').forEach((b) => b.addEventListener('click', async () => {
      if (!confirm('Eliminare questa scadenza?')) return;
      await api(`/api/records/scheduled-payments/${b.dataset.id}`, { method: 'DELETE' });
      toast('Scadenza eliminata.'); viewCashflow();
    }));
  }

  // 6B. DAILY CASH REGISTER (PRIMA NOTA CASSA)
  async function viewDailyCash() {
    const monthsNames = ['Gennaio','Febbraio','Marzo','Aprile','Maggio','Giugno','Luglio','Agosto','Settembre','Ottobre','Novembre','Dicembre'];
    const data = await api(`/api/analytics/daily-cash?year=${state.selectedYear}&month=${state.selectedMonth}${unitQuery()}`);
    const t = data.monthly_totals;
    const ann = data.annual_summary;

    $('viewContainer').innerHTML = `
      ${t.negative_days_count > 0 ? `<div class="warn-banner"><strong>⚠️ ATTENZIONE CASSA NEGATIVA:</strong> ${t.negative_days_count} giorni in ${esc(data.month_name)} ${state.selectedYear} mostrano un saldo contanti progressivo negativo. Verifica pagamenti contanti e riporto iniziale.</div>` : ''}
      <div class="kpi-grid">
        <div class="kpi-card"><div class="kpi-top"><span class="kpi-label">Incassi Contanti (${esc(data.month_name)})</span></div><div class="kpi-value">${eur(t.total_cash_in)}</div></div>
        <div class="kpi-card"><div class="kpi-top"><span class="kpi-label">Incassi Elettronici (POS)</span></div><div class="kpi-value">${eur(t.total_electronic_in)}</div><div class="kpi-exp">Quota POS: ${pctPlain(t.electronic_share_pct)}</div></div>
        <div class="kpi-card"><div class="kpi-top"><span class="kpi-label">Pagamenti Contanti</span></div><div class="kpi-value">${eur(t.total_cash_out)}</div></div>
        <div class="kpi-card"><div class="kpi-top"><span class="kpi-label">Contanti da Versare</span>${statusPill(t.cash_to_deposit < 0 ? 'critical' : 'actual')}</div><div class="kpi-value">${eur(t.cash_to_deposit)}</div><div class="kpi-exp">Include riporto iniziale: ${eur(data.carryover)}</div></div>
      </div>

      <div class="grid-2">
        <div class="card">
          <div class="card-header">
            <div><h3>Registra Movimento Giornaliero</h3><p>Seleziona il mese e inserisci contanti, POS e spese contanti del giorno</p></div>
            <select id="dcMonthSel" class="control-select">${monthsNames.map((n, i) => `<option value="${i + 1}" ${i + 1 === state.selectedMonth ? 'selected' : ''}>${n}</option>`).join('')}</select>
          </div>
          <form id="dcForm" class="grid-2">
            <label class="field"><span>Data</span><input name="entry_date" type="date" required value="${state.selectedYear}-${String(state.selectedMonth).padStart(2,'0')}-01"></label>
            ${hasMultiUnits() ? `<label class="field"><span>Centro operativo</span><select name="business_unit_id">${unitOptionsHtml()}</select></label>` : ''}
            <label class="field"><span>Incassi Contanti (€)</span><input name="cash_in" type="number" step="0.01" value="0"></label>
            <label class="field"><span>Incassi Elettronici POS (€)</span><input name="electronic_in" type="number" step="0.01" value="0"></label>
            <label class="field"><span>Pagamenti Contanti (€)</span><input name="cash_out" type="number" step="0.01" value="0"></label>
            <div style="align-self:end"><button class="btn btn-primary btn-full" type="submit">Salva Giorno</button></div>
          </form>
        </div>

        <div class="card">
          <div class="card-header"><div><h3>Riporto Mese & Riepilogo Annuale (${state.selectedYear})</h3><p>Contanti residui del mese precedente + totali annui</p></div></div>
          <form id="dcCarryForm" style="display:flex;gap:8px;margin-bottom:14px;align-items:end">
            <label class="field" style="flex:1"><span>Contanti iniziali / da versare mese prec. (€)</span><input name="cash_carryover" type="number" step="0.01" value="${data.carryover}"></label>
            <button class="btn btn-secondary btn-sm" type="submit" style="height:38px">Aggiorna Riporto</button>
          </form>
          <div class="store-stats" style="font-size:0.86rem">
            <div><span>Totale Contanti Anno</span><strong>${eur(ann.total_cash_year)}</strong></div>
            <div><span>Totale POS Anno</span><strong>${eur(ann.total_pos_year)}</strong></div>
            <div><span>Totale Spese Contanti</span><strong>${eur(ann.total_cash_expenses_year)}</strong></div>
            <div><span>Contanti Netti Anno</span><strong>${eur(ann.net_cash_year)}</strong></div>
          </div>
        </div>
      </div>

      <div class="card">
        <div class="card-header"><h3>Prima Nota — ${esc(data.month_name)} ${state.selectedYear}</h3></div>
        <div class="table-wrap"><table><thead><tr><th>Giorno</th><th class="num">Contanti (€)</th><th class="num">Elettronici (€)</th><th class="num">Tot. Incassi</th><th class="num">Pagamenti Cont.</th><th class="num">Cassa Netta</th><th class="num">Cassa Progressiva</th><th>Controllo</th><th>Azioni</th></tr></thead><tbody>
          ${data.days.map((d) => `
            <tr class="${d.is_negative ? 'row-warn' : ''}">
              <td>Giorno ${d.day}</td>
              <td class="num">${eur(d.cash_in)}</td>
              <td class="num">${eur(d.electronic_in)}</td>
              <td class="num"><strong>${eur(d.total_in)}</strong></td>
              <td class="num">${eur(d.cash_out)}</td>
              <td class="num">${eur(d.daily_net_cash)}</td>
              <td class="num"><strong>${eur(d.progressive_cash)}</strong></td>
              <td>${d.is_negative ? '<span class="pill pill-critical">ATTENZIONE CASSA NEGATIVA</span>' : '<span class="pill pill-actual">OK</span>'}</td>
              <td>${(d.entry_ids || []).length ? `<button class="btn btn-danger btn-sm del-dc-btn" data-ids="${esc((d.entry_ids || []).join(','))}" title="Elimina movimento del giorno">🗑️</button>` : ''}</td>
            </tr>
          `).join('')}
        </tbody></table></div>
      </div>
    `;

    $('dcMonthSel').addEventListener('change', (e) => { state.selectedMonth = Number(e.target.value); viewDailyCash(); });
    $('dcForm').addEventListener('submit', async (e) => {
      e.preventDefault();
      const raw = Object.fromEntries(new FormData(e.target).entries());
      const body = {
        business_unit_id: raw.business_unit_id ? Number(raw.business_unit_id) : null,
        entry_date: raw.entry_date,
        cash_in: Number(raw.cash_in || 0),
        electronic_in: Number(raw.electronic_in || 0),
        cash_out: Number(raw.cash_out || 0),
      };
      await api('/api/records/daily-cash', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
      toast('Giorno salvato in Prima Nota Cassa.');
      viewDailyCash();
    });
    $('dcCarryForm').addEventListener('submit', async (e) => {
      e.preventDefault();
      const raw = Object.fromEntries(new FormData(e.target).entries());
      await api('/api/records/monthly-snapshot', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          year: state.selectedYear,
          month: state.selectedMonth,
          business_unit_id: state.selectedUnitId ? Number(state.selectedUnitId) : null,
          cash_carryover: Number(raw.cash_carryover || 0),
        }),
      });
      toast('Riporto contanti aggiornato.');
      viewDailyCash();
    });
    document.querySelectorAll('.del-dc-btn').forEach((b) => b.addEventListener('click', async () => {
      if (!confirm('Eliminare i movimenti di questo giorno dalla Prima Nota Cassa?')) return;
      for (const id of b.dataset.ids.split(',').filter(Boolean)) {
        await api(`/api/records/daily-cash/${id}`, { method: 'DELETE' });
      }
      toast('Riga cassa eliminata.'); viewDailyCash();
    }));
  }

  // 7. STAFF
  async function viewStaff() {
    const st = await api(`/api/analytics/staff?year=${state.selectedYear}${unitQuery()}`);
    const s = st.summary;
    $('viewContainer').innerHTML = `
      <div class="kpi-grid">
        <div class="kpi-card"><div class="kpi-top"><span class="kpi-label">Ore Totali Lavorate</span>${statusPill(s.status)}</div><div class="kpi-value">${s.total_hours.toFixed(1)} h</div><div class="kpi-exp">Ordinarie: ${s.ordinary_hours} h · Straord.: ${s.overtime_hours} h</div></div>
        <div class="kpi-card"><div class="kpi-top"><span class="kpi-label">Costo Personale</span></div><div class="kpi-value">${eur(s.personnel_cost)}</div><div class="kpi-exp">Ore: ${eur(s.hours_cost)} · Stipendi/Contr. da Costi: ${eur(s.manual_payroll_costs)}</div></div>
        <div class="kpi-card"><div class="kpi-top"><span class="kpi-label">Incidenza su Fatturato</span></div><div class="kpi-value">${pctPlain(s.personnel_incidence_pct)}</div></div>
        <div class="kpi-card"><div class="kpi-top"><span class="kpi-label">Produttività / Ora</span></div><div class="kpi-value">${eur(s.revenue_per_hour)}</div><div class="kpi-exp">Margine op./ora: ${eur(s.operating_margin_per_hour)}</div></div>
      </div>

      <div class="grid-2">
        <div class="card"><div class="card-header"><h3>Nuovo Dipendente</h3></div>
          <form id="empForm" class="grid-2">
            <label class="field"><span>Nome Completo</span><input name="full_name" required></label>
            ${hasMultiUnits() ? `<label class="field"><span>Centro operativo</span><select name="business_unit_id">${unitOptionsHtml(false)}</select></label>` : ''}
            <label class="field"><span>Ruolo</span><input name="role_title" placeholder="Commesso/a"></label>
            <label class="field"><span>Costo orario lordo (€)</span><input name="hourly_cost_gross" type="number" step="0.01" required></label>
            <div style="grid-column:1/-1"><button class="btn btn-primary" type="submit">Salva Dipendente</button></div>
          </form>
        </div>
        <div class="card"><div class="card-header"><h3>Registra Ore Lavorate</h3></div>
          <form id="whForm" class="grid-2">
            <label class="field"><span>Dipendente</span><select name="employee_id" required>${st.employees.map((e) => `<option value="${e.id}">${esc(e.full_name)}</option>`).join('')}</select></label>
            <label class="field"><span>Data</span><input name="work_date" type="date" required value="${state.selectedYear}-12-01"></label>
            <label class="field"><span>Ore Ordinarie</span><input name="ordinary_hours" type="number" step="0.5" value="8"></label>
            <label class="field"><span>Ore Straordinarie</span><input name="overtime_hours" type="number" step="0.5" value="0"></label>
            <div style="grid-column:1/-1"><button class="btn btn-primary" type="submit" ${st.employees.length ? '' : 'disabled'}>Registra Ore</button></div>
          </form>
        </div>
      </div>

      <div class="card"><div class="card-header"><div><h3>Riepilogo Dipendenti</h3><p>Le ore registrate aggiornano automaticamente <strong>Costi Fissi → Stipendi</strong> e la <strong>Dashboard</strong></p></div></div>
        <div class="table-wrap"><table><thead><tr><th>Dipendente</th>${hasMultiUnits() ? '<th>Centro</th>' : ''}<th>Ruolo</th><th class="num">Ore Ord.</th><th class="num">Straord.</th><th class="num">Costo Tot.</th><th class="num">€/Ora</th><th>Azioni</th></tr></thead><tbody>
          ${st.employees.map((e) => `<tr><td><strong>${esc(e.full_name)}</strong></td>${hasMultiUnits() ? `<td>${esc(e.business_unit_name)}</td>` : ''}<td>${esc(e.role_title || '')}</td><td class="num">${e.ordinary_hours}</td><td class="num">${e.overtime_hours}</td><td class="num">${eur(e.total_cost)}</td><td class="num">${eur(e.avg_cost_per_hour)}</td><td><button class="btn btn-danger btn-sm del-emp-btn" data-id="${e.id}" title="Elimina dipendente e relative ore">🗑️</button></td></tr>`).join('') || `<tr><td colspan="${hasMultiUnits() ? 8 : 7}" style="color:#64748B">Nessun dipendente inserito.</td></tr>`}
        </tbody></table></div>
      </div>

      <div class="card"><div class="card-header"><div><h3>Registro Ore Lavorate (${(st.recent_entries || []).length})</h3><p>Eliminando una riga si rimuove automaticamente anche il costo collegato in <strong>Costi Fissi → Stipendi</strong></p></div></div>
        <div class="table-wrap"><table><thead><tr><th>Data</th><th>Dipendente</th><th class="num">Ore Ord.</th><th class="num">Straord.</th><th class="num">Costo</th><th>Azioni</th></tr></thead><tbody>
          ${(st.recent_entries || []).map((h) => `<tr><td>${esc(h.work_date)}</td><td><strong>${esc(h.employee_name || 'Dipendente')}</strong></td><td class="num">${h.ordinary_hours}</td><td class="num">${h.overtime_hours}</td><td class="num">${eur(h.total_cost)}</td><td><button class="btn btn-danger btn-sm del-wh-btn" data-id="${h.id}" title="Elimina ore e costo collegato">🗑️</button></td></tr>`).join('') || '<tr><td colspan="6" style="color:#64748B">Nessuna ora lavorata registrata.</td></tr>'}
        </tbody></table></div>
      </div>
    `;

    $('empForm').addEventListener('submit', async (e) => {
      e.preventDefault();
      const fd = Object.fromEntries(new FormData(e.target).entries());
      if (fd.business_unit_id) fd.business_unit_id = Number(fd.business_unit_id); else delete fd.business_unit_id;
      fd.hourly_cost_gross = Number(fd.hourly_cost_gross);
      await api('/api/records/employees', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(fd) });
      toast('Dipendente aggiunto.'); viewStaff();
    });
    $('whForm').addEventListener('submit', async (e) => {
      e.preventDefault();
      const fd = Object.fromEntries(new FormData(e.target).entries());
      fd.employee_id = Number(fd.employee_id); fd.ordinary_hours = Number(fd.ordinary_hours); fd.overtime_hours = Number(fd.overtime_hours);
      await api('/api/records/work-hours', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(fd) });
      toast('Ore registrate e sincronizzate in Costi Fissi → Stipendi.'); viewStaff();
    });
    document.querySelectorAll('.del-wh-btn').forEach((b) => b.addEventListener('click', async () => {
      if (!confirm('Eliminare questa registrazione ore e il costo collegato in Stipendi?')) return;
      await api(`/api/records/work-hours/${b.dataset.id}`, { method: 'DELETE' });
      toast('Ore e costo collegato eliminati.'); viewStaff();
    }));
    document.querySelectorAll('.del-emp-btn').forEach((b) => b.addEventListener('click', async () => {
      if (!confirm('Eliminare questo dipendente e tutte le sue ore/costi collegati?')) return;
      await api(`/api/records/employees/${b.dataset.id}`, { method: 'DELETE' });
      toast('Dipendente eliminato.'); viewStaff();
    }));
  }

  // 8. COMPARE YOY & STORES
  async function viewCompare() {
    const yearA = state.selectedYear - 1;
    const yearB = state.selectedYear;
    const [yoy, stores] = await Promise.all([
      api(`/api/analytics/yoy?year_a=${yearA}&year_b=${yearB}${unitQuery()}`),
      api(`/api/analytics/stores?year=${yearB}`),
    ]);

    $('viewContainer').innerHTML = `
      <div class="info-banner">
        <strong>Spiegazione Variazioni (${yearA} vs ${yearB}):</strong><br>
        ${yoy.explanations.map((t) => `• ${esc(t)}`).join('<br>')}
      </div>

      <div class="card">
        <div class="card-header"><h3>Confronto Esercizi ${yearA} vs ${yearB}</h3></div>
        <div class="table-wrap"><table><thead><tr><th>Indicatore</th><th class="num">${yearA}</th><th class="num">${yearB}</th><th class="num">Var. Assoluta</th><th class="num">Var. %</th></tr></thead><tbody>
          ${yoy.metrics.map((m) => `<tr><td><strong>${esc(m.label)}</strong></td><td class="num">${m.unit === 'eur' ? eur(m.year_a) : m.year_a ?? '—'}</td><td class="num">${m.unit === 'eur' ? eur(m.year_b) : m.year_b ?? '—'}</td><td class="num">${m.unit === 'eur' ? eur(m.delta_abs) : m.delta_abs ?? '—'}</td><td class="num"><span class="kpi-delta ${m.trend === 'positive' ? 'good' : m.trend === 'negative' ? 'bad' : 'neutral'}">${pct(m.delta_pct)}</span></td></tr>`).join('')}
        </tbody></table></div>
      </div>

      <div class="card"><div class="card-header"><h3>Andamento Mensile Comparato (${yearA} vs ${yearB})</h3></div><div class="chart-box"><canvas id="yoyChart"></canvas></div></div>

      ${hasMultiUnits() ? `
      <div class="card"><div class="card-header"><h3>Confronto Diretto Centri Operativi (${yearB})</h3></div>
        <div class="table-wrap"><table><thead><tr><th>Centro Operativo</th><th class="num">Fatturato</th><th class="num">Quota %</th><th class="num">Acquisti</th><th class="num">Costi Fissi</th><th class="num">Costi Var.</th><th class="num">Margine Op.</th><th class="num">Personale %</th><th class="num">Valore Stock</th></tr></thead><tbody>
          ${stores.units.map((u) => `<tr><td><strong>${esc(u.name)}</strong></td><td class="num">${eur(u.revenue_net)}</td><td class="num">${pctPlain(u.revenue_share_pct)}</td><td class="num">${eur(u.purchases_net)}</td><td class="num">${eur(u.fixed_costs)}</td><td class="num">${eur(u.variable_costs)}</td><td class="num"><strong>${eur(u.operating_margin)}</strong></td><td class="num">${pctPlain(u.staff_incidence_pct)}</td><td class="num">${eur(u.stock_value_cost)}</td></tr>`).join('')}
        </tbody></table></div>
      </div>` : ''}
    `;

    renderBarChart('yoyChart', yoy.monthly.map((m) => m.label), [
      { label: `Fatturato ${yearA}`, data: yoy.monthly.map((m) => m.revenue_a), backgroundColor: '#94A3B8' },
      { label: `Fatturato ${yearB}`, data: yoy.monthly.map((m) => m.revenue_b), backgroundColor: '#2563EB' },
    ]);
  }

  // 9. AI ALERTS & MACRO
  async function viewAlerts() {
    const [alertsData, macroData, notifData] = await Promise.all([
      api('/api/intelligence/alerts'),
      api('/api/intelligence/macro'),
      api('/api/integrations/notifications'),
    ]);
    const nc = notifData.config;
    const daysWeek = ['Lunedì','Martedì','Mercoledì','Giovedì','Venerdì','Sabato','Domenica'];
    const timeStr = `${String(nc.send_hour).padStart(2, '0')}:${String(nc.send_minute).padStart(2, '0')}`;

    $('viewContainer').innerHTML = `
      <div class="card">
        <div class="card-header">
          <div>
            <h3>Notifiche Automatiche Alert via Email (Settimanale / Mensile)</h3>
            <p>Ricevi in automatico gli alert e il riepilogo KPI via email — 100% gratuito (€0), nessuna app da scaricare · Prossimo invio: <strong>${nc.next_scheduled_at ? esc(nc.next_scheduled_at.slice(0, 16).replace('T', ' ')) + ' UTC' : 'Non programmato'}</strong></p>
          </div>
        </div>

        <form id="notifConfigForm">
          <div class="grid-4" style="margin-bottom:12px">
            <label class="field" style="grid-column:span 2"><span>Email destinatario</span><input name="recipient_email" type="email" value="${esc(nc.recipient_email)}" placeholder="tu@azienda.it"></label>
            <label class="field"><span>Frequenza invio automatico</span>
              <select id="notifFreqSel" name="frequency">
                <option value="weekly" ${nc.frequency === 'weekly' ? 'selected' : ''}>Settimanale</option>
                <option value="monthly" ${nc.frequency === 'monthly' ? 'selected' : ''}>Mensile</option>
                <option value="off" ${nc.frequency === 'off' ? 'selected' : ''}>Disattivato</option>
              </select>
            </label>
            <label class="field" id="notifDowWrap"><span>Giorno della settimana</span>
              <select name="day_of_week">${daysWeek.map((d, idx) => `<option value="${idx}" ${nc.day_of_week === idx ? 'selected' : ''}>${d}</option>`).join('')}</select>
            </label>
            <label class="field ${nc.frequency === 'monthly' ? '' : 'hidden'}" id="notifDomWrap"><span>Giorno del mese (1–28)</span>
              <input name="day_of_month" type="number" min="1" max="28" value="${nc.day_of_month || 1}">
            </label>
            <label class="field"><span>Ora invio</span><input name="send_time" type="time" value="${esc(timeStr)}"></label>
            <label class="checkbox-field" style="align-self:end;padding-bottom:8px">
              <input type="checkbox" name="enabled" ${nc.enabled ? 'checked' : ''}>
              <span>Attiva invio automatico</span>
            </label>
            <label class="checkbox-field" style="align-self:end;padding-bottom:8px">
              <input type="checkbox" name="include_kpi_summary" ${nc.include_kpi_summary ? 'checked' : ''}>
              <span>Includi riepilogo KPI</span>
            </label>
          </div>

          <div style="border:1px solid #E2E8F0;border-radius:10px;padding:12px;margin-bottom:12px">
            <div style="display:flex;justify-content:space-between;align-items:center;gap:12px;flex-wrap:wrap;margin-bottom:10px">
              <strong style="font-size:0.9rem">📧 Configurazione Invio Email (SMTP — €0)</strong>
              <label class="field" style="min-width:260px;margin:0"><span>Preset rapido provider</span>
                <select id="smtpPresetSel">
                  <option value="custom">Personalizzato / Attuale</option>
                  <option value="gmail">Gmail (smtp.gmail.com · porta 587)</option>
                  <option value="aruba">Aruba Mail (smtps.aruba.it · porta 465 SSL)</option>
                  <option value="aruba_pec">PEC Aruba (smtps.pec.aruba.it · porta 465 SSL)</option>
                  <option value="outlook">Outlook / Microsoft 365 (smtp.office365.com · porta 587)</option>
                </select>
              </label>
            </div>
            <div id="smtpPresetHint" style="font-size:0.8rem;color:#475569;margin-bottom:10px">
              Scegli un provider per compilare in automatico server e porta. Le credenziali sono salvate in modo cifrato.
            </div>
            <div class="grid-3">
              <label class="field"><span>Server SMTP</span><input id="smtpHostInput" name="smtp_host" value="${esc(nc.smtp_host)}" placeholder="smtp.gmail.com"></label>
              <label class="field"><span>Porta SMTP</span><input id="smtpPortInput" name="smtp_port" type="number" value="${nc.smtp_port || 587}"></label>
              <label class="checkbox-field" style="align-self:end;padding-bottom:8px"><input id="smtpSslInput" type="checkbox" name="smtp_use_ssl" ${nc.smtp_use_ssl ? 'checked' : ''}><span>Usa SSL diretto (porta 465)</span></label>
              <label class="field"><span>Username SMTP (la tua email)</span><input name="smtp_username" value="${esc(nc.smtp_username)}" placeholder="tu@gmail.com"></label>
              <label class="field"><span>Password / App Password ${nc.has_smtp_password ? '(salvata)' : ''}</span><input name="smtp_password" type="password" placeholder="${nc.has_smtp_password ? 'Lascia vuoto per mantenere' : 'Password per le app cifrata'}"></label>
              <label class="field"><span>Mittente (opzionale)</span><input name="smtp_from_email" type="email" value="${esc(nc.smtp_from_email)}" placeholder="alert@azienda.it"></label>
            </div>
          </div>

          <div style="display:flex;gap:8px;flex-wrap:wrap">
            <button class="btn btn-primary btn-sm" type="submit">Salva Impostazioni Email</button>
            <button id="notifTestBtn" class="btn btn-secondary btn-sm" type="button">Invia Email di Prova</button>
            <button id="notifSendBtn" class="btn btn-success btn-sm" type="button">Invia Riepilogo Alert Ora</button>
          </div>
          <div id="notifActionResult" style="margin-top:10px"></div>
        </form>

        ${notifData.logs.length ? `
          <div style="margin-top:14px">
            <h4 style="margin:0 0 8px;font-size:0.88rem">Storico Invii Email</h4>
            <div class="table-wrap"><table><thead><tr><th>Data/Ora</th><th>Destinatario</th><th>Stato</th><th>Dettaglio</th></tr></thead><tbody>
              ${notifData.logs.map((l) => `<tr><td>${esc(l.created_at.slice(0, 19).replace('T', ' '))}</td><td>${esc(l.recipient)}</td><td>${statusPill(l.status === 'sent' ? 'actual' : l.status === 'failed' ? 'critical' : 'warning')}</td><td style="font-size:0.78rem">${esc(l.detail || '')}</td></tr>`).join('')}
            </tbody></table></div>
          </div>` : ''}
      </div>

      <div class="card">
        <div class="card-header">
          <div><h3>Alert Intelligenti (${alertsData.alerts.length} aperti)</h3><p>Ogni alert spiega cosa è successo, i dati, l'importanza, la conseguenza e l'azione consigliata</p></div>
          <button id="runAnalysisBtn" class="btn btn-primary btn-sm">🔍 Analizza Ora</button>
        </div>
        ${alertsData.alerts.length === 0 ? '<p style="color:#64748B">Nessun alert aperto. Premi "Analizza Ora" per eseguire la scansione completa.</p>' :
          alertsData.alerts.map((a) => `
            <div class="alert-card ${esc(a.severity)}">
              <div style="display:flex;justify-content:space-between;gap:8px;align-items:flex-start">
                <h4>${statusPill(a.severity)} ${esc(a.title)}</h4>
                <button class="btn btn-secondary btn-sm resolve-alert-btn" data-id="${a.id}">Segna risolto</button>
              </div>
              <div class="alert-grid">
                <div><strong>Cosa è successo</strong>${esc(a.what_happened)}</div>
                <div><strong>Perché è importante</strong>${esc(a.why_important)}</div>
                <div><strong>Conseguenza</strong>${esc(a.consequence)}</div>
                <div><strong>Azione suggerita</strong>${esc(a.recommended_action)}</div>
              </div>
            </div>
          `).join('')}
      </div>

      <div class="card">
        <div class="card-header">
          <div><h3>Scenario Macroeconomico Esterno (Dati Generali)</h3><p>Separati rigorosamente dai dati contabili effettivi di ${esc(state.company.name)} — sempre con fonte e data</p></div>
          <button id="refreshMacroBtn" class="btn btn-secondary btn-sm">↻ Aggiorna BCE / Fonti Ufficiali</button>
        </div>
        <div class="table-wrap"><table><thead><tr><th>Indicatore</th><th>Valore</th><th>Periodo</th><th>Fonte</th><th>Impatto / Nota</th></tr></thead><tbody>
          ${macroData.indicators.length === 0 ? '<tr><td colspan="5" style="color:#64748B">Premi "Aggiorna BCE / Fonti Ufficiali" per interrogare i portali pubblici gratuiti.</td></tr>' :
            macroData.indicators.map((m) => `<tr><td><strong>${esc(m.title)}</strong></td><td>${esc(m.value_text)}</td><td>${esc(m.period_label)}</td><td><a href="${esc(m.source_url || '#')}" target="_blank" rel="noopener">${esc(m.source_name)}</a></td><td style="font-size:0.8rem">${esc(m.relevance_note || '')}</td></tr>`).join('')}
        </tbody></table></div>
      </div>
    `;

    const syncNotifUI = () => {
      const f = $('notifFreqSel')?.value;
      $('notifDowWrap')?.classList.toggle('hidden', f !== 'weekly');
      $('notifDomWrap')?.classList.toggle('hidden', f !== 'monthly');
    };
    syncNotifUI();
    $('notifFreqSel')?.addEventListener('change', syncNotifUI);

    const SMTP_PRESETS = {
      gmail: { host: 'smtp.gmail.com', port: 587, ssl: false, hint: 'Con Gmail usa una Password per le app gratuita dal tuo account Google.' },
      aruba: { host: 'smtps.aruba.it', port: 465, ssl: true, hint: 'Usa la tua email Aruba completa e la relativa password.' },
      aruba_pec: { host: 'smtps.pec.aruba.it', port: 465, ssl: true, hint: 'Usa il tuo indirizzo PEC Aruba completo e la password PEC.' },
      outlook: { host: 'smtp.office365.com', port: 587, ssl: false, hint: 'Usa il tuo indirizzo Outlook / Microsoft 365 (con app password se 2FA attiva).' },
    };
    $('smtpPresetSel')?.addEventListener('change', (e) => {
      const preset = SMTP_PRESETS[e.target.value];
      if (!preset) {
        $('smtpPresetHint').textContent = 'Modalità personalizzata: inserisci server, porta e credenziali SMTP del tuo provider.';
        return;
      }
      $('smtpHostInput').value = preset.host;
      $('smtpPortInput').value = String(preset.port);
      $('smtpSslInput').checked = preset.ssl;
      $('smtpPresetHint').textContent = preset.hint;
    });

    $('notifConfigForm')?.addEventListener('submit', async (e) => {
      e.preventDefault();
      const raw = new FormData(e.target);
      const [hh, mm] = String(raw.get('send_time') || '08:30').split(':').map((x) => Number(x));
      const body = {
        enabled: raw.get('enabled') === 'on',
        frequency: raw.get('frequency') || 'weekly',
        day_of_week: Number(raw.get('day_of_week') || 0),
        day_of_month: Number(raw.get('day_of_month') || 1),
        send_hour: Number.isFinite(hh) ? hh : 8,
        send_minute: Number.isFinite(mm) ? mm : 30,
        recipient_email: raw.get('recipient_email') || '',
        smtp_host: raw.get('smtp_host') || '',
        smtp_port: Number(raw.get('smtp_port') || 587),
        smtp_use_ssl: raw.get('smtp_use_ssl') === 'on',
        smtp_username: raw.get('smtp_username') || '',
        smtp_password: raw.get('smtp_password') || '',
        smtp_from_email: raw.get('smtp_from_email') || '',
        include_kpi_summary: raw.get('include_kpi_summary') === 'on',
      };
      await api('/api/integrations/notifications', { method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
      toast('Impostazioni notifiche email salvate.');
      viewAlerts();
    });

    const triggerNotifSend = async (isTest) => {
      const r = await api('/api/integrations/notifications/send-now', {
        method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ is_test: isTest }),
      });
      const lines = (r.results || []).map((x) => `<li><code>${esc(x.channel)}</code> → <strong>${esc(x.status)}</strong>: ${esc(x.detail)}</li>`).join('') || '<li>Nessun invio eseguito.</li>';
      $('notifActionResult').innerHTML = `<div class="${r.ok ? 'info-banner' : 'warn-banner'}" style="margin:0"><ul style="margin:0 0 0 18px;font-size:0.82rem">${lines}</ul></div>`;
      toast(r.ok ? 'Email inviata!' : 'Controlla i dettagli di invio qui sotto.', r.ok ? 'info' : 'error');
    };
    $('notifTestBtn')?.addEventListener('click', () => triggerNotifSend(true));
    $('notifSendBtn')?.addEventListener('click', () => triggerNotifSend(false));

    $('runAnalysisBtn').addEventListener('click', async () => {
      const r = await api(`/api/intelligence/alerts/analyze?year=${state.selectedYear}`, { method: 'POST' });
      toast(`Analisi completata: ${r.new_alerts} nuovi alert.`);
      loadAlertBadge();
      viewAlerts();
    });
    $('refreshMacroBtn').addEventListener('click', async () => {
      const r = await api('/api/intelligence/macro/refresh', { method: 'POST' });
      toast(`Fonti aggiornate: ${r.fetched_live} indicatori live.`);
      viewAlerts();
    });
    document.querySelectorAll('.resolve-alert-btn').forEach((b) => b.addEventListener('click', async () => {
      await api(`/api/intelligence/alerts/${b.dataset.id}/resolve`, { method: 'POST' });
      loadAlertBadge();
      viewAlerts();
    }));
  }

  // 10. OBSIDIAN SECOND BRAIN
  async function viewObsidian() {
    const [ov, dec] = await Promise.all([
      api('/api/intelligence/obsidian/overview'),
      api('/api/intelligence/decisions'),
    ]);

    $('viewContainer').innerHTML = `
      <div class="card">
        <div class="card-header">
          <div>
            <h3>Vault Obsidian Dedicato: <code>${esc(ov.vault_name || 'Non connesso')}</code></h3>
            <p>${esc(ov.vault_path || '')} · ${ov.notes_count || 0} note Markdown (separato da qualsiasi altro vault)</p>
          </div>
          <div style="display:flex;gap:8px;flex-wrap:wrap">
            <button id="expReportObsBtn" class="btn btn-primary btn-sm">Esporta Report in Obsidian</button>
            <button id="expAlertsObsBtn" class="btn btn-secondary btn-sm">Esporta Alert in Obsidian</button>
            ${ov.home_obsidian_url ? `<a class="btn btn-secondary btn-sm" href="${esc(ov.home_obsidian_url)}">Apri in Obsidian ↗</a>` : ''}
          </div>
        </div>
        <div style="display:flex;gap:8px;margin-bottom:10px">
          <input id="obsSearchInput" class="control-select" style="flex:1" placeholder="Cerca nelle note del vault aziendale...">
          <button id="obsSearchBtn" class="btn btn-secondary btn-sm">Cerca</button>
        </div>
        <div id="obsSearchResults"></div>
      </div>

      <div class="grid-2">
        <div class="card"><div class="card-header"><h3>Registra Decisione Aziendale</h3></div>
          <form id="decForm" style="display:flex;flex-direction:column;gap:10px">
            <label class="field"><span>Titolo Decisione</span><input name="title" required placeholder="Es. Revisione listino stagione invernale"></label>
            <label class="field"><span>Contesto & Motivazione</span><textarea name="context" rows="3" required></textarea></label>
            <label class="field"><span>Impatto Atteso</span><input name="expected_impact" placeholder="Es. +4% margine categoria"></label>
            <button class="btn btn-primary" type="submit">Salva e Sincronizza in Obsidian</button>
          </form>
        </div>
        <div class="card"><div class="card-header"><h3>Note Recenti nel Vault</h3></div>
          <div class="table-wrap"><table><thead><tr><th>Nota</th><th>Percorso</th><th>Apri</th></tr></thead><tbody>
            ${(ov.recent_notes || []).map((n) => `<tr><td><strong>${esc(n.title)}</strong></td><td><code>${esc(n.rel_path)}</code></td><td><a href="${esc(n.obsidian_url)}">↗</a></td></tr>`).join('') || '<tr><td colspan="3" style="color:#64748B">Nessuna nota.</td></tr>'}
          </tbody></table></div>
        </div>
      </div>

      <div class="card"><div class="card-header"><h3>Storico Decisioni Collegate ai KPI</h3></div>
        <div class="table-wrap"><table><thead><tr><th>Data</th><th>Decisione</th><th>Contesto</th><th>Nota Obsidian</th></tr></thead><tbody>
          ${dec.decisions.map((d) => `<tr><td>${esc(d.decision_date)}</td><td><strong>${esc(d.title)}</strong></td><td>${esc(d.context)}</td><td><code>${esc(d.obsidian_note_rel_path || '—')}</code></td></tr>`).join('') || '<tr><td colspan="4" style="color:#64748B">Nessuna decisione ancora registrata.</td></tr>'}
        </tbody></table></div>
      </div>
    `;

    $('expReportObsBtn').addEventListener('click', async () => {
      const r = await api('/api/intelligence/obsidian/export-report', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ year: state.selectedYear, business_unit_id: state.selectedUnitId ? Number(state.selectedUnitId) : null }),
      });
      toast(`Report esportato in ${r.rel_path}`);
      viewObsidian();
    });
    $('expAlertsObsBtn').addEventListener('click', async () => {
      const r = await api('/api/intelligence/obsidian/export-alerts', { method: 'POST' });
      toast(`Alert esportati in ${r.rel_path}`);
      viewObsidian();
    });
    $('obsSearchBtn').addEventListener('click', async () => {
      const q = $('obsSearchInput').value;
      const r = await api(`/api/intelligence/obsidian/search?q=${encodeURIComponent(q)}`);
      $('obsSearchResults').innerHTML = r.results.map((x) => `<div style="padding:8px 0;border-bottom:1px solid #E2E8F0"><strong>${esc(x.title)}</strong> <code>${esc(x.rel_path)}</code><br><span style="font-size:0.8rem;color:#64748B">${esc(x.snippet)}</span></div>`).join('') || '<p style="color:#64748B;font-size:0.84rem">Nessun risultato.</p>';
    });
    $('decForm').addEventListener('submit', async (e) => {
      e.preventDefault();
      const fd = Object.fromEntries(new FormData(e.target).entries());
      await api('/api/intelligence/decisions', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(fd) });
      toast('Decisione salvata e collegata al vault Obsidian!');
      viewObsidian();
    });
  }

  // 11. SETTINGS / MULTI-TENANT / SECURITY
  async function viewSettings() {
    const [prof, logs, adeData, notifData] = await Promise.all([
      api('/api/company/profile'),
      api('/api/company/audit-logs?limit=40'),
      api('/api/integrations/ade'),
      api('/api/integrations/notifications'),
    ]);
    const c = prof.company;
    const ac = adeData.config;
    const nc = notifData.config;

    $('viewContainer').innerHTML = `
      <div class="card">
        <div class="card-header">
          <div><h3>Automazioni Attive (AdE & Alert Email)</h3><p>Riepilogo rapido delle integrazioni configurate per ${esc(c.name)}</p></div>
          <div style="display:flex;gap:8px;flex-wrap:wrap">
            <button id="jumpAdeBtn" class="btn btn-secondary btn-sm" type="button">Configura AdE</button>
            <button id="jumpNotifBtn" class="btn btn-secondary btn-sm" type="button">Configura Alert Email</button>
          </div>
        </div>
        <div class="grid-2" style="font-size:0.86rem">
          <div><strong>Agenzia delle Entrate:</strong> <code>${esc(ac.channel_mode)}</code> · Auto-sync: <strong>${ac.auto_sync_enabled ? `Attivo (${ac.sync_interval_hours}h)` : 'Spento'}</strong></div>
          <div><strong>Alert Email (€0):</strong> <strong>${nc.enabled ? `Attivo (${nc.frequency})` : 'Spento'}</strong> · Destinatario: <code>${esc(nc.recipient_email || '—')}</code></div>
        </div>
      </div>

      <div class="grid-2">
        <div class="card"><div class="card-header"><h3>Profilo Aziendale (${esc(c.name)})</h3></div>
          <form id="compForm" style="display:flex;flex-direction:column;gap:10px">
            <label class="field"><span>Ragione Sociale</span><input name="name" value="${esc(c.name)}"></label>
            <label class="field"><span>Partita IVA (necessaria per riconoscere Vendite vs Acquisti XML)</span><input name="vat_number" value="${esc(c.vat_number || '')}" placeholder="01234567890"></label>
            <label class="field"><span>Regime IVA</span><select name="vat_regime"><option value="quarterly" ${c.vat_regime === 'quarterly' ? 'selected' : ''}>Trimestrale</option><option value="monthly" ${c.vat_regime === 'monthly' ? 'selected' : ''}>Mensile</option></select></label>
            <label class="field"><span>Soglia Alert Margine Basso (%)</span><input name="low_margin_threshold_pct" type="number" step="0.5" value="${c.low_margin_threshold_pct}"></label>
            <label class="field"><span>Percorso Vault Obsidian Separato</span><input name="obsidian_vault_path" value="${esc(c.obsidian_vault_path || '')}"></label>
            <div style="display:flex;gap:8px"><button class="btn btn-primary" type="submit">Salva Profilo</button><a class="btn btn-secondary" href="/api/company/backup" id="backupLink">⬇ Backup JSON</a></div>
          </form>
        </div>

        <div class="card"><div class="card-header"><h3>Utenti, Ruoli & Commercialista (RBAC)</h3></div>
          <div class="table-wrap" style="margin-bottom:12px"><table><thead><tr><th>Nome</th><th>Email</th><th>Ruolo</th></tr></thead><tbody>
            ${prof.users.map((u) => `<tr><td>${esc(u.full_name)}</td><td>${esc(u.email)}</td><td><code>${esc(u.role)}</code></td></tr>`).join('')}
          </tbody></table></div>
          <form id="inviteForm" class="grid-2">
            <input class="control-select" name="full_name" placeholder="Nome utente" required>
            <input class="control-select" name="email" type="email" placeholder="email@studio.it" required>
            <input class="control-select" name="password" type="password" minlength="8" placeholder="Password temp." required>
            <select class="control-select" name="role"><option value="accountant">Commercialista</option><option value="manager">Manager</option><option value="staff">Collaboratore</option></select>
            <div style="grid-column:1/-1"><button class="btn btn-secondary btn-sm" type="submit">Invita / Aggiungi Utente</button></div>
          </form>
        </div>
      </div>

      <div class="card"><div class="card-header"><h3>Audit Log Operazioni & Sicurezza</h3></div>
        <div class="table-wrap"><table><thead><tr><th>Data/Ora</th><th>Utente</th><th>Azione</th><th>Entità</th></tr></thead><tbody>
          ${logs.logs.map((l) => `<tr><td>${esc(l.created_at.slice(0, 19).replace('T', ' '))}</td><td>${esc(l.user_email)}</td><td><code>${esc(l.action)}</code></td><td>${esc(l.entity_type || '')} ${esc(l.entity_id || '')}</td></tr>`).join('')}
        </tbody></table></div>
      </div>
    `;

    $('jumpAdeBtn')?.addEventListener('click', () => renderView('vat'));
    $('jumpNotifBtn')?.addEventListener('click', () => renderView('alerts'));
    $('compForm').addEventListener('submit', async (e) => {
      e.preventDefault();
      const fd = Object.fromEntries(new FormData(e.target).entries());
      fd.low_margin_threshold_pct = Number(fd.low_margin_threshold_pct);
      await api('/api/company/profile', { method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(fd) });
      toast('Profilo aziendale aggiornato.');
      const me = await api('/api/auth/me');
      setSession(me);
    });
    $('inviteForm').addEventListener('submit', async (e) => {
      e.preventDefault();
      const fd = Object.fromEntries(new FormData(e.target).entries());
      await api('/api/company/users', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(fd) });
      toast('Utente aggiunto con ruolo ' + fd.role);
      viewSettings();
    });
  }

  // Bind shell events
  $('authTabLogin').addEventListener('click', () => {
    $('authTabLogin').classList.add('active'); $('authTabRegister').classList.remove('active');
    $('loginForm').classList.remove('hidden'); $('registerForm').classList.add('hidden');
  });
  $('authTabRegister').addEventListener('click', () => {
    $('authTabRegister').classList.add('active'); $('authTabLogin').classList.remove('active');
    $('registerForm').classList.remove('hidden'); $('loginForm').classList.add('hidden');
  });

  $('loginForm').addEventListener('submit', async (e) => {
    e.preventDefault();
    $('authError').classList.add('hidden');
    try {
      const data = await api('/api/auth/login', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ email: $('loginEmail').value, password: $('loginPassword').value }),
      });
      setSession(data);
    } catch (err) {
      $('authError').textContent = err.message;
      $('authError').classList.remove('hidden');
    }
  });

  $('registerForm').addEventListener('submit', async (e) => {
    e.preventDefault();
    $('authError').classList.add('hidden');
    try {
      const data = await api('/api/auth/register-company', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          full_name: $('regFullName').value,
          email: $('regEmail').value,
          password: $('regPassword').value,
          company_name: $('regCompanyName').value,
          vat_number: $('regVat').value || null,
          vat_regime: $('regVatRegime').value,
          gdpr_consent: $('regGdpr').checked,
        }),
      });
      setSession(data);
    } catch (err) {
      $('authError').textContent = err.message;
      $('authError').classList.remove('hidden');
    }
  });

  $('logoutBtn').addEventListener('click', async () => {
    await api('/api/auth/logout', { method: 'POST' }).catch(() => {});
    logoutLocal();
  });

  document.querySelectorAll('.nav-item').forEach((btn) => {
    btn.addEventListener('click', () => renderView(btn.dataset.view));
  });

  $('globalUnitSelect').addEventListener('change', (e) => { state.selectedUnitId = e.target.value; renderView(state.currentView); });
  $('globalYearSelect').addEventListener('change', (e) => { state.selectedYear = Number(e.target.value); renderView(state.currentView); });
  $('alertsBellBtn').addEventListener('click', () => renderView('alerts'));
  $('exportExcelBtn').addEventListener('click', () => window.open(`/api/analytics/export/excel?year=${state.selectedYear}`, '_blank'));
  $('exportPdfBtn').addEventListener('click', () => window.open(`/api/analytics/export/pdf?year=${state.selectedYear}`, '_blank'));
  $('mobileMenuBtn').addEventListener('click', () => { $('sidebar').classList.toggle('open'); $('sidebarBackdrop').classList.toggle('hidden'); });
  $('sidebarBackdrop').addEventListener('click', () => { $('sidebar').classList.remove('open'); $('sidebarBackdrop').classList.add('hidden'); });

  // PWA & Desktop Install / Download Modal
  let deferredInstallPrompt = null;
  const openInstallModal = () => $('installModal')?.classList.remove('hidden');
  const closeInstallModal = () => $('installModal')?.classList.add('hidden');

  $('installDesktopBtn')?.addEventListener('click', openInstallModal);
  $('authInstallBtn')?.addEventListener('click', openInstallModal);
  $('closeInstallModalBtn')?.addEventListener('click', closeInstallModal);
  $('installModal')?.addEventListener('click', (e) => {
    if (e.target === $('installModal')) closeInstallModal();
  });
  document.addEventListener('keydown', (e) => {
    if (e.key === 'Escape' && $('installModal') && !$('installModal').classList.contains('hidden')) {
      closeInstallModal();
    }
  });

  window.addEventListener('beforeinstallprompt', (e) => {
    e.preventDefault();
    deferredInstallPrompt = e;
    $('pwaPromptBtn')?.classList.remove('hidden');
  });
  $('pwaPromptBtn')?.addEventListener('click', async () => {
    if (!deferredInstallPrompt) return;
    deferredInstallPrompt.prompt();
    const choice = await deferredInstallPrompt.userChoice.catch(() => ({ outcome: 'dismissed' }));
    if (choice.outcome === 'accepted') toast('PMI Control Platform installata come Web App!');
    deferredInstallPrompt = null;
    $('pwaPromptBtn')?.classList.add('hidden');
  });
  window.addEventListener('appinstalled', () => {
    toast('Web App installata sul dispositivo!');
    $('pwaPromptBtn')?.classList.add('hidden');
  });

  if ('serviceWorker' in navigator) {
    window.addEventListener('load', () => {
      navigator.serviceWorker.register('/sw.js').catch(() => {});
    });
  }

  // Bootstrap existing session
  (async () => {
    try {
      const me = await api('/api/auth/me');
      setSession(me);
    } catch {
      logoutLocal();
    }
  })();
})();
