/* ValuationIA • B3 — Portfolio Consolidator (Investidor10-style) */
(function () {
  'use strict';

  const { parsePt, fmtMoney, fmtPct, fmtNum, escapeHtml: coreEsc, sanitizeHttpUrl, sanitizeImageUrl, sanitizeCssColor, sanitizeCssToken, mdToHtml, copyTextToClipboard } = window.ValuationCore;
  const esc = (s) => (typeof coreEsc === 'function'
    ? coreEsc(s)
    : String(s ?? '').replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;').replace(/'/g, '&#39;'));
  const toast = (m) => (window.ValuationApp ? window.ValuationApp.showToast(m) : console.log(m));

  const pfState = {
    dashboard: null,
    activeTab: 'assets',
    expandedGroups: new Set(),
    privacy: false,
    pendingB3File: null,
    lastWebPrompt: '',
    acTimer: null,
    lookupSeq: 0,
    dashSeq: 0,
    autoFilledPrice: false,
    evoPeriod: '12m',
    evoType: 'all',
    allocType: 'all',
    fiiChartMode: 'type',
    divPeriod: '12m',
    upDivFilter: 'all',
    rentPeriod: 'all',
    rentType: 'all',
    rentBenchmarks: new Set(['cdi', 'ipca']),
    rentExpandedKpis: new Set(),
    rentChartCtx: null,
    chartPayloads: { evo: [], div: [] },
    upcomingBgRefreshed: false
  };

  const PF_CACHE_KEY = 'b3_pf_dash_cache_v1';
  const PF_CACHE_TTL_MS = 10 * 60 * 1000; // 10 min

  function getCurrentUid() {
    if (!window.ValuationAuth || typeof window.ValuationAuth.getState !== 'function') return '';
    const st = window.ValuationAuth.getState();
    return st && st.authenticated && st.user && st.user.id ? String(st.user.id) : '';
  }

  function readCachedDash(uid) {
    if (!uid) return null;
    try {
      const raw = window.sessionStorage.getItem(PF_CACHE_KEY);
      if (!raw) return null;
      const parsed = JSON.parse(raw);
      if (!parsed || parsed.uid !== uid || !parsed.dash) return null;
      if ((Date.now() - Number(parsed.ts || 0)) > PF_CACHE_TTL_MS) return null;
      return parsed.dash;
    } catch {
      return null;
    }
  }

  function writeCachedDash(uid, dash) {
    if (!uid || !dash) return;
    try {
      window.sessionStorage.setItem(PF_CACHE_KEY, JSON.stringify({ uid, ts: Date.now(), dash }));
    } catch {}
  }

  function clearCachedDash() {
    try {
      window.sessionStorage.removeItem(PF_CACHE_KEY);
    } catch {}
  }

  function setSkeletonVisible(visible) {
    const sk = el('pfLoadingSkeleton');
    if (sk) sk.classList.toggle('hidden', !visible);
  }

  async function refreshUpcomingInBackground(seqSnapshot, uid) {
    if (pfState.upcomingBgRefreshed) return;
    pfState.upcomingBgRefreshed = true;
    try {
      const resp = await fetch('/api/portfolio/dividends/upcoming');
      if (!resp.ok || seqSnapshot !== pfState.dashSeq) return;
      if (getCurrentUid() !== uid) return;
      const r = await resp.json().catch(() => null);
      if (r && r.ok && pfState.dashboard) {
        pfState.dashboard.upcomingDividends = r.upcomingDividends || [];
        pfState.dashboard.upcomingDividendsSummary = r.upcomingDividendsSummary || {};
        pfState.dashboard.upcomingDividendsStale = false;
        renderUpcomingDivTable();
        writeCachedDash(uid, pfState.dashboard);
      }
    } catch {}
  }

  function fmtBrDate(iso) {
    const s = String(iso || '').trim().slice(0, 10);
    if (!/^\d{4}-\d{2}-\d{2}$/.test(s)) return '—';
    const [y, m, d] = s.split('-');
    return `${d}/${m}/${y}`;
  }

  function fmtUnitDiv(val) {
    const n = Number(val);
    if (!Number.isFinite(n) || n <= 0) return '—';
    const dec = (Math.abs(n * 100 - Math.round(n * 100)) < 1e-4) ? 2 : 4;
    return 'R$ ' + n.toLocaleString('pt-BR', { minimumFractionDigits: dec, maximumFractionDigits: dec });
  }

  const ASSET_CLASS_DISPLAY = {
    acao: 'Ação',
    fii: 'FII',
    etf: 'ETF',
    bdr: 'BDR',
    renda_fixa: 'Renda Fixa',
    cripto: 'Cripto'
  };

  function fmtAssetClass(ac) {
    const key = String(ac || '').trim().toLowerCase();
    if (Object.hasOwn(ASSET_CLASS_DISPLAY, key)) return ASSET_CLASS_DISPLAY[key];
    return key
      .replace(/_/g, ' ')
      .replace(/\b\w/g, (ch) => ch.toUpperCase()) || '—';
  }

  const ICON_EDIT = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M12 20h9"/><path d="M16.5 3.5a2.12 2.12 0 1 1 3 3L7 19l-4 1 1-4Z"/></svg>';
  const ICON_TRASH = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polyline points="3 6 5 6 21 6"/><path d="M19 6l-1 14a2 2 0 0 1-2 2H8a2 2 0 0 1-2-2L5 6"/><path d="M10 11v6M14 11v6"/><path d="M9 6V4a1 1 0 0 1 1-1h4a1 1 0 0 1 1 1v2"/></svg>';
  const ICON_EYE = '<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M2 12s3.5-7 10-7 10 7 10 7-3.5 7-10 7-10-7-10-7Z"/><circle cx="12" cy="12" r="3"/></svg>';
  const ICON_EYE_OFF = '<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M9.88 9.88a3 3 0 1 0 4.24 4.24"/><path d="M10.73 5.08A10.43 10.43 0 0 1 12 5c7 0 10 7 10 7a13.16 13.16 0 0 1-1.67 2.68"/><path d="M6.61 6.61A13.526 13.526 0 0 0 2 12s3 7 10 7a9.74 9.74 0 0 0 5.39-1.61"/><line x1="2" x2="22" y1="2" y2="22"/></svg>';

  function fmtQty(raw) {
    const q = Number(raw);
    if (!Number.isFinite(q)) return '0';
    if (Math.abs(q - Math.round(q)) < 1e-10) return fmtNum(q, 0);
    const maxDec = Math.abs(q) > 0 && Math.abs(q) < 1e-6 ? 10 : 8;
    return q.toLocaleString('pt-BR', { minimumFractionDigits: 0, maximumFractionDigits: maxDec });
  }

  function fmtQtyInput(raw) {
    const q = Number(raw);
    if (!Number.isFinite(q) || q === 0) return '1';
    if (Math.abs(q - Math.round(q)) < 1e-10) return String(Math.round(q));
    return q.toFixed(10).replace(/\.?0+$/, '').replace('.', ',');
  }

  function fmtPriceInput(raw) {
    const n = Number(raw);
    if (!Number.isFinite(n)) return '';
    return fmtNum(n, Math.abs(n) > 0 && Math.abs(n) < 1 ? 4 : 2);
  }

  const GROUP_META = [
    {
      key: 'acao',
      label: 'Ações',
      targetKey: 'acao',
      fixed: false,
      icon: '<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><path d="M12 3l8 4v6c0 5-3.5 7.5-8 9-4.5-1.5-8-4-8-9V7l8-4z"/><path d="M9.5 14.5c0 1 .9 1.5 2.5 1.5s2.5-.6 2.5-1.6c0-2.4-5-1.4-5-3.8 0-1 .9-1.6 2.5-1.6s2.3.5 2.4 1.4"/><path d="M12 7.5v9"/></svg>'
    },
    {
      key: 'fii',
      label: 'FIIs',
      targetKey: 'fii',
      fixed: false,
      icon: '<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><rect x="4" y="3" width="10" height="18" rx="1.5"/><path d="M14 9h6v12h-6"/><path d="M8 7h2M8 11h2M8 15h2M17 13h1M17 17h1"/><path d="M2 21h20"/></svg>'
    },
    {
      key: 'etf',
      label: 'ETFs',
      targetKey: 'etf',
      fixed: false,
      icon: '<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="9"/><path d="M3.6 9h16.8M3.6 15h16.8"/><path d="M12 3a13.5 13.5 0 0 1 0 18M12 3a13.5 13.5 0 0 0 0 18"/></svg>'
    },
    {
      key: 'bdr',
      label: 'BDRs',
      targetKey: 'bdr',
      fixed: false,
      icon: '<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="5" width="18" height="14" rx="2"/><path d="M3 10h18M7 15h4"/></svg>'
    },
    {
      key: 'tesouro_direto',
      label: 'Tesouro Direto',
      targetKey: 'renda_fixa',
      fixed: true,
      icon: '<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><path d="M3 10l9-6 9 6"/><path d="M5 10v8M9 10v8M15 10v8M19 10v8"/><path d="M3 18h18M2 21h20"/></svg>'
    },
    {
      key: 'renda_fixa',
      label: 'Renda Fixa',
      targetKey: 'renda_fixa',
      fixed: true,
      icon: '<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><path d="M14 2v6h6M8 13h8M8 17h5"/></svg>'
    },
    {
      key: 'cripto',
      label: 'Criptomoedas',
      targetKey: 'cripto',
      fixed: false,
      icon: '<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><polygon points="12 2 20 7 20 17 12 22 4 17 4 7 12 2"/><path d="M9.5 10.5l2.5-2 2.5 2-2.5 2-2.5-2zM9.5 13.5l2.5 2 2.5-2"/></svg>'
    }
  ];

  function getHoldingGroupKey(h) {
    if (h.assetClass === 'renda_fixa') {
      const hay = `${h.ticker || ''} ${h.name || ''}`.toUpperCase();
      if (h.marketSource === 'tesouro_direto' || hay.includes('TESOURO')) {
        return 'tesouro_direto';
      }
      return 'renda_fixa';
    }
    return h.assetClass || 'acao';
  }

  function el(id) { return document.getElementById(id); }

  function fmtCompactBRL(v) {
    const n = Number(v) || 0;
    const abs = Math.abs(n);
    const sign = n < 0 ? '-' : '';
    if (abs >= 1_000_000) return `${sign}R$ ${(abs / 1_000_000).toLocaleString('pt-BR', { maximumFractionDigits: 1 })}M`;
    if (abs >= 1_000) return `${sign}R$ ${(abs / 1_000).toLocaleString('pt-BR', { maximumFractionDigits: abs >= 10_000 ? 0 : 1 })}K`;
    return `${sign}R$ ${Math.round(abs)}`;
  }

  function niceAxisMax(val) {
    if (!Number.isFinite(val) || val <= 0) return 1000;
    const mag = Math.pow(10, Math.floor(Math.log10(val)));
    const norm = val / mag;
    let nice = 1;
    if (norm <= 1) nice = 1;
    else if (norm <= 2) nice = 2;
    else if (norm <= 2.5) nice = 2.5;
    else if (norm <= 4) nice = 4;
    else if (norm <= 5) nice = 5;
    else if (norm <= 8) nice = 8;
    else nice = 10;
    return nice * mag;
  }

  function renderSparklineSvg(points, isPos, gradId) {
    const arr = Array.isArray(points) && points.length >= 2 ? points.map(Number).filter(Number.isFinite) : [0, 0];
    const pts = arr.length >= 2 ? arr : [0, 0];
    const w = 104, h = 28, padX = 3, padY = 4;
    const minV = Math.min(...pts);
    const maxV = Math.max(...pts);
    const range = maxV - minV || 1;
    const stroke = isPos ? '#10b981' : '#ef4444';
    const coords = pts.map((v, i) => {
      const x = padX + (i / (pts.length - 1)) * (w - padX * 2 - 4);
      const y = padY + (1 - (v - minV) / range) * (h - padY * 2);
      return [x, y];
    });
    const linePath = coords.map((c, i) => `${i === 0 ? 'M' : 'L'}${c[0].toFixed(1)},${c[1].toFixed(1)}`).join(' ');
    const areaPath = `${linePath} L${coords[coords.length - 1][0].toFixed(1)},${h} L${coords[0][0].toFixed(1)},${h} Z`;
    const last = coords[coords.length - 1];
    return `
      <svg viewBox="0 0 ${w} ${h}" preserveAspectRatio="none">
        <defs>
          <linearGradient id="${esc(gradId)}" x1="0" y1="0" x2="0" y2="1">
            <stop offset="0%" stop-color="${stroke}" stop-opacity="0.28"/>
            <stop offset="100%" stop-color="${stroke}" stop-opacity="0.02"/>
          </linearGradient>
        </defs>
        <path d="${areaPath}" fill="url(#${esc(gradId)})"/>
        <path d="${linePath}" fill="none" stroke="${stroke}" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"/>
        <circle cx="${last[0].toFixed(1)}" cy="${last[1].toFixed(1)}" r="2.7" fill="#121722" stroke="${stroke}" stroke-width="1.6"/>
      </svg>
    `;
  }

  function renderDonutChart(containerId, items, emptyText, opts = {}) {
    const wrap = el(containerId);
    if (!wrap) return;
    if (!items || items.length === 0) {
      wrap.innerHTML = `<div class="muted-note" style="padding:28px;text-align:center;">${esc(emptyText)}</div>`;
      return;
    }
    const maxSlices = opts.maxSlices || 10;
    const top = items.slice(0, maxSlices);
    if (items.length > maxSlices) {
      const restVal = items.slice(maxSlices).reduce((a, b) => a + Number(b.value || 0), 0);
      const restPct = items.slice(maxSlices).reduce((a, b) => a + Number(b.pct || 0), 0);
      top.push({ label: 'Outros', value: restVal, pct: restPct, color: '#64748b' });
    }
    const r = 64;
    const circ = 2 * Math.PI * r;
    let offset = 0;
    const total = top.reduce((a, b) => a + Number(b.value || 0), 0) || 1;
    const slices = top.map(it => {
      const frac = Math.max(0, Number(it.value || 0) / total);
      const dash = frac * circ;
      const lbl = it.name && it.name !== it.label ? `${it.label} (${it.name})` : it.label;
      const safeClr = sanitizeCssColor(it.color, '#64748b');
      const tipJson = JSON.stringify({ l: lbl, v: fmtMoney(it.value), p: fmtPct(it.pct), c: safeClr });
      const seg = `<circle class="pf-donut-slice" r="${r}" cx="90" cy="90" fill="transparent" stroke="${esc(safeClr)}" stroke-width="30" stroke-dasharray="${(dash + 0.35).toFixed(2)} ${circ.toFixed(2)}" stroke-dashoffset="${(-offset).toFixed(2)}" data-tt-kind="donut" data-tt-payload="${esc(tipJson)}"></circle>`;
      offset += dash;
      return seg;
    }).join('');

    const legend = top.map(it => {
      const lbl = it.name && it.name !== it.label ? `${it.label} (${it.name})` : it.label;
      const safeClr = sanitizeCssColor(it.color, '#64748b');
      const tipJson = JSON.stringify({ l: lbl, v: fmtMoney(it.value), p: fmtPct(it.pct), c: safeClr });
      return `
        <div class="pf-legend-row" data-tt-kind="donut" data-tt-payload="${esc(tipJson)}" title="${esc(it.name || it.label)}">
          <span class="pf-legend-left"><span class="pf-dot" style="background:${esc(safeClr)}"></span><span style="overflow:hidden;text-overflow:ellipsis;">${esc(it.label)}</span></span>
          <span class="pf-legend-val">${fmtPct(it.pct)}</span>
        </div>
      `;
    }).join('');

    wrap.innerHTML = `
      <svg class="pf-donut-svg" viewBox="0 0 180 180" width="186" height="186">
        <circle r="${r}" cx="90" cy="90" fill="transparent" stroke="#182235" stroke-width="30"></circle>
        <g transform="rotate(-90 90 90)">${slices}</g>
      </svg>
      <div class="pf-legend">${legend}</div>
    `;
  }

  function renderAllocationChart() {
    if (!pfState.dashboard) return;
    const typeKey = pfState.allocType || 'all';
    if (typeKey === 'all') {
      const data = pfState.dashboard.allocationByGroup || pfState.dashboard.allocationByClass || [];
      renderDonutChart('pfChartClass', data, 'Adicione ativos para ver a distribuição por tipo.');
    } else {
      const map = pfState.dashboard.allocationAssetsByGroup || {};
      const data = map[typeKey] || [];
      renderDonutChart('pfChartClass', data, 'Nenhum ativo nesta classe no momento.', { maxSlices: 12 });
    }
  }

  function renderStockSegmentChart() {
    if (!pfState.dashboard) return;
    renderDonutChart(
      'pfChartStockSeg',
      pfState.dashboard.allocationStocksBySegment || [],
      'Nenhuma ação na carteira para exibir distribuição por segmento.'
    );
  }

  function renderFiiChart() {
    if (!pfState.dashboard) return;
    const mode = pfState.fiiChartMode || 'type';
    const data = mode === 'segment'
      ? (pfState.dashboard.allocationFiisBySegment || [])
      : (pfState.dashboard.allocationFiisByType || []);
    const emptyMsg = 'Nenhum FII na carteira para exibir distribuição.';
    renderDonutChart('pfChartFiiDist', data, emptyMsg);
  }

  function renderMonthlyDividendsChart() {
    const wrap = el('pfChartDividends');
    const legWrap = el('pfDivLegend');
    if (!wrap || !pfState.dashboard) return;
    let monthly = pfState.dashboard.monthlyDividends || pfState.dashboard.monthlyDividends12m || [];
    const period = pfState.divPeriod || '12m';
    if (period === '6m') monthly = monthly.slice(-6);
    else if (period === '12m') monthly = monthly.slice(-12);
    else if (period === '24m') monthly = monthly.slice(-24);

    const segs = [
      { k: 'acao', label: 'Ações', c: '#fde68a' },
      { k: 'fii', label: 'FIIs', c: '#34d399' },
      { k: 'etf', label: 'ETFs', c: '#d8b4fe' },
      { k: 'bdr', label: 'BDRs', c: '#fb923c' },
      { k: 'outros', label: 'Outros', c: '#94a3b8' }
    ];
    if (legWrap) {
      const activeSegs = segs.filter(s => monthly.some(m => (m[s.k] || 0) > 0));
      legWrap.innerHTML = (activeSegs.length ? activeSegs : segs.slice(0, 2))
        .map(s => `<span class="pf-evo-leg-item"><span class="pf-dot" style="background:${s.c}"></span>${esc(s.label)}</span>`)
        .join('');
    }
    if (monthly.length === 0 || monthly.every(m => m.total <= 0)) {
      wrap.innerHTML = '<div class="muted-note" style="padding:36px;text-align:center;">Sem proventos registrados neste período. Use "Sincronizar Proventos (Yahoo)" ou importe da B3.</div>';
      return;
    }
    const maxRaw = Math.max(...monthly.map(m => m.total), 1);
    const maxV = niceAxisMax(maxRaw * 1.08);
    const n = monthly.length;
    const rotateLabels = n > 14;
    const showTopValues = n <= 18;
    const labelEvery = n > 36 ? 3 : (n > 24 ? 2 : 1);
    const w = 980, h = rotateLabels ? 210 : 195, padL = 56, padR = 16, padT = 18, padB = rotateLabels ? 44 : 34;
    const iw = w - padL - padR;
    const ih = h - padT - padB;
    const baseLine = padT + ih;
    const gap = iw / n;
    const barW = Math.min(44, Math.max(8, gap * 0.6));

    const gridLines = [0, 0.25, 0.5, 0.75, 1].map(frac => {
      const y = baseLine - frac * ih;
      const v = frac * maxV;
      return `<line x1="${padL}" y1="${y.toFixed(1)}" x2="${w - padR}" y2="${y.toFixed(1)}" stroke="rgba(148,163,184,0.12)" stroke-width="1"/>
        <text class="pf-money" x="${padL - 8}" y="${(y + 3.5).toFixed(1)}" text-anchor="end" fill="#8b9bb4" font-size="10">${esc(fmtMoney(v).replace(',00', ''))}</text>`;
    }).join('');

    pfState.chartPayloads.div = [];
    const bars = monthly.map((m, i) => {
      const x = padL + i * gap + (gap - barW) / 2;
      let y = baseLine;
      const rects = segs.map(s => {
        const v = m[s.k] || 0;
        if (v <= 0) return '';
        const bh = Math.max(2, (v / maxV) * ih);
        y -= bh;
        return `<rect x="${x.toFixed(1)}" y="${y.toFixed(1)}" width="${barW.toFixed(1)}" height="${bh.toFixed(1)}" fill="${s.c}" rx="1.5"></rect>`;
      }).join('');
      const topLbl = (showTopValues && m.total > 0)
        ? `<text class="pf-money" x="${(x + barW / 2).toFixed(1)}" y="${Math.max(11, y - 5).toFixed(1)}" text-anchor="middle" fill="#cbd5e1" font-size="${n > 14 ? '9' : '10'}" font-weight="600">${fmtNum(m.total, 0)}</text>`
        : '';
      const showLbl = i % labelEvery === 0 || i === n - 1;
      const lx = x + barW / 2;
      const lblHtml = showLbl
        ? (rotateLabels
          ? `<text x="${lx.toFixed(1)}" y="${(baseLine + 12).toFixed(1)}" text-anchor="end" transform="rotate(-38 ${lx.toFixed(1)} ${(baseLine + 12).toFixed(1)})" fill="#94a3b8" font-size="10">${esc(m.label)}</text>`
          : `<text x="${lx.toFixed(1)}" y="${h - 10}" text-anchor="middle" fill="#94a3b8" font-size="10.5">${esc(m.label)}</text>`)
        : '';
      const ttIdx = pfState.chartPayloads.div.length;
      pfState.chartPayloads.div.push({
        label: m.label, total: Number(m.total) || 0, acao: Number(m.acao) || 0,
        fii: Number(m.fii) || 0, etf: Number(m.etf) || 0, bdr: Number(m.bdr) || 0, outros: Number(m.outros) || 0
      });
      return `<g class="pf-bar-hit" data-tt-kind="div" data-tt-payload="${ttIdx}">
        <rect x="${(padL + i * gap).toFixed(1)}" y="${padT}" width="${gap.toFixed(1)}" height="${ih}" fill="transparent"></rect>
        ${rects}${topLbl}
      </g>${lblHtml}`;
    }).join('');

    wrap.innerHTML = `<svg viewBox="0 0 ${w} ${h}" width="100%" height="${h}">${gridLines}${bars}</svg>`;
  }

  function renderEvolutionChart() {
    const wrap = el('pfChartEvolution');
    if (!wrap || !pfState.dashboard) return;
    const byGroup = pfState.dashboard.evolutionByGroup || {};
    const typeKey = pfState.evoType || 'all';
    let series = byGroup[typeKey] || (typeKey === 'all' ? (pfState.dashboard.evolution12m || []) : []);
    if (!series || series.length === 0 || series.every(e => (e.equity || 0) <= 0 && (e.invested || 0) <= 0)) {
      wrap.innerHTML = '<div class="muted-note" style="padding:36px;text-align:center;">Sem histórico para o filtro selecionado.</div>';
      return;
    }

    const period = pfState.evoPeriod || '12m';
    if (period === '6m') series = series.slice(-6);
    else if (period === '12m') series = series.slice(-12);
    else if (period === '24m') series = series.slice(-24);

    const hasLoss = series.some(e => (Number(e.equity) || 0) < (Number(e.invested) || 0) - 0.5);
    const maxRaw = Math.max(...series.map(e => Math.max(Number(e.equity) || 0, Number(e.invested) || 0)), 1);
    const maxV = niceAxisMax(maxRaw * 1.06);

    const w = 680, h = 232, padL = 56, padR = 14, padT = 12, padB = 40;
    const iw = w - padL - padR;
    const ih = h - padT - padB;
    const baseLine = padT + ih;
    const n = series.length;
    const step = iw / n;
    const barW = Math.min(34, Math.max(6, step * 0.64));
    const labelEvery = n > 28 ? 3 : (n > 18 ? 2 : 1);

    const steps = 4;
    const gridLines = [];
    for (let i = 0; i <= steps; i++) {
      const frac = i / steps;
      const y = baseLine - frac * ih;
      gridLines.push(
        `<line x1="${padL}" y1="${y.toFixed(1)}" x2="${w - padR}" y2="${y.toFixed(1)}" stroke="rgba(148,163,184,0.13)" stroke-width="1"/>` +
        `<text class="pf-money" x="${padL - 8}" y="${(y + 3.5).toFixed(1)}" text-anchor="end" fill="#8b9bb4" font-size="10">${esc(fmtCompactBRL(frac * maxV))}</text>`
      );
    }

    pfState.chartPayloads.evo = [];
    const bars = series.map((e, i) => {
      const inv = Math.max(0, Number(e.invested) || 0);
      const eq = Math.max(0, Number(e.equity) || 0);
      const diff = eq - inv;
      const x = padL + i * step + (step - barW) / 2;

      let rects = '';
      if (diff >= 0) {
        const invH = (inv / maxV) * ih;
        const gainH = (diff / maxV) * ih;
        const yInv = baseLine - invH;
        const yEq = yInv - gainH;
        if (invH > 0.3) {
          rects += `<rect x="${x.toFixed(1)}" y="${yInv.toFixed(1)}" width="${barW.toFixed(1)}" height="${invH.toFixed(1)}" fill="#27b875" rx="${gainH > 0.5 ? '0' : '3'}"></rect>`;
        }
        if (gainH > 0.3) {
          rects += `<rect x="${x.toFixed(1)}" y="${yEq.toFixed(1)}" width="${barW.toFixed(1)}" height="${Math.max(1.5, gainH).toFixed(1)}" fill="#9ef0c0" rx="3"></rect>`;
        }
      } else {
        const eqH = (eq / maxV) * ih;
        const lossH = (Math.abs(diff) / maxV) * ih;
        const yEq = baseLine - eqH;
        const yInv = yEq - lossH;
        if (eqH > 0.3) {
          rects += `<rect x="${x.toFixed(1)}" y="${yEq.toFixed(1)}" width="${barW.toFixed(1)}" height="${eqH.toFixed(1)}" fill="#27b875"></rect>`;
        }
        if (lossH > 0.3) {
          rects += `<rect x="${x.toFixed(1)}" y="${yInv.toFixed(1)}" width="${barW.toFixed(1)}" height="${Math.max(1.5, lossH).toFixed(1)}" fill="rgba(248,113,113,0.75)" rx="3"></rect>`;
        }
      }

      const showLbl = i % labelEvery === 0 || i === n - 1;
      const lx = x + barW / 2;
      const ly = baseLine + 12;
      const lblHtml = showLbl
        ? `<text x="${lx.toFixed(1)}" y="${ly.toFixed(1)}" text-anchor="end" transform="rotate(-38 ${lx.toFixed(1)} ${ly.toFixed(1)})" fill="#94a3b8" font-size="10">${esc(e.label)}</text>`
        : '';

      const ttIdx = pfState.chartPayloads.evo.length;
      pfState.chartPayloads.evo.push({ label: e.label, inv, eq, diff });
      return `<g class="pf-bar-hit" data-tt-kind="evo" data-tt-payload="${ttIdx}">
        <rect x="${(padL + i * step).toFixed(1)}" y="${padT}" width="${step.toFixed(1)}" height="${ih}" fill="transparent"></rect>
        ${rects}
      </g>${lblHtml}`;
    }).join('');

    const legendHtml = `
      <div class="pf-evo-legend">
        <span class="pf-evo-leg-item"><span class="pf-evo-swatch" style="background:#27b875"></span>Valor aplicado</span>
        <span class="pf-evo-leg-item"><span class="pf-evo-swatch" style="background:#9ef0c0"></span>Ganho de Capital</span>
        ${hasLoss ? '<span class="pf-evo-leg-item"><span class="pf-evo-swatch" style="background:rgba(248,113,113,0.75)"></span>Desvalorização</span>' : ''}
      </div>
    `;

    wrap.innerHTML = `${legendHtml}<svg viewBox="0 0 ${w} ${h}" width="100%" height="${h}">${gridLines.join('')}${bars}</svg>`;
  }

  function populateChartTypeSelects(dash) {
    const groups = (dash.allocationByGroup || dash.allocationByClass || []);
    const optionsHtml = `<option value="all">Todos os tipos</option>` + groups.map(g => {
      const k = g.key || g.label;
      return `<option value="${esc(k)}">${esc(g.label)}</option>`;
    }).join('');

    ['pfEvoType', 'pfAllocTypeFilter'].forEach(id => {
      const sel = el(id);
      if (!sel) return;
      const cur = id === 'pfEvoType' ? pfState.evoType : pfState.allocType;
      sel.innerHTML = optionsHtml;
      const exists = cur === 'all' || groups.some(g => (g.key || g.label) === cur);
      const next = exists ? cur : 'all';
      sel.value = next;
      if (id === 'pfEvoType') pfState.evoType = next;
      else pfState.allocType = next;
    });

    const rentSel = el('pfRentType');
    if (rentSel) {
      const byGroup = ((dash.profitability || {}).byGroup) || {};
      const rentKeys = GROUP_META.filter(m => byGroup[m.key]).map(m => ({ key: m.key, label: m.label }));
      rentSel.innerHTML = `<option value="all">Todos os tipos</option>` + rentKeys.map(g =>
        `<option value="${esc(g.key)}">${esc(g.label)}</option>`
      ).join('');
      const exists = pfState.rentType === 'all' || rentKeys.some(g => g.key === pfState.rentType);
      pfState.rentType = exists ? pfState.rentType : 'all';
      rentSel.value = pfState.rentType;
    }
  }

  const RENT_PORTFOLIO_COLOR = '#7aa2f7';
  const RENT_BENCH_ORDER = ['cdi', 'ipca', 'ifix', 'ibov', 'ivvb11'];

  function compoundBenchmark(benchObj, monthKeys) {
    const mMap = (benchObj && benchObj.monthlyReturns) || {};
    let factor = 1.0;
    for (const ym of monthKeys) {
      const v = Number(mMap[ym]);
      if (Number.isFinite(v)) {
        factor *= (1 + v / 100);
      }
    }
    return (factor - 1) * 100;
  }

  function formatBenchCmpSummary(retVal, cdiVal) {
    const spread = retVal - cdiVal;
    if (Math.abs(cdiVal) > 0.01 && cdiVal > 0) {
      const rel = ((retVal / cdiVal) - 1) * 100;
      if (Math.abs(rel) < 0.01) return 'Em linha com o CDI';
      return `${fmtPct(Math.abs(rel))} ${rel >= 0 ? 'acima' : 'abaixo'} do CDI`;
    }
    const sign = spread >= 0 ? '+' : '';
    return `${sign}${fmtNum(spread, 2)} p.p. vs CDI`;
  }

  function renderRentKpiCard(prefix, detailsId, retVal, benchValues, benchmarks) {
    const valEl = el(prefix);
    const cmpEl = el(`${prefix}Cmp`);
    const detEl = el(detailsId);
    if (valEl) {
      const cls = retVal > 0.005 ? 'pos' : (retVal < -0.005 ? 'neg' : 'flat');
      const arrow = retVal > 0.005 ? '↗' : (retVal < -0.005 ? '↘' : '→');
      valEl.className = `pf-rent-kpi-val ${cls}`;
      valEl.textContent = `${fmtPct(retVal)} ${arrow}`;
    }
    if (cmpEl) {
      const cdiVal = benchValues.cdi ?? 0;
      cmpEl.textContent = formatBenchCmpSummary(retVal, cdiVal);
    }
    if (detEl) {
      detEl.innerHTML = RENT_BENCH_ORDER.filter(k => benchmarks[k]).map(k => {
        const b = benchmarks[k];
        const bv = Number(benchValues[k] ?? 0);
        const spread = retVal - bv;
        const sCls = spread >= 0 ? 'txt-green' : 'txt-red';
        const sSign = spread >= 0 ? '+' : '';
        return `<div class="pf-rent-cmp-row">
          <span class="pf-rent-cmp-left"><span class="pf-dot" style="background:${esc(sanitizeCssColor(b.color, '#94a3b8'))}"></span>${esc(b.label)} (${fmtPct(bv)})</span>
          <span class="pf-rent-cmp-right ${sCls}">${sSign}${fmtNum(spread, 2)} p.p.</span>
        </div>`;
      }).join('');
    }
  }

  function nicePercentStep(range) {
    const raw = range / 5;
    if (raw <= 1) return 1;
    if (raw <= 2) return 2;
    if (raw <= 5) return 5;
    if (raw <= 10) return 10;
    if (raw <= 15) return 15;
    if (raw <= 20) return 20;
    if (raw <= 25) return 25;
    if (raw <= 50) return 50;
    if (raw <= 100) return 100;
    return Math.ceil(raw / 50) * 50;
  }

  function renderProfitabilityTab() {
    const dash = pfState.dashboard;
    if (!dash) return;
    const prof = dash.profitability || {};
    const benchmarks = prof.benchmarks || {};
    const byGroup = prof.byGroup || {};
    const groupKey = pfState.rentType || 'all';
    const groupData = byGroup[groupKey] || byGroup.all || { monthly: [], annual: [], summary: {}, baseLabel: '' };
    const scopeMeta = GROUP_META.find(m => m.key === groupKey);
    const scopeLabel = groupKey === 'all' ? 'Todos os tipos' : (scopeMeta ? scopeMeta.label : groupKey);
    const scopeEl = el('pfRentTableScope');
    if (scopeEl) scopeEl.textContent = scopeLabel;

    const monthly = groupData.monthly || [];
    const summary = groupData.summary || {};

    // 1) KPI cards (Total / 12M / Último mês)
    const allMonthKeys = monthly.map(m => m.month);
    const m12Keys = monthly.slice(-12).map(m => m.month);
    const lastKey = monthly.length ? [monthly[monthly.length - 1].month] : [];

    const totalBench = {};
    const b12Bench = {};
    const monthBench = {};
    RENT_BENCH_ORDER.forEach(k => {
      if (!benchmarks[k]) return;
      totalBench[k] = compoundBenchmark(benchmarks[k], allMonthKeys);
      b12Bench[k] = compoundBenchmark(benchmarks[k], m12Keys);
      monthBench[k] = compoundBenchmark(benchmarks[k], lastKey);
    });

    renderRentKpiCard('pfRentKpiTotal', 'pfRentKpiTotalDetails', Number(summary.totalPct || 0), totalBench, benchmarks);
    renderRentKpiCard('pfRentKpi12m', 'pfRentKpi12mDetails', Number(summary.twr12mPct || 0), b12Bench, benchmarks);
    renderRentKpiCard('pfRentKpiMonth', 'pfRentKpiMonthDetails', Number(summary.lastMonthPct || 0), monthBench, benchmarks);
    const mSub = el('pfRentKpiMonthSub');
    if (mSub) mSub.textContent = summary.lastMonthLabel ? `Rentabilidade (${summary.lastMonthLabel})` : 'Rentabilidade';

    // Sync expand states on KPI cards
    ['total', '12m', 'month'].forEach(key => {
      const open = pfState.rentExpandedKpis.has(key);
      const detId = key === 'total' ? 'pfRentKpiTotalDetails' : (key === '12m' ? 'pfRentKpi12mDetails' : 'pfRentKpiMonthDetails');
      const det = el(detId);
      const btn = document.querySelector(`[data-rent-kpi-toggle="${key}"]`);
      if (det) det.classList.toggle('hidden', !open);
      if (btn) btn.setAttribute('aria-expanded', open ? 'true' : 'false');
    });

    // 2) Clickable Legend
    const legWrap = el('pfRentLegend');
    if (legWrap) {
      const portBtn = `<button type="button" class="pf-rent-leg-btn active fixed" style="--leg-color:${RENT_PORTFOLIO_COLOR}" title="Rentabilidade ponderada pelo tempo (${esc(scopeLabel)})">
        <span class="pf-rent-leg-marker"></span><span>Rentabilidade</span>
      </button>`;
      const bBtns = RENT_BENCH_ORDER.filter(k => benchmarks[k]).map(k => {
        const b = benchmarks[k];
        const active = pfState.rentBenchmarks.has(k);
        return `<button type="button" class="pf-rent-leg-btn${active ? ' active' : ''}" data-bench-key="${esc(k)}" style="--leg-color:${esc(sanitizeCssColor(b.color, '#94a3b8'))}" title="Fonte: ${esc(b.source || k)} — clique para ${active ? 'ocultar' : 'exibir'}">
          <span class="pf-rent-leg-marker"></span><span>${esc(b.label)}</span>
        </button>`;
      }).join('');
      legWrap.innerHTML = portBtn + bBtns;
    }

    // 3) Multi-line SVG Chart
    const chartWrap = el('pfRentChart');
    if (chartWrap) {
      if (monthly.length === 0) {
        pfState.rentChartCtx = null;
        chartWrap.innerHTML = '<div class="muted-note" style="padding:36px;text-align:center;">Sem histórico de rentabilidade para o filtro selecionado.</div>';
      } else {
        const period = pfState.rentPeriod || 'all';
        let slice = monthly;
        let anchorLabel = groupData.baseLabel || '';
        let anchorQuota = 1.0;

        if (period === 'ytd') {
          const curYear = String(monthly[monthly.length - 1].month || '').slice(0, 4);
          const idxFirst = monthly.findIndex(m => String(m.month || '').startsWith(curYear));
          if (idxFirst > 0) {
            slice = monthly.slice(idxFirst);
            anchorLabel = monthly[idxFirst - 1].label;
            anchorQuota = Number(monthly[idxFirst - 1].quota) || 1.0;
          } else {
            slice = monthly.slice(Math.max(0, idxFirst));
          }
        } else {
          const mapN = { '6m': 6, '12m': 12, '24m': 24, '36m': 36, '60m': 60 };
          const nTake = mapN[period];
          if (nTake && monthly.length > nTake) {
            const startIdx = monthly.length - nTake;
            slice = monthly.slice(startIdx);
            anchorLabel = monthly[startIdx - 1].label;
            anchorQuota = Number(monthly[startIdx - 1].quota) || 1.0;
          }
        }

        const activeBenchKeys = RENT_BENCH_ORDER.filter(k => benchmarks[k] && pfState.rentBenchmarks.has(k));
        const seriesDefs = [
          { key: 'portfolio', label: `Rentabilidade (${scopeLabel})`, shortLabel: 'Rentabilidade', color: RENT_PORTFOLIO_COLOR, vals: [0] },
          ...activeBenchKeys.map(k => ({ key: k, label: benchmarks[k].label, shortLabel: benchmarks[k].label, color: benchmarks[k].color, vals: [0] }))
        ];
        const xLabels = [anchorLabel || slice[0].label];
        const benchFactors = {};
        activeBenchKeys.forEach(k => { benchFactors[k] = 1.0; });

        for (const m of slice) {
          xLabels.push(m.label);
          const q = Number(m.quota) || anchorQuota;
          seriesDefs[0].vals.push(anchorQuota > 0 ? ((q / anchorQuota) - 1) * 100 : 0);
          activeBenchKeys.forEach((k, idx) => {
            const mv = Number(((benchmarks[k].monthlyReturns) || {})[m.month]);
            if (Number.isFinite(mv)) benchFactors[k] *= (1 + mv / 100);
            seriesDefs[idx + 1].vals.push((benchFactors[k] - 1) * 100);
          });
        }

        const allVals = seriesDefs.flatMap(s => s.vals);
        let rawMin = Math.min(0, ...allVals);
        let rawMax = Math.max(0, ...allVals);
        if (Math.abs(rawMax - rawMin) < 1) { rawMin -= 2; rawMax += 2; }
        const stepY = nicePercentStep((rawMax - rawMin) * 1.15);
        const yMin = Math.floor(rawMin / stepY) * stepY;
        const yMax = Math.ceil(rawMax / stepY) * stepY;
        const ySpan = (yMax - yMin) || 1;

        const w = 780, h = 292, padL = 50, padR = 18, padT = 16, padB = 38;
        const iw = w - padL - padR;
        const ih = h - padT - padB;
        const nPts = xLabels.length;
        const xAt = (i) => nPts <= 1 ? padL + iw / 2 : padL + (i / (nPts - 1)) * iw;
        const yAt = (v) => padT + (1 - (v - yMin) / ySpan) * ih;

        const gridParts = [];
        for (let gv = yMin; gv <= yMax + 1e-6; gv += stepY) {
          const y = yAt(gv);
          const isZero = Math.abs(gv) < 1e-6;
          gridParts.push(
            `<line x1="${padL}" y1="${y.toFixed(1)}" x2="${w - padR}" y2="${y.toFixed(1)}" stroke="${isZero ? 'rgba(203,213,225,0.34)' : 'rgba(148,163,184,0.12)'}" stroke-width="${isZero ? '1.3' : '1'}"/>` +
            `<text x="${padL - 8}" y="${(y + 3.5).toFixed(1)}" text-anchor="end" fill="#8b9bb4" font-size="10.5">${Math.round(gv)}%</text>`
          );
        }

        const labelEvery = nPts > 40 ? 3 : (nPts > 22 ? 2 : 1);
        const xLblParts = [];
        for (let i = 0; i < nPts; i++) {
          if (i !== nPts - 1 && (i % labelEvery !== 0 || (nPts - 1 - i) < labelEvery)) continue;
          const x = xAt(i);
          xLblParts.push(`<text x="${x.toFixed(1)}" y="${(padT + ih + 20).toFixed(1)}" text-anchor="middle" fill="#8b9bb4" font-size="10">${esc(xLabels[i])}</text>`);
        }

        // Draw benchmark lines first, then portfolio line on top with subtle area gradient
        const benchPaths = seriesDefs.slice(1).map(s => {
          const d = s.vals.map((v, i) => `${i === 0 ? 'M' : 'L'}${xAt(i).toFixed(1)},${yAt(v).toFixed(1)}`).join(' ');
          return `<path d="${d}" fill="none" stroke="${esc(sanitizeCssColor(s.color, '#94a3b8'))}" stroke-width="1.9" stroke-linejoin="round" stroke-linecap="round" opacity="0.92"/>`;
        }).join('');

        const portVals = seriesDefs[0].vals;
        const portLine = portVals.map((v, i) => `${i === 0 ? 'M' : 'L'}${xAt(i).toFixed(1)},${yAt(v).toFixed(1)}`).join(' ');
        const zeroY = Math.min(padT + ih, Math.max(padT, yAt(0)));
        const portArea = `${portLine} L${xAt(nPts - 1).toFixed(1)},${zeroY.toFixed(1)} L${xAt(0).toFixed(1)},${zeroY.toFixed(1)} Z`;

        const colW = nPts <= 1 ? iw : iw / (nPts - 1);
        const hits = xLabels.map((_, i) => {
          const cx = xAt(i);
          const rx = Math.max(padL, cx - colW / 2);
          const rw = Math.min(w - padR - rx, colW);
          return `<rect class="pf-rent-hit" x="${rx.toFixed(1)}" y="${padT}" width="${Math.max(4, rw).toFixed(1)}" height="${ih}" fill="transparent" data-tt-kind="rent" data-tt-payload="${i}"></rect>`;
        }).join('');

        pfState.rentChartCtx = { xLabels, seriesDefs, xAt, yAt, padT, padB, ih };

        chartWrap.innerHTML = `<svg viewBox="0 0 ${w} ${h}" width="100%" height="${h}">
          <defs>
            <linearGradient id="pfRentPortGrad" x1="0" y1="0" x2="0" y2="1">
              <stop offset="0%" stop-color="${RENT_PORTFOLIO_COLOR}" stop-opacity="0.22"/>
              <stop offset="100%" stop-color="${RENT_PORTFOLIO_COLOR}" stop-opacity="0.01"/>
            </linearGradient>
          </defs>
          ${gridParts.join('')}
          <path d="${portArea}" fill="url(#pfRentPortGrad)"/>
          ${benchPaths}
          <path d="${portLine}" fill="none" stroke="${RENT_PORTFOLIO_COLOR}" stroke-width="2.4" stroke-linejoin="round" stroke-linecap="round"/>
          <line id="pfRentCrosshair" x1="0" y1="${padT}" x2="0" y2="${padT + ih}" stroke="rgba(226,232,240,0.35)" stroke-width="1" stroke-dasharray="3 3" visibility="hidden"/>
          <g id="pfRentHoverDots"></g>
          ${xLblParts.join('')}
          ${hits}
        </svg>`;
      }
    }

    // 4) Monthly / Annual / Accumulated Table
    const tbody = el('pfRentTableTbody');
    if (tbody) {
      const annual = groupData.annual || [];
      if (annual.length === 0) {
        tbody.innerHTML = '<tr><td colspan="15" style="padding:24px;color:#8b9bb4;text-align:center;">Sem lançamentos para exibir rentabilidade mensal.</td></tr>';
      } else {
        const cdiMap = (benchmarks.cdi && benchmarks.cdi.monthlyReturns) || {};
        const ipcaMap = (benchmarks.ipca && benchmarks.ipca.monthlyReturns) || {};
        const monthKeys = ['01', '02', '03', '04', '05', '06', '07', '08', '09', '10', '11', '12'];
        tbody.innerHTML = annual.map(row => {
          const cells = monthKeys.map(mm => {
            const v = row.months ? row.months[mm] : null;
            if (v === null || v === undefined || !Number.isFinite(Number(v))) {
              return '<td class="pf-rent-empty">-</td>';
            }
            const nv = Number(v);
            const cls = nv > 0.0001 ? 'txt-green' : (nv < -0.0001 ? 'txt-red' : '');
            const ym = `${row.year}-${mm}`;
            const tipParts = [`${mm}/${String(row.year).slice(2)}: ${fmtPct(nv)}`];
            if (Number.isFinite(Number(cdiMap[ym]))) tipParts.push(`CDI: ${fmtPct(Number(cdiMap[ym]))}`);
            if (Number.isFinite(Number(ipcaMap[ym]))) tipParts.push(`IPCA: ${fmtPct(Number(ipcaMap[ym]))}`);
            return `<td class="${cls}" title="${esc(tipParts.join(' | '))}">${fmtPct(nv)}</td>`;
          }).join('');
          const ann = Number(row.annualPct || 0);
          const acc = Number(row.accumulatedPct || 0);
          return `<tr>
            <td class="pf-rent-year">${esc(row.year)}</td>
            ${cells}
            <td class="pf-rent-col-sep pf-rent-summary">${fmtPct(ann)}</td>
            <td class="pf-rent-summary">${fmtPct(acc)}</td>
          </tr>`;
        }).join('');
      }
    }
  }

  function renderAssetsTable() {
    const container = el('pfAssetGroups');
    if (!container || !pfState.dashboard) return;
    const all = pfState.dashboard.holdings || [];
    const totalCountEl = el('pfAssetsTotalCount');
    if (totalCountEl) totalCountEl.textContent = `(${all.length})`;

    const portfolioTotal = Number((pfState.dashboard.kpis || {}).totalValue) || all.reduce((acc, h) => acc + (Number(h.currentValue) || 0), 0);
    const targetsByClass = ((pfState.dashboard.targets || {}).byClass) || {};

    const grouped = new Map();
    for (const h of all) {
      const gk = getHoldingGroupKey(h);
      if (!grouped.has(gk)) grouped.set(gk, []);
      grouped.get(gk).push(h);
    }

    const activeGroups = GROUP_META.filter(m => grouped.has(m.key));
    if (activeGroups.length === 0) {
      container.innerHTML = '<div class="muted-note" style="padding:26px;text-align:center;background:#111827;border:1px solid #243047;border-radius:12px;">Nenhum ativo nesta categoria. Clique em "+ Novo Lançamento" ou importe sua planilha da B3.</div>';
      return;
    }

    const fmtFixedRate = (h) => {
      const idx = String(h.indexer || 'CDI').toUpperCase();
      const rate = (h.marketSource === 'tesouro_direto' && h.marketRate !== null && h.marketRate !== undefined)
        ? Number(h.marketRate)
        : Number(h.rate || 0);
      if (idx === 'IPCA') return `IPCA + ${fmtPct(rate)}`;
      if (idx === 'SELIC') return `Selic + ${fmtPct(rate)}`;
      if (idx === 'CDI') return `${fmtNum(rate, rate % 1 === 0 ? 0 : 2)}% CDI`;
      if (idx === 'PREFIXADO') return `${fmtPct(rate)} a.a.`;
      if (idx === 'MANUAL') return 'Manual';
      return `${idx} ${fmtPct(rate)}`;
    };

    const fmtValUpsideCell = (price, upside, title = '') => {
      if (price === null || price === undefined || !Number.isFinite(Number(price)) || Number(price) <= 0) {
        return '<td>—</td>';
      }
      const p = Number(price);
      const hasUp = upside !== null && upside !== undefined && Number.isFinite(Number(upside));
      const u = hasUp ? Number(upside) : 0;
      const cls = u >= 0 ? 'txt-green' : 'txt-red';
      const sign = u >= 0 ? '+' : '';
      const upHtml = hasUp ? `<span class="val-upside-tag ${cls}">${sign}${fmtPct(u)}</span>` : '';
      const tAttr = title ? ` title="${esc(title)}"` : '';
      return `<td class="pf-money"${tAttr}>${fmtMoney(p)}${upHtml}</td>`;
    };

    const getTheadHtml = (groupKey) => {
      if (groupKey === 'acao') {
        return `<tr>
          <th class="text-left">Ativo</th>
          <th>Preço Médio</th>
          <th>Cotação</th>
          <th>Valor Aplicado</th>
          <th>Saldo Atual</th>
          <th>Variação</th>
          <th title="Rentabilidade ponderada pelo tempo (TWR / Sistema de Cotas)">Rentabilidade</th>
          <th title="Dividend Yield 12M">DY</th>
          <th title="Fluxo de Caixa Descontado (DCF)">Fluxo de Caixa<br/>Descontado</th>
          <th title="Preço Teto Projetivo (Barsi)">Preço Teto<br/>Projetivo</th>
          <th>% Carteira</th>
        </tr>`;
      }
      if (groupKey === 'fii') {
        return `<tr>
          <th class="text-left">Ativo</th>
          <th>Preço Médio</th>
          <th>Cotação</th>
          <th>Valor Aplicado</th>
          <th>Saldo Atual</th>
          <th>Variação</th>
          <th title="Rentabilidade ponderada pelo tempo (TWR / Sistema de Cotas)">Rentabilidade</th>
          <th title="Dividend Yield 12M">DY</th>
          <th title="Preço sobre Valor Patrimonial (abaixo de 1,00 = desconto)">P/VP</th>
          <th title="Proventos recebidos nos últimos 12 meses e Yield on Cost">Proventos (12M)</th>
          <th>% Carteira</th>
        </tr>`;
      }
      if (groupKey === 'tesouro_direto') {
        return `<tr>
          <th class="text-left">Ativo</th>
          <th>Qtd.</th>
          <th>Preço Médio</th>
          <th>Cotação / PU</th>
          <th>Valor Aplicado</th>
          <th>Saldo Atual</th>
          <th>Variação</th>
          <th title="Rentabilidade ponderada pelo tempo (TWR / Sistema de Cotas)">Rentabilidade</th>
          <th>Taxa / Venc.</th>
          <th>% Carteira</th>
        </tr>`;
      }
      if (groupKey === 'renda_fixa') {
        return `<tr>
          <th class="text-left">Ativo</th>
          <th>Valor Aplicado</th>
          <th>Saldo Atual</th>
          <th>Variação</th>
          <th title="Rentabilidade ponderada pelo tempo (TWR / Sistema de Cotas)">Rentabilidade</th>
          <th>Indexador / Taxa</th>
          <th>Vencimento</th>
          <th>% Carteira</th>
        </tr>`;
      }
      // ETFs, BDRs, Criptomoedas
      return `<tr>
        <th class="text-left">Ativo</th>
        <th>Qtd.</th>
        <th>Preço Médio</th>
        <th>Cotação</th>
        <th>Valor Aplicado</th>
        <th>Saldo Atual</th>
        <th>Variação</th>
        <th title="Rentabilidade ponderada pelo tempo (TWR / Sistema de Cotas)">Rentabilidade</th>
        <th>% Carteira</th>
      </tr>`;
    };

    const renderRow = (h, groupKey) => {
      const capCls = h.capitalGain >= 0 ? 'txt-green' : 'txt-red';
      const sign = h.capitalGain >= 0 ? '+' : '';
      const isStock = groupKey === 'acao';
      const isTd = groupKey === 'tesouro_direto';
      const valBadge = h.valuation ? `<span class="muted-note" title="Consenso Valuation"> • ${Number(h.valuation.consensusCount) || 0}/4</span>` : '';
      const subLine = h.sector || '';
      const twr = Number(h.twrPct ?? h.totalReturnPct ?? 0);
      const twrCls = twr > 0.005 ? 'pos' : (twr < -0.005 ? 'neg' : 'flat');
      const twrArrow = twr > 0.005 ? '↗' : (twr < -0.005 ? '↘' : '→');

      const initials = String(h.ticker || '').slice(0, 2).toUpperCase();
      const rawLogo = String(h.logo || '').trim() || `https://icons.brapi.dev/icons/${encodeURIComponent(String(h.ticker || '').toUpperCase())}.svg`;
      const logoUrl = sanitizeImageUrl(rawLogo);
      const ativoCell = isStock
        ? `<td class="td-ticker" title="${esc(h.name || h.ticker)}">
            <div class="ticker-cell">
              ${logoUrl
                ? `<img class="ticker-logo pf-stock-logo" src="${esc(logoUrl)}" alt="${esc(h.ticker)}" loading="lazy" referrerpolicy="no-referrer" /><span class="ticker-fallback pf-stock-logo" style="display:none;">${esc(initials)}</span>`
                : `<span class="ticker-fallback pf-stock-logo" style="display:inline-flex;">${esc(initials)}</span>`}
              <div class="pf-ticker-meta">
                <span class="ticker-sym">${esc(h.ticker)}</span>${valBadge}
                <div class="ticker-name-sub">${esc(subLine)}</div>
              </div>
            </div>
          </td>`
        : `<td class="td-ticker" title="${esc(h.name || h.ticker)}">
            <span class="ticker-sym">${esc(h.ticker)}</span>${valBadge}
            <div class="ticker-name-sub">${esc(subLine)}</div>
          </td>`;
      const varCell = `<td class="${capCls} pf-var-cell">
          <div class="pf-money">${sign}${fmtMoney(h.capitalGain)}</div>
          <div class="pf-var-pct">${sign}${fmtPct(h.capitalGainPct)}</div>
        </td>`;
      const twrCell = `<td><span class="pf-rent-pill ${twrCls}" title="Rentabilidade ponderada pelo tempo (TWR / Sistema de Cotas), incluindo proventos e sem distorção de aportes/retiradas">${fmtPct(twr)} ${twrArrow}</span></td>`;
      const weightCell = `<td><strong>${fmtPct(h.weightPct)}</strong></td>`;

      if (groupKey === 'acao') {
        const dyHtml = (h.dy !== null && h.dy !== undefined && Number.isFinite(Number(h.dy))) ? fmtPct(Number(h.dy)) : '—';
        const v = h.valuation || null;
        const dcfCell = v ? fmtValUpsideCell(v.dcfPrice, v.dcfUpside, 'Fluxo de Caixa Descontado (DCF padrão)') : '<td>—</td>';
        const projTitle = v
          ? (v.projectiveSaved ? 'Preço Teto Projetivo (premissa salva)' : 'Preço Teto Projetivo (padrão: DY 9%, Payout 80%, Cresc. 0%)')
          : '';
        const projCell = v ? fmtValUpsideCell(v.projectivePrice, v.projectiveMargin, projTitle) : '<td>—</td>';
        return `<tr class="clickable-stock" data-pf-ticker="${esc(h.ticker)}" data-pf-class="${esc(h.assetClass)}">
          ${ativoCell}
          <td class="pf-money">${fmtMoney(h.avgPrice)}</td>
          <td class="pf-money">${fmtMoney(h.currentPrice)}</td>
          <td class="pf-money">${fmtMoney(h.invested)}</td>
          <td class="pf-money"><strong>${fmtMoney(h.currentValue)}</strong></td>
          ${varCell}
          ${twrCell}
          <td>${dyHtml}</td>
          ${dcfCell}
          ${projCell}
          ${weightCell}
        </tr>`;
      }

      if (groupKey === 'fii') {
        const dyHtml = (h.dy !== null && h.dy !== undefined && Number.isFinite(Number(h.dy))) ? fmtPct(Number(h.dy)) : '—';
        const hasPvp = h.pvp !== null && h.pvp !== undefined && Number.isFinite(Number(h.pvp));
        const pvpVal = hasPvp ? Number(h.pvp) : null;
        const pvpCls = hasPvp ? (pvpVal <= 1.00 ? 'txt-green' : (pvpVal > 1.05 ? 'txt-amber' : '')) : '';
        const pvpHtml = hasPvp ? `<span class="${pvpCls}"><strong>${fmtNum(pvpVal, 2)}</strong></span>` : '—';
        return `<tr data-pf-ticker="${esc(h.ticker)}" data-pf-class="${esc(h.assetClass)}">
          ${ativoCell}
          <td class="pf-money">${fmtMoney(h.avgPrice)}</td>
          <td class="pf-money">${fmtMoney(h.currentPrice)}</td>
          <td class="pf-money">${fmtMoney(h.invested)}</td>
          <td class="pf-money"><strong>${fmtMoney(h.currentValue)}</strong></td>
          ${varCell}
          ${twrCell}
          <td>${dyHtml}</td>
          <td>${pvpHtml}</td>
          <td class="pf-money">${fmtMoney(h.dividends12m)}<div class="ticker-name-sub">YoC: ${fmtPct(h.yocPct)}</div></td>
          ${weightCell}
        </tr>`;
      }

      if (isTd) {
        const priceSub = h.marketBaseDate ? `<div class="ticker-name-sub">PU Tesouro ${esc(h.marketBaseDate)}</div>` : '';
        const netSub = Number(h.estimatedIr) > 0 && h.netValue !== undefined
          ? `<div class="ticker-name-sub pf-money">Líq. est.: ${fmtMoney(h.netValue)}</div>`
          : '';
        const vencSub = h.maturityDate ? `<div class="ticker-name-sub">Venc. ${esc(h.maturityDate)}</div>` : '';
        return `<tr data-pf-ticker="${esc(h.ticker)}" data-pf-class="${esc(h.assetClass)}">
          ${ativoCell}
          <td>${fmtQty(h.quantity)}</td>
          <td class="pf-money">${fmtMoney(h.avgPrice)}</td>
          <td class="pf-money">${fmtMoney(h.currentPrice)}${priceSub}</td>
          <td class="pf-money">${fmtMoney(h.invested)}</td>
          <td class="pf-money"><strong>${fmtMoney(h.currentValue)}</strong>${netSub}</td>
          ${varCell}
          ${twrCell}
          <td><strong>${esc(fmtFixedRate(h))}</strong>${vencSub}</td>
          ${weightCell}
        </tr>`;
      }

      if (groupKey === 'renda_fixa') {
        const grossSub = Number(h.estimatedIr) > 0 && h.grossValue !== undefined
          ? `<div class="ticker-name-sub pf-money">Bruto: ${fmtMoney(h.grossValue)}</div>`
          : '';
        const exemptSub = h.isTaxExempt ? '<div class="ticker-name-sub txt-green">Isento IR</div>' : '';
        return `<tr data-pf-ticker="${esc(h.ticker)}" data-pf-class="${esc(h.assetClass)}">
          ${ativoCell}
          <td class="pf-money">${fmtMoney(h.invested)}</td>
          <td class="pf-money"><strong>${fmtMoney(h.currentValue)}</strong>${grossSub}</td>
          ${varCell}
          ${twrCell}
          <td><strong>${esc(fmtFixedRate(h))}</strong>${exemptSub}</td>
          <td>${esc(h.maturityDate || '—')}</td>
          ${weightCell}
        </tr>`;
      }

      // ETFs, BDRs, Criptomoedas
      return `<tr data-pf-ticker="${esc(h.ticker)}" data-pf-class="${esc(h.assetClass)}">
        ${ativoCell}
        <td>${fmtQty(h.quantity)}</td>
        <td class="pf-money">${fmtMoney(h.avgPrice)}</td>
        <td class="pf-money">${fmtMoney(h.currentPrice)}</td>
        <td class="pf-money">${fmtMoney(h.invested)}</td>
        <td class="pf-money"><strong>${fmtMoney(h.currentValue)}</strong></td>
        ${varCell}
        ${twrCell}
        ${weightCell}
      </tr>`;
    };

    container.innerHTML = activeGroups.map(meta => {
      const items = grouped.get(meta.key) || [];
      const totalValue = items.reduce((acc, h) => acc + (Number(h.currentValue) || 0), 0);
      const totalInvested = items.reduce((acc, h) => acc + (Number(h.invested) || 0), 0);
      const totalRet = items.reduce((acc, h) => acc + (Number(h.totalReturn) || 0), 0);
      const varPct = totalInvested > 0 ? ((totalValue - totalInvested) / totalInvested) * 100 : 0;
      const groupTwrMap = pfState.dashboard.groupTwr || {};
      const fallbackNaive = totalInvested > 0 ? (totalRet / totalInvested) * 100 : 0;
      const rentPct = groupTwrMap[meta.key] !== undefined ? Number(groupTwrMap[meta.key]) : fallbackNaive;
      const weightPct = portfolioTotal > 0 ? (totalValue / portfolioTotal) * 100 : 0;
      const targetPct = Number(targetsByClass[meta.targetKey] ?? 0);

      const varCls = varPct > 0.005 ? 'txt-green' : (varPct < -0.005 ? 'txt-red' : '');
      const varArrow = varPct > 0.005 ? '▲' : (varPct < -0.005 ? '▼' : '•');
      const rentCls = rentPct > 0.005 ? 'pos' : (rentPct < -0.005 ? 'neg' : 'flat');
      const rentArrow = rentPct > 0.005 ? '↗' : (rentPct < -0.005 ? '↘' : '→');

      const isOpen = pfState.expandedGroups.has(meta.key);
      const theadHtml = getTheadHtml(meta.key);

      return `
        <div class="pf-group-card${isOpen ? ' open' : ''}" data-group-key="${esc(meta.key)}">
          <button type="button" class="pf-group-hdr" data-group-toggle="${esc(meta.key)}" aria-expanded="${isOpen ? 'true' : 'false'}">
            <div class="pf-group-title-wrap">
              <span class="pf-group-icon ${esc(meta.key)}">${meta.icon}</span>
              <span class="pf-group-name">${esc(meta.label)}</span>
            </div>
            <div class="pf-group-metric pf-group-metric-hide-sm">
              <span class="pf-group-lbl">Ativos</span>
              <span class="pf-group-val">${items.length}</span>
            </div>
            <div class="pf-group-metric">
              <span class="pf-group-lbl">Valor total</span>
              <span class="pf-group-val pf-money">${fmtMoney(totalValue)}</span>
            </div>
            <div class="pf-group-metric pf-group-metric-hide-sm">
              <span class="pf-group-lbl" title="Variação de preço frente ao custo aplicado">Variação</span>
              <span class="pf-group-val ${varCls}">${fmtPct(varPct)} ${varArrow}</span>
            </div>
            <div class="pf-group-metric">
              <span class="pf-group-lbl" title="Rentabilidade ponderada pelo tempo (TWR / Sistema de Cotas), incluindo proventos e sem distorção de aportes/retiradas">Rentabilidade</span>
              <span class="pf-rent-pill ${rentCls}">${fmtPct(rentPct)} ${rentArrow}</span>
            </div>
            <div class="pf-group-metric pf-group-metric-hide-sm">
              <span class="pf-group-lbl" title="Peso atual na carteira / Meta definida em Rebalanceamento">% na carteira</span>
              <span class="pf-group-val" title="Atual: ${fmtPct(weightPct)} | Meta da classe: ${fmtPct(targetPct)}">${Math.round(weightPct)}% / ${Math.round(targetPct)}%</span>
            </div>
            <span class="pf-group-chevron" aria-hidden="true">
              <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"><polyline points="6 9 12 15 18 9"/></svg>
            </span>
          </button>
          <div class="pf-group-body">
            <div class="table-scroll">
              <table class="ranking-table pf-table">
                <thead>${theadHtml}</thead>
                <tbody>${items.map(h => renderRow(h, meta.key)).join('')}</tbody>
              </table>
            </div>
          </div>
        </div>
      `;
    }).join('');
  }

  function renderTxTable() {
    const tbody = el('pfTxTbody');
    if (!tbody || !pfState.dashboard) return;
    const q = (el('pfTxSearch').value || '').trim().toLowerCase();
    const list = (pfState.dashboard.transactions || []).filter(t => {
      if (!q) return true;
      return `${t.ticker} ${t.name || ''} ${fmtAssetClass(t.assetClass)} ${t.assetClass || ''} ${t.operation}`.toLowerCase().includes(q);
    });
    if (list.length === 0) {
      tbody.innerHTML = '<tr><td colspan="9" style="padding:24px;color:#8b9bb4;">Nenhum lançamento encontrado.</td></tr>';
      return;
    }
    const OP_LABELS = { compra: 'Compra', venda: 'Venda', bonificacao: 'Bonificação', fracao: 'Fração', desdobramento: 'Desdobramento', grupamento: 'Grupamento', aplicacao: 'Aplicação', resgate: 'Resgate' };
    tbody.innerHTML = list.map(t => {
      const tot = (Number(t.quantity) || 0) * (Number(t.unitPrice) || 0) + (Number(t.fees) || 0);
      const opKey = String(t.operation || '').toLowerCase();
      const opCls = sanitizeCssToken(opKey);
      const opLbl = Object.hasOwn(OP_LABELS, opKey) ? OP_LABELS[opKey] : (t.operation || '—');
      const clsToken = sanitizeCssToken(String(t.assetClass || '').toLowerCase());
      return `
        <tr>
          <td>${esc(t.date)}</td>
          <td><span class="pf-op-badge ${esc(opCls)}">${esc(opLbl)}</span></td>
          <td class="td-ticker"><strong>${esc(t.ticker)}</strong><div class="ticker-name-sub">${esc(t.name && t.name !== t.ticker ? t.name : '')}</div></td>
          <td><span class="pf-class-badge ${esc(clsToken)}">${esc(fmtAssetClass(t.assetClass))}</span></td>
          <td>${fmtQty(t.quantity)}</td>
          <td class="pf-money">${fmtMoney(Number(t.unitPrice))}</td>
          <td class="pf-money">${fmtMoney(Number(t.fees) || 0)}</td>
          <td class="pf-money"><strong>${fmtMoney(tot)}</strong></td>
          <td>
            <div class="pf-row-actions">
              <button type="button" class="pf-action-btn edit" data-tx-edit="${esc(t.id)}" title="Editar lançamento">${ICON_EDIT}<span>Editar</span></button>
              <button type="button" class="pf-action-btn delete" data-tx-del="${esc(t.id)}" title="Excluir lançamento">${ICON_TRASH}<span>Excluir</span></button>
            </div>
          </td>
        </tr>
      `;
    }).join('');
  }

  function renderUpcomingDivTable() {
    const tbody = el('pfUpDivTbody');
    if (!tbody || !pfState.dashboard) return;
    const allItems = pfState.dashboard.upcomingDividends || [];
    const sum = pfState.dashboard.upcomingDividendsSummary || {};
    const countEl = el('pfUpDivCount');
    if (countEl) countEl.textContent = `(${allItems.length})`;
    if (el('pfUpTotalNet')) el('pfUpTotalNet').textContent = fmtMoney(sum.totalNet || 0);
    if (el('pfUpNext30d')) el('pfUpNext30d').textContent = fmtMoney(sum.next30dNet || 0);
    if (el('pfUpGuaranteed')) el('pfUpGuaranteed').textContent = fmtMoney(sum.guaranteedNet || 0);

    const filter = pfState.upDivFilter || 'all';
    const list = allItems.filter(it => filter === 'all' || it.status === filter);
    if (list.length === 0) {
      const msg = allItems.length === 0
        ? 'Nenhum provento futuro anunciado para os ativos atuais da sua carteira. Clique em "Atualizar Futuros" para consultar novamente.'
        : 'Nenhum provento futuro neste filtro.';
      tbody.innerHTML = `<tr><td colspan="9" style="padding:20px;color:#8b9bb4;">${esc(msg)}</td></tr>`;
      return;
    }

    const DIV_LABELS = { dividendo: 'Dividendo', jcp: 'JCP', rendimento: 'Rendimento', restituicao: 'Restituição' };
    tbody.innerHTML = list.map(it => {
      const payHtml = it.payDate
        ? `<strong>${esc(fmtBrDate(it.payDate))}</strong>`
        : '<span class="pf-status-badge provisionado">A definir</span>';
      const comHtml = it.dataCom ? esc(fmtBrDate(it.dataCom)) : '—';
      const statusBadge = it.status === 'garantido'
        ? '<span class="pf-status-badge garantido" title="Data-Com já passou e você possuía posição nessa data">Garantido</span>'
        : '<span class="pf-status-badge a_vencer" title="Estimativa com base na posição atual; mantenha até a Data-Com para ter direito">Data-Com futura</span>';
      const unitTitle = it.type === 'jcp'
        ? `Bruto: ${fmtUnitDiv(it.unitValue)} | Líquido (IR 17,5%): ${fmtUnitDiv(it.netUnitValue)}`
        : `Isento de IR: ${fmtUnitDiv(it.unitValue)}`;
      const totSub = it.type === 'jcp'
        ? `<div class="ticker-name-sub">Bruto: ${fmtMoney(it.grossTotal)} (-17,5% IR)</div>`
        : '';
      return `
        <tr>
          <td>${comHtml}</td>
          <td>${payHtml}</td>
          <td class="td-ticker" title="${esc(it.name || it.ticker)}"><strong>${esc(it.ticker)}</strong><div class="ticker-name-sub">${esc(it.name && it.name !== it.ticker ? it.name : '')}</div></td>
          <td><span class="pf-class-badge ${esc(sanitizeCssToken(it.assetClass))}">${esc(fmtAssetClass(it.assetClass))}</span></td>
          <td>${esc(Object.hasOwn(DIV_LABELS, it.type) ? DIV_LABELS[it.type] : (it.type || '—'))}</td>
          <td>${fmtQty(it.quantity)}</td>
          <td class="pf-money" title="${esc(unitTitle)}">${fmtUnitDiv(it.unitValue)}</td>
          <td class="pf-money txt-green"><strong>${fmtMoney(it.netTotal)}</strong>${totSub}</td>
          <td>${statusBadge}</td>
        </tr>
      `;
    }).join('');
  }

  function renderDivTable() {
    const tbody = el('pfDivTbody');
    if (!tbody || !pfState.dashboard) return;
    const list = pfState.dashboard.dividends || [];
    if (list.length === 0) {
      tbody.innerHTML = '<tr><td colspan="9" style="padding:24px;color:#8b9bb4;">Nenhum provento registrado ainda.</td></tr>';
      return;
    }
    const DIV_LABELS = { dividendo: 'Dividendo', jcp: 'JCP', rendimento: 'Rendimento', restituicao: 'Restituição' };
    tbody.innerHTML = list.map(d => `
      <tr>
        <td>${esc(d.payDate)}</td>
        <td class="td-ticker"><strong>${esc(d.ticker)}</strong></td>
        <td><span class="pf-class-badge ${esc(sanitizeCssToken(d.assetClass))}">${esc(fmtAssetClass(d.assetClass))}</span></td>
        <td>${esc(Object.hasOwn(DIV_LABELS, d.type) ? DIV_LABELS[d.type] : (d.type || '—'))}</td>
        <td>${d.quantity ? fmtQty(d.quantity) : '—'}</td>
        <td class="pf-money">${d.unitValue ? fmtUnitDiv(d.unitValue) : '—'}</td>
        <td class="pf-money txt-green"><strong>${fmtMoney(Number(d.netValue))}</strong></td>
        <td>${esc(d.source || 'manual')}</td>
        <td>
          <div class="pf-row-actions">
            <button type="button" class="pf-action-btn delete" data-div-del="${esc(d.id)}" title="Excluir provento">${ICON_TRASH}<span>Excluir</span></button>
          </div>
        </td>
      </tr>
    `).join('');
  }

  function populateTargetsInputs(targets) {
    const bc = (targets && targets.byClass) || {};
    el('tgAcao').value = bc.acao ?? 40;
    el('tgFii').value = bc.fii ?? 30;
    el('tgRendaFixa').value = bc.renda_fixa ?? 20;
    el('tgEtf').value = bc.etf ?? 5;
    el('tgBdr').value = bc.bdr ?? 5;
    el('tgCripto').value = bc.cripto ?? 0;
    updateTargetSumHint();
  }

  function readTargetsInputs() {
    return {
      acao: Number(el('tgAcao').value) || 0,
      fii: Number(el('tgFii').value) || 0,
      renda_fixa: Number(el('tgRendaFixa').value) || 0,
      etf: Number(el('tgEtf').value) || 0,
      bdr: Number(el('tgBdr').value) || 0,
      cripto: Number(el('tgCripto').value) || 0
    };
  }

  function updateTargetSumHint() {
    const t = readTargetsInputs();
    const sum = Object.values(t).reduce((a, b) => a + b, 0);
    const hint = el('pfTargetSumHint');
    hint.textContent = `Soma das metas: ${sum.toFixed(0)}%${sum !== 100 ? ' (será normalizada automaticamente)' : ' ✓'}`;
    hint.className = sum === 100 ? 'txt-green' : 'txt-amber';
  }

  function renderDashboard(dash) {
    pfState.dashboard = dash;
    el('portfolioContent').classList.remove('hidden');

    const k = dash.kpis || {};
    if (window.ValuationApp && typeof window.ValuationApp.setRealPortfolioTickers === 'function') {
      window.ValuationApp.setRealPortfolioTickers((dash.holdings || []).map(h => h.ticker));
    }

    const setRentPill = (id, val) => {
      const node = el(id);
      if (!node) return;
      const n = Number(val) || 0;
      const cls = n > 0.005 ? 'pos' : (n < -0.005 ? 'neg' : 'flat');
      const arrow = n > 0.005 ? '↗' : (n < -0.005 ? '↘' : '→');
      node.className = `pf-rent-pill ${cls}`;
      node.textContent = `${fmtPct(n)} ${arrow}`;
    };

    el('pfKpiTotal').textContent = fmtMoney(k.totalValue);
    const varPct = Number(k.capitalGainPct) || 0;
    const varEl = el('pfKpiVarInline');
    if (varEl) {
      const vCls = varPct > 0.005 ? 'txt-green' : (varPct < -0.005 ? 'txt-red' : 'muted-note');
      const vArr = varPct > 0.005 ? '▲' : (varPct < -0.005 ? '▼' : '•');
      const vSign = varPct > 0.005 ? '+' : '';
      varEl.className = `pf-kpi-inline-delta ${vCls}`;
      varEl.textContent = `${vSign}${fmtPct(varPct)} ${vArr}`;
    }
    el('pfKpiInvested').textContent = fmtMoney(k.totalInvested);

    const pCls = (Number(k.totalProfit) || 0) >= 0 ? 'txt-green' : 'txt-red';
    el('pfKpiProfit').textContent = fmtMoney(k.totalProfit);
    el('pfKpiProfit').className = `pf-kpi-val pf-money ${pCls}`;
    el('pfKpiCapGain').textContent = fmtMoney(k.capitalGain);
    el('pfKpiDivTotal').textContent = fmtMoney(k.dividendsTotal);

    el('pfKpiDiv12m').textContent = fmtMoney(k.dividends12m);
    if (el('pfKpiDivTotal2')) el('pfKpiDivTotal2').textContent = fmtMoney(k.dividendsTotal);
    el('pfKpiYoc').textContent = fmtPct(k.yocPct);

    const twr12 = Number(k.twr12mPct ?? k.totalProfitPct ?? 0);
    const twrTot = Number(k.twrTotalPct ?? k.totalProfitPct ?? 0);
    if (el('pfSpark12m')) el('pfSpark12m').innerHTML = renderSparklineSvg(k.twrSpark12m, twr12 >= 0, 'pfGrad12m');
    if (el('pfSparkTotal')) el('pfSparkTotal').innerHTML = renderSparklineSvg(k.twrSparkTotal, twrTot >= 0, 'pfGradTotal');
    setRentPill('pfKpiTwr12m', twr12);
    setRentPill('pfKpiTwrTotal', twrTot);

    const strip = el('pfInsightsStrip');
    if (strip) {
      const insights = dash.insights || [];
      strip.innerHTML = insights.length > 0
        ? insights.map(ins => `
          <div class="pf-insight-chip ${esc(sanitizeCssToken(ins.level, 'info'))}">
            <strong>${esc(ins.title)}</strong>
            <span>${esc(ins.text)}</span>
          </div>
        `).join('')
        : '<div class="muted-note">Nenhum insight disponível ainda. Adicione lançamentos para gerar a análise automática da carteira.</div>';
    }

    populateChartTypeSelects(dash);
    renderEvolutionChart();
    renderAllocationChart();
    renderStockSegmentChart();
    renderFiiChart();
    renderMonthlyDividendsChart();
    renderProfitabilityTab();
    populateTargetsInputs(dash.targets);
    renderAssetsTable();
    renderTxTable();
    renderUpcomingDivTable();
    renderDivTable();
  }

  async function loadPortfolioDashboard(refreshQuotes = false) {
    if (window.ValuationAuth && !window.ValuationAuth.isAuthenticated()) {
      setSkeletonVisible(false);
      return;
    }
    const uid = getCurrentUid();
    const seq = ++pfState.dashSeq;
    let paintedFromCache = false;
    if (!refreshQuotes && !pfState.dashboard) {
      const cached = readCachedDash(uid);
      if (cached) {
        setSkeletonVisible(false);
        renderDashboard(cached);
        paintedFromCache = true;
      } else {
        setSkeletonVisible(true);
      }
    }
    try {
      const resp = await fetch(`/api/portfolio/dashboard${refreshQuotes ? '?refresh_quotes=1' : ''}`);
      if (seq !== pfState.dashSeq) return;
      if (resp.status === 401) {
        clearCachedDash();
        setSkeletonVisible(false);
        if (window.ValuationAuth && typeof window.ValuationAuth.refreshSession === 'function') {
          await window.ValuationAuth.refreshSession();
        }
        return;
      }
      if (resp.status === 423) {
        setSkeletonVisible(false);
        toast('Não foi possível acessar sua carteira no momento.');
        return;
      }
      if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
      const dash = await resp.json();
      if (seq !== pfState.dashSeq) return;
      if (window.ValuationAuth && !window.ValuationAuth.isAuthenticated()) return;
      setSkeletonVisible(false);
      renderDashboard(dash);
      writeCachedDash(uid, dash);
      if (dash && dash.upcomingDividendsStale && !refreshQuotes) {
        refreshUpcomingInBackground(seq, uid);
      }
    } catch (err) {
      if (seq !== pfState.dashSeq) return;
      setSkeletonVisible(false);
      if (!paintedFromCache) {
        toast('Erro ao carregar carteira: ' + err.message);
      }
    }
  }

  function resetPortfolioUi() {
    clearCachedDash();
    setSkeletonVisible(false);
    pfState.dashboard = null;
    pfState.privacy = false;
    pfState.lastWebPrompt = '';
    pfState.rentChartCtx = null;
    pfState.chartPayloads = { evo: [], div: [] };
    pfState.upcomingBgRefreshed = false;
    pfState.expandedGroups.clear();
    pfState.pendingB3File = null;
    document.body.classList.remove('privacy-on');
    const pv = el('portfolioView');
    if (pv) pv.classList.remove('privacy-on');
    const pb = el('pfBtnPrivacy');
    if (pb) {
      pb.classList.remove('active');
      pb.innerHTML = ICON_EYE;
    }
    const tt = el('pfChartTooltip');
    if (tt) { tt.classList.add('hidden'); tt.innerHTML = ''; }
    [
      'pfAssetGroups', 'pfTxTbody', 'pfDivTbody', 'pfUpDivTbody', 'pfInsightsStrip',
      'pfAiBody', 'pfChartEvolution', 'pfChartClass', 'pfChartStockSeg', 'pfChartFiiDist',
      'pfChartDividends', 'pfRentChart', 'pfSpark12m', 'pfSparkTotal',
      'pfRentTableTbody', 'pfRebalanceTableWrap', 'pfImportResult'
    ].forEach(id => {
      const node = el(id);
      if (node) node.innerHTML = '';
    });
    [
      'pfKpiTotal', 'pfKpiInvested', 'pfKpiProfit', 'pfKpiCapGain', 'pfKpiDivTotal',
      'pfKpiDiv12m', 'pfKpiDivTotal2', 'pfKpiYoc', 'pfKpiTwr12m', 'pfKpiTwrTotal',
      'pfUpTotalNet', 'pfUpNext30d', 'pfUpGuaranteed', 'pfRentKpiTotal', 'pfRentKpi12m',
      'pfRentKpiMonth', 'pfRentKpiTotalDetails', 'pfRentKpi12mDetails', 'pfRentKpiMonthDetails',
      'pfKpiVarInline'
    ].forEach(id => {
      const node = el(id);
      if (node) node.textContent = '—';
    });
    if (el('pfB3FileInput')) el('pfB3FileInput').value = '';
    if (el('pfSelectedFileName')) el('pfSelectedFileName').textContent = 'Nenhum arquivo selecionado';
    if (el('pfBtnConfirmB3')) el('pfBtnConfirmB3').disabled = true;
    ['txModal', 'divModal', 'pfAiModal'].forEach(id => {
      const m = el(id);
      if (m) m.classList.add('hidden');
    });
    const content = el('portfolioContent');
    if (content) content.classList.add('hidden');
  }

  function switchPfTab(tabName) {
    pfState.activeTab = tabName;
    document.querySelectorAll('.pf-subtab').forEach(b => b.classList.toggle('active', b.dataset.pfTab === tabName));
    const map = {
      assets: 'pfTabAssets',
      profitability: 'pfTabProfitability',
      transactions: 'pfTabTransactions',
      dividends: 'pfTabDividends',
      rebalance: 'pfTabRebalance',
      analysis: 'pfTabAnalysis'
    };
    Object.entries(map).forEach(([k, id]) => {
      const pane = el(id);
      if (pane) pane.classList.toggle('hidden', k !== tabName);
    });
    if (tabName === 'profitability') renderProfitabilityTab();
    if (tabName === 'dividends') renderMonthlyDividendsChart();
  }

  function openTxModal(tx = null) {
    el('txEditId').value = tx ? tx.id : '';
    el('txModalTitle').textContent = tx ? `Editar Lançamento — ${tx.ticker}` : 'Novo Lançamento';
    el('txClass').value = tx ? tx.assetClass : 'acao';
    el('txOp').value = tx ? tx.operation : 'compra';
    el('txTicker').value = tx ? tx.ticker : '';
    el('txName').value = tx ? (tx.name || '') : '';
    el('txDate').value = tx ? tx.date : new Date().toISOString().slice(0, 10);
    el('txQty').value = tx ? fmtQtyInput(tx.quantity) : '1';
    el('txPrice').value = tx ? fmtPriceInput(tx.unitPrice) : '';
    el('txFees').value = tx ? fmtNum(Number(tx.fees) || 0, 2) : '0,00';
    el('txSector').value = tx ? (tx.sector || '') : '';
    pfState.autoFilledPrice = false;
    el('txFiIndexer').value = tx ? (tx.indexer || 'CDI') : 'CDI';
    el('txFiRate').value = tx && tx.rate !== undefined ? fmtNum(Number(tx.rate), 2) : '100,00';
    el('txFiMaturity').value = tx ? (tx.maturityDate || '') : '';
    el('txFiExempt').checked = Boolean(tx && tx.isTaxExempt);
    el('txAutocomplete').classList.add('hidden');
    el('txFixedIncomeWrap').classList.toggle('hidden', el('txClass').value !== 'renda_fixa');
    el('txModal').classList.remove('hidden');
  }

  function bindPortfolioEvents() {
    el('navRanking').addEventListener('click', () => window.ValuationApp.switchMainView('ranking'));
    el('navPortfolio').addEventListener('click', () => {
      window.ValuationApp.switchMainView('portfolio');
      loadPortfolioDashboard(false);
    });

    el('pfBtnAddTx').addEventListener('click', () => openTxModal(null));
    el('pfBtnAddTxInline').addEventListener('click', () => openTxModal(null));
    el('closeTxModal').addEventListener('click', () => {
      clearTimeout(pfState.acTimer);
      el('txModal').classList.add('hidden');
    });
    el('txClass').addEventListener('change', () => {
      const ac = el('txClass').value;
      el('txFixedIncomeWrap').classList.toggle('hidden', ac !== 'renda_fixa');
      if (ac === 'cripto' && !el('txTicker').value.trim()) {
        runAssetLookup('', 'cripto');
      } else if (ac !== 'cripto') {
        el('txAutocomplete').classList.add('hidden');
      }
    });

    const assetGroupsEl = el('pfAssetGroups');
    if (assetGroupsEl) {
      assetGroupsEl.addEventListener('error', (e) => {
        const img = e.target;
        if (img && img.tagName === 'IMG' && img.classList.contains('pf-stock-logo')) {
          img.style.display = 'none';
          if (img.nextElementSibling) img.nextElementSibling.style.display = 'inline-flex';
        }
      }, true);
    }

    const privacyBtn = el('pfBtnPrivacy');
    if (privacyBtn) {
      privacyBtn.addEventListener('click', () => {
        pfState.privacy = !pfState.privacy;
        document.body.classList.toggle('privacy-on', pfState.privacy);
        privacyBtn.classList.toggle('active', pfState.privacy);
        privacyBtn.innerHTML = pfState.privacy ? ICON_EYE_OFF : ICON_EYE;
        const label = pfState.privacy ? 'Mostrar valores monetários' : 'Ocultar valores monetários';
        privacyBtn.setAttribute('aria-label', label);
        privacyBtn.setAttribute('title', label);
        const tt = el('pfChartTooltip');
        if (tt) tt.classList.add('hidden');
      });
    }

    const inlineAiBtn = el('pfBtnAnalyzeAiInline');
    if (inlineAiBtn) {
      inlineAiBtn.addEventListener('click', () => {
        const aiBtn = el('pfBtnAnalyzeAi');
        if (aiBtn) aiBtn.click();
      });
    }

    // Sub-tabs
    document.querySelectorAll('.pf-subtab').forEach(btn => {
      btn.addEventListener('click', () => switchPfTab(btn.dataset.pfTab));
    });

    // Dashboard Chart Filters
    const evoPeriodEl = el('pfEvoPeriod');
    if (evoPeriodEl) {
      evoPeriodEl.addEventListener('change', () => {
        pfState.evoPeriod = evoPeriodEl.value;
        renderEvolutionChart();
      });
    }
    const evoTypeEl = el('pfEvoType');
    if (evoTypeEl) {
      evoTypeEl.addEventListener('change', () => {
        pfState.evoType = evoTypeEl.value;
        renderEvolutionChart();
      });
    }
    const allocTypeEl = el('pfAllocTypeFilter');
    if (allocTypeEl) {
      allocTypeEl.addEventListener('change', () => {
        pfState.allocType = allocTypeEl.value;
        renderAllocationChart();
      });
    }
    const divPeriodEl = el('pfDivPeriod');
    if (divPeriodEl) {
      divPeriodEl.addEventListener('change', () => {
        pfState.divPeriod = divPeriodEl.value;
        renderMonthlyDividendsChart();
      });
    }
    const fiiToggle = el('pfFiiModeToggle');
    if (fiiToggle) {
      fiiToggle.addEventListener('click', (e) => {
        const btn = e.target.closest('[data-fii-mode]');
        if (!btn) return;
        pfState.fiiChartMode = btn.dataset.fiiMode;
        fiiToggle.querySelectorAll('[data-fii-mode]').forEach(b => b.classList.toggle('active', b === btn));
        renderFiiChart();
      });
    }

    // Profitability Tab Filters & Legend Toggles
    const rentPeriodEl = el('pfRentPeriod');
    if (rentPeriodEl) {
      rentPeriodEl.addEventListener('change', () => {
        pfState.rentPeriod = rentPeriodEl.value;
        renderProfitabilityTab();
      });
    }
    const rentTypeEl = el('pfRentType');
    if (rentTypeEl) {
      rentTypeEl.addEventListener('change', () => {
        pfState.rentType = rentTypeEl.value;
        renderProfitabilityTab();
      });
    }
    const rentLegendEl = el('pfRentLegend');
    if (rentLegendEl) {
      rentLegendEl.addEventListener('click', (e) => {
        const btn = e.target.closest('[data-bench-key]');
        if (!btn) return;
        const k = btn.dataset.benchKey;
        if (pfState.rentBenchmarks.has(k)) pfState.rentBenchmarks.delete(k);
        else pfState.rentBenchmarks.add(k);
        renderProfitabilityTab();
      });
    }
    const rentKpisEl = document.querySelector('.pf-rent-kpis');
    if (rentKpisEl) {
      rentKpisEl.addEventListener('click', (e) => {
        const btn = e.target.closest('[data-rent-kpi-toggle]');
        if (!btn) return;
        const key = btn.dataset.rentKpiToggle;
        if (pfState.rentExpandedKpis.has(key)) pfState.rentExpandedKpis.delete(key);
        else pfState.rentExpandedKpis.add(key);
        renderProfitabilityTab();
      });
    }

    // Delegated interactive hover tooltip for all portfolio charts
    const pfContent = el('portfolioContent');
    const tt = el('pfChartTooltip');
    if (pfContent && tt) {
      const formatTooltip = (kind, raw) => {
        const maskMoney = (v) => (pfState.privacy ? 'R$ •••••' : fmtMoney(v));
        if (kind === 'donut') {
          let obj = {};
          try { obj = JSON.parse(String(raw || '{}')); } catch { return ''; }
          const safeClr = sanitizeCssColor(obj.c, '#64748b');
          const valStr = pfState.privacy ? 'R$ •••••' : String(obj.v || '');
          return `<div style="display:flex;align-items:center;gap:6px;margin-bottom:3px;"><span class="pf-dot" style="background:${esc(safeClr)}"></span><strong>${esc(obj.l || '')}</strong></div>
            <div class="pf-tt-row"><span>Valor:</span><strong>${esc(valStr)}</strong></div>
            <div class="pf-tt-row"><span>Fatia:</span><strong>${esc(obj.p || '')}</strong></div>`;
        }
        if (kind === 'evo') {
          const idx = Number(raw);
          const item = (pfState.chartPayloads.evo || [])[idx];
          if (!item) return '';
          const inv = Number(item.inv) || 0, eq = Number(item.eq) || 0, diff = Number(item.diff) || 0;
          const pct = inv > 0 ? (diff / inv) * 100 : 0;
          const dCls = diff >= 0 ? 'txt-green' : 'txt-red';
          const diffDisp = pfState.privacy ? 'R$ •••••' : `${diff >= 0 ? '+' : ''}${fmtMoney(diff)}`;
          return `<div style="margin-bottom:4px;"><strong>${esc(item.label)}</strong></div>
            <div class="pf-tt-row"><span>Valor aplicado:</span><span>${maskMoney(inv)}</span></div>
            <div class="pf-tt-row"><span>${diff >= 0 ? 'Ganho de capital:' : 'Desvalorização:'}</span><strong class="${dCls}">${diffDisp} (${fmtPct(pct)})</strong></div>
            <div class="pf-tt-row" style="border-top:1px solid rgba(148,163,184,0.2);margin-top:3px;padding-top:3px;"><span>Patrimônio:</span><strong>${maskMoney(eq)}</strong></div>`;
        }
        if (kind === 'div') {
          const idx = Number(raw);
          const item = (pfState.chartPayloads.div || [])[idx];
          if (!item) return '';
          const rows = [
            ['Ações', Number(item.acao) || 0],
            ['FIIs', Number(item.fii) || 0],
            ['ETFs', Number(item.etf) || 0],
            ['BDRs', Number(item.bdr) || 0],
            ['Outros', Number(item.outros) || 0]
          ].filter(r => r[1] > 0);
          return `<div style="margin-bottom:4px;"><strong>Proventos • ${esc(item.label)}</strong></div>
            ${rows.map(r => `<div class="pf-tt-row"><span>${r[0]}:</span><span>${maskMoney(r[1])}</span></div>`).join('')}
            <div class="pf-tt-row" style="border-top:1px solid rgba(148,163,184,0.2);margin-top:3px;padding-top:3px;"><span>Total:</span><strong class="txt-green">${maskMoney(Number(item.total) || 0)}</strong></div>`;
        }
        if (kind === 'rent') {
          const ctx = pfState.rentChartCtx;
          const idx = Number(raw);
          if (!ctx || !Number.isInteger(idx) || idx < 0 || idx >= ctx.xLabels.length) return '';
          const rows = ctx.seriesDefs.map(s => {
            const val = Number(s.vals[idx] || 0);
            const vCls = val > 0.005 ? 'txt-green' : (val < -0.005 ? 'txt-red' : '');
            const sign = val > 0.005 ? '+' : '';
            return `<div class="pf-tt-row"><span style="display:inline-flex;align-items:center;gap:6px;"><span class="pf-dot" style="background:${esc(sanitizeCssColor(s.color, '#94a3b8'))}"></span>${esc(s.shortLabel)}:</span><strong class="${vCls}">${sign}${fmtPct(val)}</strong></div>`;
          }).join('');
          return `<div style="margin-bottom:4px;"><strong>${esc(ctx.xLabels[idx])}</strong></div>${rows}`;
        }
        return '';
      };
      const updateRentCrosshair = (idx) => {
        const ctx = pfState.rentChartCtx;
        const line = el('pfRentCrosshair');
        const dots = el('pfRentHoverDots');
        if (!ctx || !line || !dots) return;
        if (!Number.isInteger(idx) || idx < 0 || idx >= ctx.xLabels.length) {
          line.setAttribute('visibility', 'hidden');
          dots.innerHTML = '';
          return;
        }
        const x = ctx.xAt(idx);
        line.setAttribute('x1', x.toFixed(1));
        line.setAttribute('x2', x.toFixed(1));
        line.setAttribute('visibility', 'visible');
        dots.innerHTML = ctx.seriesDefs.map(s => {
          const y = ctx.yAt(Number(s.vals[idx] || 0));
          return `<circle cx="${x.toFixed(1)}" cy="${y.toFixed(1)}" r="3.8" fill="#0f1626" stroke="${esc(sanitizeCssColor(s.color, '#94a3b8'))}" stroke-width="2"/>`;
        }).join('');
      };
      let lastTtKey = '';
      pfContent.addEventListener('mousemove', (e) => {
        const hit = e.target.closest('[data-tt-kind]');
        if (!hit) {
          lastTtKey = '';
          tt.classList.add('hidden');
          updateRentCrosshair(-1);
          return;
        }
        const ttKey = `${hit.dataset.ttKind}::${hit.dataset.ttPayload}`;
        if (ttKey !== lastTtKey) {
          lastTtKey = ttKey;
          if (hit.dataset.ttKind === 'rent') {
            updateRentCrosshair(Number(hit.dataset.ttPayload));
          } else {
            updateRentCrosshair(-1);
          }
          const html = formatTooltip(hit.dataset.ttKind, hit.dataset.ttPayload);
          if (!html) { tt.classList.add('hidden'); return; }
          tt.innerHTML = html;
        }
        tt.classList.remove('hidden');
        const tw = tt.offsetWidth || 210;
        const th = tt.offsetHeight || 80;
        let left = e.clientX + 14;
        let top = e.clientY - th - 10;
        if (left + tw > window.innerWidth - 12) left = e.clientX - tw - 14;
        if (top < 10) top = e.clientY + 14;
        tt.style.left = `${left}px`;
        tt.style.top = `${top}px`;
      });
      pfContent.addEventListener('mouseleave', () => {
        lastTtKey = '';
        tt.classList.add('hidden');
        updateRentCrosshair(-1);
      });
    }

    // Expand / Collapse all accordion groups
    el('pfBtnExpandAll').addEventListener('click', () => {
      document.querySelectorAll('#pfAssetGroups .pf-group-card').forEach(card => {
        const key = card.dataset.groupKey;
        pfState.expandedGroups.add(key);
        card.classList.add('open');
        const hdr = card.querySelector('.pf-group-hdr');
        if (hdr) hdr.setAttribute('aria-expanded', 'true');
      });
    });
    el('pfBtnCollapseAll').addEventListener('click', () => {
      pfState.expandedGroups.clear();
      document.querySelectorAll('#pfAssetGroups .pf-group-card').forEach(card => {
        card.classList.remove('open');
        const hdr = card.querySelector('.pf-group-hdr');
        if (hdr) hdr.setAttribute('aria-expanded', 'false');
      });
    });

    // Accordion toggle & click stock row -> open Valuation Detail
    el('pfAssetGroups').addEventListener('click', (e) => {
      const hdr = e.target.closest('.pf-group-hdr[data-group-toggle]');
      if (hdr) {
        const key = hdr.dataset.groupToggle;
        const card = hdr.closest('.pf-group-card');
        if (!card) return;
        const willOpen = !card.classList.contains('open');
        if (willOpen) {
          pfState.expandedGroups.add(key);
        } else {
          pfState.expandedGroups.delete(key);
        }
        card.classList.toggle('open', willOpen);
        hdr.setAttribute('aria-expanded', willOpen ? 'true' : 'false');
        return;
      }
      const tr = e.target.closest('tr[data-pf-ticker]');
      if (!tr || tr.dataset.pfClass !== 'acao') return;
      const tk = tr.dataset.pfTicker;
      if (window.ValuationApp && typeof window.ValuationApp.hasStock === 'function' && window.ValuationApp.hasStock(tk)) {
        window.ValuationApp.openStockDetail(tk);
      } else {
        toast(`Ativo ${tk} não está na lista principal de valuation.`);
      }
    });

    // Autocomplete
    async function runAssetLookup(q, assetClass) {
      const box = el('txAutocomplete');
      const seq = ++pfState.lookupSeq;
      try {
        const resp = await fetch(`/api/portfolio/asset-lookup?q=${encodeURIComponent(q)}&asset_class=${encodeURIComponent(assetClass || '')}`);
        if (!resp.ok || seq !== pfState.lookupSeq) return;
        const data = await resp.json();
        if (seq !== pfState.lookupSeq) return;
        const items = data.items || [];
        if (items.length === 0) { box.classList.add('hidden'); return; }
        box.innerHTML = items.map((it, idx) => `
          <div class="pf-ac-item" data-ac-idx="${idx}">
            <span><strong>${esc(it.ticker)}</strong> — ${esc(it.name)}</span>
            <span class="pf-class-badge ${esc(it.assetClass)}">${esc(fmtAssetClass(it.assetClass))}${it.price ? ' • ' + fmtMoney(it.price) : ''}</span>
          </div>
        `).join('');
        box.querySelectorAll('.pf-ac-item').forEach(row => {
          row.addEventListener('click', () => {
            const it = items[Number(row.dataset.acIdx)];
            el('txTicker').value = it.ticker;
            el('txName').value = it.name || '';
            el('txClass').value = it.assetClass || 'acao';
            el('txSector').value = it.sector || '';
            if (it.price && (!el('txPrice').value.trim() || pfState.autoFilledPrice)) {
              el('txPrice').value = fmtPriceInput(it.price);
              pfState.autoFilledPrice = true;
            }
            el('txFixedIncomeWrap').classList.toggle('hidden', it.assetClass !== 'renda_fixa');
            if (it.indexer) el('txFiIndexer').value = it.indexer;
            if (it.rate !== undefined) el('txFiRate').value = fmtNum(it.rate, 2);
            if (it.isTaxExempt) el('txFiExempt').checked = true;
            box.classList.add('hidden');
          });
        });
        box.classList.remove('hidden');
      } catch {}
    }

    el('txPrice').addEventListener('input', () => {
      pfState.autoFilledPrice = false;
    });

    el('txTicker').addEventListener('input', () => {
      clearTimeout(pfState.acTimer);
      const q = el('txTicker').value.trim();
      const ac = el('txClass').value;
      const box = el('txAutocomplete');
      const allowShort = ac === 'cripto' || (ac === 'renda_fixa' && q.length >= 1);
      if (q.length < 2 && !allowShort) { box.classList.add('hidden'); return; }
      pfState.acTimer = setTimeout(() => runAssetLookup(q, ac), 200);
    });

    el('txTicker').addEventListener('focus', () => {
      const q = el('txTicker').value.trim();
      const ac = el('txClass').value;
      if (ac === 'cripto' || (ac === 'renda_fixa' && q.length === 0)) {
        runAssetLookup(q, ac);
      }
    });

    el('txTicker').addEventListener('keydown', (e) => {
      if (e.key === 'Escape') el('txAutocomplete').classList.add('hidden');
    });

    document.addEventListener('click', (e) => {
      const box = el('txAutocomplete');
      if (!box || box.classList.contains('hidden')) return;
      if (!e.target.closest('.pf-ac-wrap')) box.classList.add('hidden');
    });

    // Save Transaction
    el('btnSaveTx').addEventListener('click', async () => {
      const editId = el('txEditId').value;
      const payload = {
        assetClass: el('txClass').value,
        operation: el('txOp').value,
        ticker: el('txTicker').value.trim().toUpperCase(),
        name: el('txName').value.trim(),
        date: el('txDate').value,
        quantity: parsePt(el('txQty').value) ?? 0,
        unitPrice: parsePt(el('txPrice').value) ?? 0,
        fees: parsePt(el('txFees').value) ?? 0,
        sector: el('txSector').value.trim(),
        indexer: el('txFiIndexer').value,
        rate: parsePt(el('txFiRate').value) ?? 100,
        maturityDate: el('txFiMaturity').value,
        isTaxExempt: el('txFiExempt').checked
      };
      if (!payload.ticker || !(payload.quantity > 0)) {
        toast('Preencha ticker e quantidade válida.');
        return;
      }
      const url = editId ? `/api/portfolio/transactions/${encodeURIComponent(editId)}` : '/api/portfolio/transactions';
      const method = editId ? 'PUT' : 'POST';
      const resp = await fetch(url, {
        method,
        headers: { 'Content-Type': 'application/json', 'X-Requested-With': 'ValuationIA' },
        body: JSON.stringify(payload)
      });
      if (resp.ok) {
        el('txModal').classList.add('hidden');
        clearCachedDash();
        toast(editId ? 'Lançamento atualizado!' : 'Lançamento salvo na sua carteira!');
        loadPortfolioDashboard(false);
      } else {
        const err = await resp.json().catch(() => ({}));
        toast('Erro ao salvar: ' + (err.detail || err.error || resp.status));
      }
    });

    // Transactions edit / delete / search
    el('pfTxSearch').addEventListener('input', renderTxTable);
    el('pfTxTbody').addEventListener('click', async (e) => {
      const editBtn = e.target.closest('[data-tx-edit]');
      if (editBtn) {
        const tx = (pfState.dashboard.transactions || []).find(t => t.id === editBtn.dataset.txEdit);
        if (tx) openTxModal(tx);
        return;
      }
      const delBtn = e.target.closest('[data-tx-del]');
      if (delBtn) {
        if (!window.confirm('Tem certeza que deseja excluir este lançamento?')) return;
        try {
          const resp = await fetch(`/api/portfolio/transactions/${encodeURIComponent(delBtn.dataset.txDel)}`, {
            method: 'DELETE',
            headers: { 'X-Requested-With': 'ValuationIA' }
          });
          if (resp.ok) { clearCachedDash(); toast('Lançamento removido.'); loadPortfolioDashboard(false); }
          else toast('Erro ao remover lançamento.');
        } catch (err) {
          toast('Erro ao remover lançamento: ' + err.message);
        }
      }
    });

    // Dividends modal & Yahoo sync
    el('pfBtnAddDiv').addEventListener('click', () => {
      el('divDate').value = new Date().toISOString().slice(0, 10);
      el('divTicker').value = '';
      el('divNetVal').value = '';
      el('divModal').classList.remove('hidden');
    });
    el('closeDivModal').addEventListener('click', () => el('divModal').classList.add('hidden'));
    el('btnSaveDiv').addEventListener('click', async () => {
      const payload = {
        ticker: el('divTicker').value.trim().toUpperCase(),
        assetClass: el('divClass').value,
        type: el('divType').value,
        payDate: el('divDate').value,
        netValue: parsePt(el('divNetVal').value) ?? 0
      };
      const resp = await fetch('/api/portfolio/dividends', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', 'X-Requested-With': 'ValuationIA' },
        body: JSON.stringify(payload)
      });
      if (resp.ok) {
        el('divModal').classList.add('hidden');
        clearCachedDash();
        toast('Provento registrado!');
        loadPortfolioDashboard(false);
      } else {
        toast('Preencha ticker e valor líquido > 0.');
      }
    });
    el('pfDivTbody').addEventListener('click', async (e) => {
      const delBtn = e.target.closest('[data-div-del]');
      if (delBtn) {
        if (!window.confirm('Tem certeza que deseja excluir este provento?')) return;
        try {
          const resp = await fetch(`/api/portfolio/dividends/${encodeURIComponent(delBtn.dataset.divDel)}`, {
            method: 'DELETE',
            headers: { 'X-Requested-With': 'ValuationIA' }
          });
          if (resp.ok) { clearCachedDash(); toast('Provento excluído.'); loadPortfolioDashboard(false); }
          else toast('Erro ao excluir provento.');
        } catch (err) {
          toast('Erro ao excluir provento: ' + err.message);
        }
      }
    });
    // Upcoming Dividends filter & refresh
    const upFilter = el('pfUpDivFilter');
    if (upFilter) {
      upFilter.addEventListener('click', (e) => {
        const btn = e.target.closest('[data-up-filter]');
        if (!btn) return;
        pfState.upDivFilter = btn.dataset.upFilter;
        upFilter.querySelectorAll('[data-up-filter]').forEach(b => b.classList.toggle('active', b === btn));
        renderUpcomingDivTable();
      });
    }
    const btnRefUp = el('pfBtnRefreshUpcoming');
    if (btnRefUp) {
      btnRefUp.addEventListener('click', async () => {
        btnRefUp.disabled = true;
        btnRefUp.textContent = 'Atualizando...';
        try {
          const resp = await fetch('/api/portfolio/dividends/upcoming?refresh=1');
          const r = await resp.json();
          if (resp.ok && r.ok && pfState.dashboard) {
            pfState.dashboard.upcomingDividends = r.upcomingDividends || [];
            pfState.dashboard.upcomingDividendsSummary = r.upcomingDividendsSummary || {};
            renderUpcomingDivTable();
            toast(`Proventos futuros atualizados: ${pfState.dashboard.upcomingDividends.length} evento(s).`);
          } else {
            toast('Não foi possível atualizar os proventos futuros.');
          }
        } catch (err) {
          toast('Erro ao atualizar futuros: ' + err.message);
        } finally {
          btnRefUp.disabled = false;
          btnRefUp.textContent = 'Atualizar Futuros';
        }
      });
    }

    el('pfBtnSyncDivs').addEventListener('click', async () => {
      const btn = el('pfBtnSyncDivs');
      btn.disabled = true; btn.textContent = 'Sincronizando...';
      try {
        const resp = await fetch('/api/portfolio/dividends/sync', {
          method: 'POST',
          headers: { 'X-Requested-With': 'ValuationIA' }
        });
        const r = await resp.json().catch(() => ({}));
        if (!resp.ok || r.ok === false) {
          toast('Erro ao sincronizar proventos: ' + (r.detail || r.error || `HTTP ${resp.status}`));
          return;
        }
        const extra = Number(r.removedLegacy) > 0 ? ` • ${Number(r.removedLegacy)} duplicados antigos removidos` : '';
        clearCachedDash();
        toast(`Proventos: +${Number(r.addedCount) || 0} adicionados (${Number(r.skippedDuplicates) || 0} já existentes ignorados${extra}).`);
        loadPortfolioDashboard(false);
      } catch (err) {
        toast('Erro ao sincronizar proventos: ' + err.message);
      } finally {
        btn.disabled = false; btn.textContent = 'Sincronizar Proventos';
      }
    });

    // Rebalance
    ['tgAcao', 'tgFii', 'tgRendaFixa', 'tgEtf', 'tgBdr', 'tgCripto'].forEach(id => {
      el(id).addEventListener('input', updateTargetSumHint);
    });
    el('pfBtnCalcRebalance').addEventListener('click', async () => {
      const byClass = readTargetsInputs();
      const contribution = parsePt(el('pfContribAmount').value) ?? 0;
      try {
        const tResp = await fetch('/api/portfolio/targets', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json', 'X-Requested-With': 'ValuationIA' },
          body: JSON.stringify({ byClass })
        });
        if (!tResp.ok) {
          toast('Erro ao salvar metas de alocação.');
          return;
        }
        const resp = await fetch('/api/portfolio/rebalance', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json', 'X-Requested-With': 'ValuationIA' },
          body: JSON.stringify({ contribution, byClass })
        });
        if (!resp.ok) {
          toast('Erro ao calcular rebalanceamento.');
          return;
        }
        const reb = await resp.json();
      el('pfRebalanceTableWrap').innerHTML = `
        <div class="muted-note" style="margin-bottom:8px;">Aporte: <strong class="pf-money">${fmtMoney(reb.contribution)}</strong> • Patrimônio projetado: <strong class="pf-money">${fmtMoney(reb.projectedTotal)}</strong></div>
        <div class="table-scroll">
          <table class="intel-table">
            <thead><tr><th>Classe</th><th>Atual %</th><th>Meta %</th><th>Desvio</th><th>Sugestão R$</th><th>Ativos</th></tr></thead>
            <tbody>
              ${reb.rows.map(r => `
                <tr>
                  <td><strong>${esc(r.label)}</strong></td>
                  <td>${fmtPct(r.currentPct)}</td>
                  <td>${fmtPct(r.targetPct)}</td>
                  <td class="${r.gapPct > 0 ? 'txt-green' : (r.gapPct < 0 ? 'txt-red' : '')}">${r.gapPct > 0 ? '+' : ''}${fmtPct(r.gapPct)}</td>
                  <td class="pf-money"><strong>${fmtMoney(r.suggestedAmount)}</strong></td>
                  <td>${r.suggestedTickers && r.suggestedTickers.length ? esc(r.suggestedTickers.join(', ')) : '—'}</td>
                </tr>
              `).join('')}
            </tbody>
          </table>
        </div>
      `;
      toast('Metas salvas e rebalanceamento calculado!');
      } catch (err) {
        toast('Erro ao calcular rebalanceamento: ' + err.message);
      }
    });

    // B3 Importer (click + real drag-and-drop)
    const setSelectedB3File = (file) => {
      pfState.pendingB3File = file || null;
      el('pfSelectedFileName').textContent = file ? `${file.name} (${(file.size / 1024).toFixed(1)} KB)` : 'Nenhum arquivo selecionado';
      el('pfBtnConfirmB3').disabled = true;
      el('pfImportResult').classList.add('hidden');
    };
    el('pfB3FileInput').addEventListener('change', (e) => setSelectedB3File(e.target.files[0]));
    const dropzone = el('pfDropzone');
    if (dropzone) {
      dropzone.addEventListener('dragover', (e) => {
        e.preventDefault();
        dropzone.style.borderColor = '#38bdf8';
      });
      dropzone.addEventListener('dragleave', () => {
        dropzone.style.borderColor = '';
      });
      dropzone.addEventListener('drop', (e) => {
        e.preventDefault();
        dropzone.style.borderColor = '';
        const f = e.dataTransfer && e.dataTransfer.files ? e.dataTransfer.files[0] : null;
        if (f) setSelectedB3File(f);
      });
    }

    const uploadB3 = async (preview) => {
      if (!pfState.pendingB3File) { toast('Selecione um arquivo .xlsx ou .csv da B3 primeiro.'); return; }
      const box = el('pfImportResult');
      box.classList.remove('hidden');
      box.innerHTML = '<span class="muted-note">Lendo planilha...</span>';
      const fd = new FormData();
      fd.append('file', pfState.pendingB3File);
      fd.append('preview', preview ? 'true' : 'false');
      fd.append('skip_liquidacao', 'false');
      let resp;
      let res = {};
      try {
        resp = await fetch('/api/portfolio/import-b3', {
          method: 'POST',
          headers: { 'X-Requested-With': 'ValuationIA' },
          body: fd
        });
        res = await resp.json().catch(() => ({}));
      } catch (err) {
        box.innerHTML = `<div class="txt-red"><strong>Erro de conexão ao enviar arquivo:</strong> ${esc(err.message)}</div>`;
        el('pfBtnConfirmB3').disabled = true;
        return;
      }
      if (!resp.ok || res.ok === false) {
        box.innerHTML = `<div class="txt-red"><strong>Erro na importação:</strong> ${esc(res.detail || res.error || ('HTTP ' + resp.status))}</div>`;
        el('pfBtnConfirmB3').disabled = true;
        return;
      }
      const fmtTitle = res.formatLabel || res.formatDetected || 'Desconhecido';
      const liqN = Number(res.liquidacaoSkipped) || 0;
      const liqInfo = liqN > 0 ? ` | Liquidações ignoradas: <strong>${liqN}</strong>` : '';
      const txSample = (res.sampleTransactions || []).slice(0, 5);
      const divSample = (res.sampleDividends || []).slice(0, 5);
      const previewTxHtml = preview && txSample.length
        ? `<div style="margin-top:8px;font-size:12px;"><strong>Amostra de lançamentos:</strong><ul style="margin:4px 0 0 18px;padding:0;">${txSample.map(t => `<li>${esc(t.date)} • ${esc(t.operation)} • <strong>${esc(t.ticker)}</strong> <span class="pf-class-badge ${esc(sanitizeCssToken(t.assetClass))}">${esc(fmtAssetClass(t.assetClass))}</span> • ${fmtQty(t.quantity)} × ${fmtMoney(Number(t.unitPrice))}</li>`).join('')}</ul></div>`
        : '';
      const previewDivHtml = preview && divSample.length
        ? `<div style="margin-top:8px;font-size:12px;"><strong>Amostra de proventos:</strong><ul style="margin:4px 0 0 18px;padding:0;">${divSample.map(d => `<li>${esc(d.payDate)} • ${esc(d.type)} • <strong>${esc(d.ticker)}</strong> <span class="pf-class-badge ${esc(sanitizeCssToken(d.assetClass))}">${esc(fmtAssetClass(d.assetClass))}</span> • ${fmtMoney(Number(d.netValue))}</li>`).join('')}</ul></div>`
        : '';
      box.innerHTML = `
        <strong>${preview ? 'Pré-visualização' : 'Importação Concluída'}:</strong> <span>${esc(fmtTitle)}</span> <code>(${esc(res.formatDetected)})</code><br/>
        • Linhas lidas: <strong>${Number(res.totalRowsRead) || 0}</strong> | Lançamentos novos: <strong>${Number(res.txCount) || 0}</strong> | Proventos novos: <strong>${Number(res.divCount) || 0}</strong> | Duplicados ignorados: <strong>${Number(res.duplicatesSkipped) || 0}</strong>${liqInfo}
        ${res.warnings && res.warnings.length ? `<div class="txt-amber" style="margin-top:6px;">Avisos: ${esc(res.warnings.slice(0, 3).join(' | '))}</div>` : ''}
        ${previewTxHtml}${previewDivHtml}
      `;
      el('pfBtnConfirmB3').disabled = !preview || (res.txCount + res.divCount === 0);
      if (!preview) {
        clearCachedDash();
        toast(`Importados ${res.txCount} lançamentos e ${res.divCount} proventos!`);
        loadPortfolioDashboard(false);
      }
    };
    el('pfBtnPreviewB3').addEventListener('click', () => uploadB3(true));
    el('pfBtnConfirmB3').addEventListener('click', () => uploadB3(false));

    // Portfolio AI Modal
    el('pfBtnAnalyzeAi').addEventListener('click', async () => {
      const modal = el('pfAiModal');
      const body = el('pfAiBody');
      modal.classList.remove('hidden');
      body.innerHTML = '<p>Analisando carteira consolidada (diversificação, proventos e valuations)...</p>';
      try {
        const resp = await fetch('/api/portfolio/ai-analyze', {
          method: 'POST',
          headers: { 'X-Requested-With': 'ValuationIA' }
        });
        const res = await resp.json().catch(() => ({}));
        if (!resp.ok) {
          body.innerHTML = `<div class="ai-warn-box">Falha na análise: ${esc(res.detail || res.error || `HTTP ${resp.status}`)}</div>`;
          return;
        }
        pfState.lastWebPrompt = res.webPrompt || '';
        const think = res.thinkingLevel ? ` (${res.thinkingLevel})` : '';
        body.innerHTML = `<div class="ai-meta-bar"><span>Provedor: <strong>${esc(res.provider || '—')}</strong> • Modelo: <strong>${esc(res.modelUsed || '—')}${esc(think)}</strong> • ${esc(res.analyzedAt || '')}</span></div>` +
          mdToHtml(res.markdown || '');
      } catch (err) {
        body.innerHTML = `<div class="ai-warn-box">Falha na análise: ${esc(err.message)}</div>`;
      }
    });
    el('closePfAi').addEventListener('click', () => el('pfAiModal').classList.add('hidden'));
    el('pfBtnCopyWebPrompt').addEventListener('click', async () => {
      if (!pfState.lastWebPrompt) return;
      try {
        await copyTextToClipboard(pfState.lastWebPrompt);
        toast('Prompt da carteira copiado! Cole no Gemini Web (Ctrl+V).');
      } catch {
        toast('Não foi possível copiar automaticamente.');
      }
    });
  }

  function onAuthChanged(authSnap) {
    if (authSnap && authSnap.authenticated) {
      loadPortfolioDashboard(false);
    } else {
      resetPortfolioUi();
    }
  }

  window.ValuationPortfolio = {
    refreshQuotes: () => { clearCachedDash(); return loadPortfolioDashboard(true); },
    onAuthChanged
  };

  bindPortfolioEvents();
  if (window.ValuationAuth && window.ValuationAuth.ready) {
    window.ValuationAuth.ready.then((snap) => {
      if (snap && snap.authenticated) {
        loadPortfolioDashboard(false);
      } else {
        resetPortfolioUi();
      }
    });
  } else if (!el('portfolioView').classList.contains('hidden')) {
    loadPortfolioDashboard(false);
  }
})();
