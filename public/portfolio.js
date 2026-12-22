/* ValuationIA • B3 — Portfolio Consolidator (Investidor10-style) */
(function () {
  'use strict';

  const { parsePt, fmtMoney, fmtPct, fmtNum } = window.ValuationCore;
  const esc = (s) => (window.ValuationApp ? window.ValuationApp.escapeHtml(s) : String(s ?? ''));
  const toast = (m) => (window.ValuationApp ? window.ValuationApp.showToast(m) : console.log(m));

  const pfState = {
    dashboard: null,
    activeTab: 'assets',
    classFilter: 'all',
    expandedGroups: new Set(),
    privacy: false,
    pendingB3File: null,
    lastWebPrompt: '',
    acTimer: null,
    autoFilledPrice: false
  };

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
    if (ASSET_CLASS_DISPLAY[key]) return ASSET_CLASS_DISPLAY[key];
    return key
      .replace(/_/g, ' ')
      .replace(/\b\w/g, (ch) => ch.toUpperCase()) || '—';
  }

  const ICON_EDIT = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M12 20h9"/><path d="M16.5 3.5a2.12 2.12 0 1 1 3 3L7 19l-4 1 1-4Z"/></svg>';
  const ICON_TRASH = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polyline points="3 6 5 6 21 6"/><path d="M19 6l-1 14a2 2 0 0 1-2 2H8a2 2 0 0 1-2-2L5 6"/><path d="M10 11v6M14 11v6"/><path d="M9 6V4a1 1 0 0 1 1-1h4a1 1 0 0 1 1 1v2"/></svg>';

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

  function renderDonutChart(containerId, items, emptyText) {
    const wrap = el(containerId);
    if (!wrap) return;
    if (!items || items.length === 0) {
      wrap.innerHTML = `<div class="muted-note" style="padding:24px;">${esc(emptyText)}</div>`;
      return;
    }
    const top = items.slice(0, 7);
    if (items.length > 7) {
      const restVal = items.slice(7).reduce((a, b) => a + b.value, 0);
      const restPct = items.slice(7).reduce((a, b) => a + b.pct, 0);
      top.push({ label: 'Outros', value: restVal, pct: restPct, color: '#64748b' });
    }
    const r = 60;
    const circ = 2 * Math.PI * r;
    let offset = 0;
    const total = top.reduce((a, b) => a + b.value, 0) || 1;
    const slices = top.map(it => {
      const frac = Math.max(0, it.value / total);
      const dash = frac * circ;
      const seg = `<circle r="${r}" cx="80" cy="80" fill="transparent" stroke="${esc(it.color)}" stroke-width="22" stroke-dasharray="${dash.toFixed(2)} ${circ.toFixed(2)}" stroke-dashoffset="${(-offset).toFixed(2)}" transform="rotate(-90 80 80)"></circle>`;
      offset += dash;
      return seg;
    }).join('');

    const legend = top.map(it => `
      <div class="pf-legend-row">
        <span class="pf-legend-left"><span class="pf-dot" style="background:${esc(it.color)}"></span>${esc(it.label)}</span>
        <span><strong>${fmtPct(it.pct)}</strong> <span class="muted-note pf-money">(${fmtMoney(it.value)})</span></span>
      </div>
    `).join('');

    wrap.innerHTML = `
      <svg viewBox="0 0 160 160" width="152" height="152">
        <circle r="${r}" cx="80" cy="80" fill="transparent" stroke="#182235" stroke-width="22"></circle>
        ${slices}
        <text x="80" y="77" text-anchor="middle" fill="#94a3b8" font-size="10">${top.length} grupos</text>
        <text x="80" y="92" text-anchor="middle" fill="#f8fafc" font-size="11.5" font-weight="700">100%</text>
      </svg>
      <div class="pf-legend">${legend}</div>
    `;
  }

  function renderMonthlyDividendsChart(monthly) {
    const wrap = el('pfChartDividends');
    if (!wrap) return;
    if (!monthly || monthly.length === 0 || monthly.every(m => m.total <= 0)) {
      wrap.innerHTML = '<div class="muted-note" style="padding:36px;text-align:center;">Sem proventos registrados nos últimos 12 meses. Use "Sincronizar Proventos (Yahoo)" ou importe da B3.</div>';
      return;
    }
    const maxV = Math.max(...monthly.map(m => m.total), 1);
    const w = 520, h = 185, baseLine = 148, barW = 24;
    const gap = (w - 40) / monthly.length;
    const bars = monthly.map((m, i) => {
      const x = 22 + i * gap + (gap - barW) / 2;
      const segs = [
        { k: 'acao', c: '#38bdf8' },
        { k: 'fii', c: '#10b981' },
        { k: 'bdr', c: '#f59e0b' },
        { k: 'etf', c: '#a78bfa' },
        { k: 'outros', c: '#94a3b8' }
      ];
      let y = baseLine;
      const rects = segs.map(s => {
        const v = m[s.k] || 0;
        if (v <= 0) return '';
        const bh = Math.max(2, (v / maxV) * 116);
        y -= bh;
        return `<rect x="${x.toFixed(1)}" y="${y.toFixed(1)}" width="${barW}" height="${bh.toFixed(1)}" fill="${s.c}"></rect>`;
      }).join('');
      const topLbl = m.total > 0 ? `<text x="${(x + barW / 2).toFixed(1)}" y="${Math.max(12, y - 5).toFixed(1)}" text-anchor="middle" fill="#cbd5e1" font-size="9">${fmtNum(m.total, 0)}</text>` : '';
      return `${rects}${topLbl}<text x="${(x + barW / 2).toFixed(1)}" y="168" text-anchor="middle" fill="#94a3b8" font-size="9.5">${esc(m.label)}</text>`;
    }).join('');

    wrap.innerHTML = `<svg viewBox="0 0 ${w} ${h}" width="100%" height="${h}">${bars}</svg>`;
  }

  function renderEvolutionChart(evo) {
    const wrap = el('pfChartEvolution');
    if (!wrap) return;
    if (!evo || evo.length === 0 || evo.every(e => e.equity <= 0 && e.invested <= 0)) {
      wrap.innerHTML = '<div class="muted-note" style="padding:36px;text-align:center;">Adicione lançamentos para acompanhar a evolução patrimonial.</div>';
      return;
    }
    const maxV = Math.max(...evo.map(e => Math.max(e.equity, e.invested)), 1);
    const w = 520, h = 185, padL = 22, padR = 16, padT = 18, padB = 34;
    const iw = w - padL - padR;
    const ih = h - padT - padB;
    const xPos = (i) => padL + (evo.length > 1 ? (i / (evo.length - 1)) * iw : iw / 2);
    const yPos = (v) => padT + ih - (Math.max(0, v) / maxV) * ih;

    const eqPts = evo.map((e, i) => `${xPos(i).toFixed(1)},${yPos(e.equity).toFixed(1)}`).join(' ');
    const invPts = evo.map((e, i) => `${xPos(i).toFixed(1)},${yPos(e.invested).toFixed(1)}`).join(' ');
    const areaPts = `${xPos(0).toFixed(1)},${(padT + ih).toFixed(1)} ${eqPts} ${xPos(evo.length - 1).toFixed(1)},${(padT + ih).toFixed(1)}`;
    const labels = evo.map((e, i) => (i % 2 === 0 || i === evo.length - 1)
      ? `<text x="${xPos(i).toFixed(1)}" y="${h - 10}" text-anchor="middle" fill="#94a3b8" font-size="9.5">${esc(e.label)}</text>`
      : ''
    ).join('');

    wrap.innerHTML = `
      <svg viewBox="0 0 ${w} ${h}" width="100%" height="${h}">
        <polygon points="${areaPts}" fill="rgba(56,189,248,0.14)"></polygon>
        <polyline points="${invPts}" fill="none" stroke="#94a3b8" stroke-width="2" stroke-dasharray="4 3"></polyline>
        <polyline points="${eqPts}" fill="none" stroke="#38bdf8" stroke-width="2.5"></polyline>
        ${labels}
        <text x="${padL}" y="12" fill="#38bdf8" font-size="9.5" font-weight="600">— Patrimônio</text>
        <text x="${padL + 92}" y="12" fill="#94a3b8" font-size="9.5">-- Aplicado</text>
      </svg>
    `;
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
      if (pfState.classFilter !== 'all' && gk !== pfState.classFilter) continue;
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
      const valBadge = h.valuation ? `<span class="muted-note" title="Consenso Valuation"> • ${h.valuation.consensusCount}/4</span>` : '';
      const subLine = h.sector || '';
      const twr = Number(h.twrPct ?? h.totalReturnPct ?? 0);
      const twrCls = twr > 0.005 ? 'pos' : (twr < -0.005 ? 'neg' : 'flat');
      const twrArrow = twr > 0.005 ? '↗' : (twr < -0.005 ? '↘' : '→');

      const ativoCell = `<td class="td-ticker" title="${esc(h.name || h.ticker)}">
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

      const isOpen = pfState.classFilter !== 'all' || pfState.expandedGroups.has(meta.key);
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
      return `
        <tr>
          <td>${esc(t.date)}</td>
          <td>${esc(OP_LABELS[t.operation] || t.operation)}</td>
          <td class="td-ticker"><strong>${esc(t.ticker)}</strong><div class="ticker-name-sub">${esc(t.name && t.name !== t.ticker ? t.name : '')}</div></td>
          <td><span class="pf-class-badge ${esc(t.assetClass)}">${esc(fmtAssetClass(t.assetClass))}</span></td>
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
        <td><span class="pf-class-badge ${esc(d.assetClass)}">${esc(fmtAssetClass(d.assetClass))}</span></td>
        <td>${esc(DIV_LABELS[d.type] || d.type)}</td>
        <td>${d.quantity ? fmtNum(Number(d.quantity), 0) : '—'}</td>
        <td class="pf-money">${d.unitValue ? fmtMoney(Number(d.unitValue)) : '—'}</td>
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

  function renderVaultStatusUI(vs) {
    if (!vs) return;
    const pill = el('pfVaultBadge');
    if (pill) {
      pill.textContent = vs.locked
        ? `🔐 Cofre Bloqueado • ${vs.keyProtection}`
        : `🔒 Cofre AES • ${vs.keyProtection}`;
    }
    const secBox = el('pfSecStatusBox');
    if (secBox) {
      secBox.innerHTML = `
        <strong>Status:</strong> ${vs.locked ? 'Bloqueado' : 'Ativo e Desbloqueado'}<br/>
        <strong>Criptografia:</strong> ${esc(vs.algorithm)}<br/>
        <strong>Proteção da Chave:</strong> ${esc(vs.keyProtection)}<br/>
        <strong>Arquivo Local:</strong> <code>data/portfolio_vault.enc</code> ${vs.hasVaultFile ? '(criado)' : '(será criado no 1º lançamento)'}
      `;
    }
    const lockBtn = el('pfBtnLockVault');
    if (lockBtn) lockBtn.classList.toggle('hidden', vs.mode !== 'password');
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
    el('vaultLockCard').classList.add('hidden');
    el('portfolioContent').classList.remove('hidden');

    const k = dash.kpis || {};
    const m = dash.macro || {};
    el('pfMacroLine').textContent = `Ações • FIIs • ETFs • BDRs • Renda Fixa • Cripto — BCB: Selic ${fmtPct(m.selic)} | CDI ${fmtPct(m.cdi)} | IPCA 12M ${fmtPct(m.ipca12m)}`;
    renderVaultStatusUI(dash.vaultStatus);

    el('pfKpiTotal').textContent = fmtMoney(k.totalValue);
    el('pfKpiCount').textContent = `${k.assetsCount || 0} ativos consolidados`;
    el('pfKpiInvested').textContent = fmtMoney(k.totalInvested);

    const pCls = k.totalProfit >= 0 ? 'txt-green' : 'txt-red';
    el('pfKpiProfit').textContent = `${k.totalProfit >= 0 ? '+' : ''}${fmtMoney(k.totalProfit)}`;
    el('pfKpiProfit').className = `pf-kpi-val pf-money ${pCls}`;
    el('pfKpiProfitPct').textContent = `${k.totalProfitPct >= 0 ? '+' : ''}${fmtPct(k.totalProfitPct)} (c/ proventos)`;

    const cCls = k.capitalGain >= 0 ? 'txt-green' : 'txt-red';
    el('pfKpiCapGain').textContent = `${k.capitalGain >= 0 ? '+' : ''}${fmtMoney(k.capitalGain)}`;
    el('pfKpiCapGain').className = `pf-kpi-val pf-money ${cCls}`;
    el('pfKpiCapGainPct').textContent = `${k.capitalGainPct >= 0 ? '+' : ''}${fmtPct(k.capitalGainPct)}`;

    el('pfKpiDiv12m').textContent = fmtMoney(k.dividends12m);
    el('pfKpiYoc').textContent = `YoC: ${fmtPct(k.yocPct)} • Total: ${fmtMoney(k.dividendsTotal)}`;
    el('pfKpiProjMonthly').textContent = `${fmtMoney(k.projectedMonthlyDividend)}/mês`;
    el('pfKpiProjAnnual').textContent = `${fmtMoney(k.projectedAnnualDividend)}/ano estimado`;

    const strip = el('pfInsightsStrip');
    strip.innerHTML = (dash.insights || []).map(ins => `
      <div class="pf-insight-chip ${esc(ins.level)}">
        <strong>${esc(ins.title)}:</strong> ${esc(ins.text)}
      </div>
    `).join('');

    renderDonutChart('pfChartClass', dash.allocationByClass, 'Adicione ativos para ver a distribuição por classe.');
    renderDonutChart('pfChartSector', dash.allocationBySector, 'Adicione ativos para ver a distribuição por setor.');
    renderMonthlyDividendsChart(dash.monthlyDividends12m);
    renderEvolutionChart(dash.evolution12m);
    populateTargetsInputs(dash.targets);
    renderAssetsTable();
    renderTxTable();
    renderDivTable();
  }

  async function loadPortfolioDashboard(refreshQuotes = false) {
    try {
      const resp = await fetch(`/api/portfolio/dashboard${refreshQuotes ? '?refresh_quotes=1' : ''}`);
      if (resp.status === 423) {
        el('portfolioContent').classList.add('hidden');
        el('vaultLockCard').classList.remove('hidden');
        const vs = await fetch('/api/portfolio/vault-status').then(r => r.json());
        renderVaultStatusUI(vs);
        return;
      }
      if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
      const dash = await resp.json();
      renderDashboard(dash);
    } catch (err) {
      toast('Erro ao carregar carteira: ' + err.message);
    }
  }

  function switchPfTab(tabName) {
    pfState.activeTab = tabName;
    document.querySelectorAll('.pf-subtab').forEach(b => b.classList.toggle('active', b.dataset.pfTab === tabName));
    const map = {
      assets: 'pfTabAssets',
      transactions: 'pfTabTransactions',
      dividends: 'pfTabDividends',
      rebalance: 'pfTabRebalance',
      import: 'pfTabImport'
    };
    Object.entries(map).forEach(([k, id]) => el(id).classList.toggle('hidden', k !== tabName));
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
    el('closeTxModal').addEventListener('click', () => el('txModal').classList.add('hidden'));
    el('txClass').addEventListener('change', () => {
      const ac = el('txClass').value;
      el('txFixedIncomeWrap').classList.toggle('hidden', ac !== 'renda_fixa');
      if (ac === 'cripto' && !el('txTicker').value.trim()) {
        runAssetLookup('', 'cripto');
      } else if (ac !== 'cripto') {
        el('txAutocomplete').classList.add('hidden');
      }
    });

    el('pfBtnGoImport').addEventListener('click', () => switchPfTab('import'));
    el('pfBtnRefreshQuotes').addEventListener('click', async () => {
      const btn = el('pfBtnRefreshQuotes');
      btn.disabled = true; btn.textContent = 'Sincronizando...';
      await loadPortfolioDashboard(true);
      btn.disabled = false; btn.textContent = 'Sincronizar Cotações';
      toast('Cotações da carteira atualizadas!');
    });

    el('pfBtnPrivacy').addEventListener('click', () => {
      pfState.privacy = !pfState.privacy;
      el('portfolioView').classList.toggle('privacy-on', pfState.privacy);
      el('pfBtnPrivacy').textContent = pfState.privacy ? '👁 Mostrar' : '👁 Ocultar';
    });

    // Sub-tabs
    document.querySelectorAll('.pf-subtab').forEach(btn => {
      btn.addEventListener('click', () => switchPfTab(btn.dataset.pfTab));
    });

    // Asset class filter pills
    document.querySelectorAll('.pf-pill').forEach(btn => {
      btn.addEventListener('click', () => {
        pfState.classFilter = btn.dataset.pfClass;
        if (pfState.classFilter !== 'all') {
          pfState.expandedGroups.add(pfState.classFilter);
        }
        document.querySelectorAll('.pf-pill').forEach(p => p.classList.toggle('active', p === btn));
        renderAssetsTable();
      });
    });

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
      if (window.ValuationApp.state.stocks.some(s => s.ticker === tk)) {
        window.ValuationApp.openStockDetail(tk);
      } else {
        toast(`Ativo ${tk} não está na lista principal de valuation.`);
      }
    });

    // Autocomplete
    async function runAssetLookup(q, assetClass) {
      const box = el('txAutocomplete');
      try {
        const resp = await fetch(`/api/portfolio/asset-lookup?q=${encodeURIComponent(q)}&asset_class=${encodeURIComponent(assetClass || '')}`);
        if (!resp.ok) return;
        const data = await resp.json();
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
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload)
      });
      if (resp.ok) {
        el('txModal').classList.add('hidden');
        toast(editId ? 'Lançamento atualizado!' : 'Lançamento salvo no cofre criptografado!');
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
        const resp = await fetch(`/api/portfolio/transactions/${encodeURIComponent(delBtn.dataset.txDel)}`, { method: 'DELETE' });
        if (resp.ok) { toast('Lançamento removido.'); loadPortfolioDashboard(false); }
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
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload)
      });
      if (resp.ok) {
        el('divModal').classList.add('hidden');
        toast('Provento registrado!');
        loadPortfolioDashboard(false);
      } else {
        toast('Preencha ticker e valor líquido > 0.');
      }
    });
    el('pfDivTbody').addEventListener('click', async (e) => {
      const delBtn = e.target.closest('[data-div-del]');
      if (delBtn) {
        const resp = await fetch(`/api/portfolio/dividends/${encodeURIComponent(delBtn.dataset.divDel)}`, { method: 'DELETE' });
        if (resp.ok) { toast('Provento excluído.'); loadPortfolioDashboard(false); }
      }
    });
    el('pfBtnSyncDivs').addEventListener('click', async () => {
      const btn = el('pfBtnSyncDivs');
      btn.disabled = true; btn.textContent = 'Sincronizando...';
      try {
        const resp = await fetch('/api/portfolio/dividends/sync', { method: 'POST' });
        const r = await resp.json();
        toast(`Yahoo Finance: +${r.addedCount} proventos adicionados (${r.skippedDuplicates} duplicados ignorados).`);
        loadPortfolioDashboard(false);
      } catch (err) {
        toast('Erro ao sincronizar proventos: ' + err.message);
      } finally {
        btn.disabled = false; btn.textContent = 'Sincronizar Proventos (Yahoo)';
      }
    });

    // Rebalance
    ['tgAcao', 'tgFii', 'tgRendaFixa', 'tgEtf', 'tgBdr', 'tgCripto'].forEach(id => {
      el(id).addEventListener('input', updateTargetSumHint);
    });
    el('pfBtnCalcRebalance').addEventListener('click', async () => {
      const byClass = readTargetsInputs();
      const contribution = parsePt(el('pfContribAmount').value) ?? 0;
      await fetch('/api/portfolio/targets', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ byClass })
      });
      const resp = await fetch('/api/portfolio/rebalance', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ contribution, byClass })
      });
      if (!resp.ok) return;
      const reb = await resp.json();
      el('pfRebalanceTableWrap').innerHTML = `
        <div class="muted-note" style="margin-bottom:8px;">Aporte: <strong>${fmtMoney(reb.contribution)}</strong> • Patrimônio projetado: <strong>${fmtMoney(reb.projectedTotal)}</strong></div>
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
      fd.append('skip_liquidacao', el('pfB3SkipLiq') && el('pfB3SkipLiq').checked ? 'true' : 'false');
      let resp;
      let res = {};
      try {
        resp = await fetch('/api/portfolio/import-b3', { method: 'POST', body: fd });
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
      const liqInfo = res.liquidacaoSkipped > 0 ? ` | Liquidações ignoradas: <strong>${res.liquidacaoSkipped}</strong>` : '';
      const txSample = (res.sampleTransactions || []).slice(0, 5);
      const divSample = (res.sampleDividends || []).slice(0, 5);
      const previewTxHtml = preview && txSample.length
        ? `<div style="margin-top:8px;font-size:12px;"><strong>Amostra de lançamentos:</strong><ul style="margin:4px 0 0 18px;padding:0;">${txSample.map(t => `<li>${esc(t.date)} • ${esc(t.operation)} • <strong>${esc(t.ticker)}</strong> <span class="pf-class-badge ${esc(t.assetClass)}">${esc(t.assetClass)}</span> • ${fmtNum(Number(t.quantity), Number(t.quantity) % 1 === 0 ? 0 : 4)} × ${fmtMoney(Number(t.unitPrice))}</li>`).join('')}</ul></div>`
        : '';
      const previewDivHtml = preview && divSample.length
        ? `<div style="margin-top:8px;font-size:12px;"><strong>Amostra de proventos:</strong><ul style="margin:4px 0 0 18px;padding:0;">${divSample.map(d => `<li>${esc(d.payDate)} • ${esc(d.type)} • <strong>${esc(d.ticker)}</strong> <span class="pf-class-badge ${esc(d.assetClass)}">${esc(d.assetClass)}</span> • ${fmtMoney(Number(d.netValue))}</li>`).join('')}</ul></div>`
        : '';
      box.innerHTML = `
        <strong>${preview ? 'Pré-visualização' : 'Importação Concluída'}:</strong> <span>${esc(fmtTitle)}</span> <code>(${esc(res.formatDetected)})</code><br/>
        • Linhas lidas: <strong>${res.totalRowsRead ?? 0}</strong> | Lançamentos novos: <strong>${res.txCount}</strong> | Proventos novos: <strong>${res.divCount}</strong> | Duplicados ignorados: <strong>${res.duplicatesSkipped}</strong>${liqInfo}
        ${res.warnings && res.warnings.length ? `<div class="txt-amber" style="margin-top:6px;">Avisos: ${esc(res.warnings.slice(0, 3).join(' | '))}</div>` : ''}
        ${previewTxHtml}${previewDivHtml}
      `;
      el('pfBtnConfirmB3').disabled = !preview || (res.txCount + res.divCount === 0);
      if (!preview) {
        toast(`Importados ${res.txCount} lançamentos e ${res.divCount} proventos!`);
        loadPortfolioDashboard(false);
      }
    };
    el('pfBtnPreviewB3').addEventListener('click', () => uploadB3(true));
    el('pfBtnConfirmB3').addEventListener('click', () => uploadB3(false));

    // Vault Security Controls
    el('pfBtnSavePassword').addEventListener('click', async () => {
      const resp = await fetch('/api/portfolio/vault/password', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          currentPassword: el('pfCurPw').value,
          newPassword: el('pfNewPw').value
        })
      });
      const res = await resp.json();
      if (resp.ok && res.ok) {
        el('pfCurPw').value = '';
        el('pfNewPw').value = '';
        renderVaultStatusUI(res.vaultStatus);
        toast('Proteção criptográfica do cofre atualizada!');
      } else {
        toast('Erro: ' + (res.error || 'Verifique os campos.'));
      }
    });
    el('pfBtnLockVault').addEventListener('click', async () => {
      await fetch('/api/portfolio/vault/lock', { method: 'POST' });
      loadPortfolioDashboard(false);
    });
    el('pfBtnUnlock').addEventListener('click', async () => {
      const errBox = el('pfUnlockError');
      errBox.classList.add('hidden');
      const resp = await fetch('/api/portfolio/vault/unlock', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ password: el('pfUnlockPassword').value })
      });
      if (resp.ok) {
        el('pfUnlockPassword').value = '';
        loadPortfolioDashboard(false);
      } else {
        errBox.textContent = 'Senha mestra incorreta.';
        errBox.classList.remove('hidden');
      }
    });

    // Portfolio AI Modal
    el('pfBtnAnalyzeAi').addEventListener('click', async () => {
      const modal = el('pfAiModal');
      const body = el('pfAiBody');
      modal.classList.remove('hidden');
      body.innerHTML = '<p>Analisando carteira consolidada (diversificação, proventos e valuations)...</p>';
      try {
        const resp = await fetch('/api/portfolio/ai-analyze', { method: 'POST' });
        const res = await resp.json();
        pfState.lastWebPrompt = res.webPrompt || '';
        const think = res.thinkingLevel ? ` (${res.thinkingLevel})` : '';
        body.innerHTML = `<div class="ai-meta-bar"><span>Provedor: <strong>${esc(res.provider)}</strong> • Modelo: <strong>${esc(res.modelUsed)}${esc(think)}</strong> • ${esc(res.analyzedAt || '')}</span></div>` +
          window.ValuationApp.mdToHtml(res.markdown || '');
      } catch (err) {
        body.innerHTML = `<div class="ai-warn-box">Falha na análise: ${esc(err.message)}</div>`;
      }
    });
    el('closePfAi').addEventListener('click', () => el('pfAiModal').classList.add('hidden'));
    el('pfBtnCopyWebPrompt').addEventListener('click', async () => {
      if (!pfState.lastWebPrompt) return;
      try {
        await navigator.clipboard.writeText(pfState.lastWebPrompt);
        toast('Prompt da carteira copiado! Cole no Gemini Web (Ctrl+V).');
      } catch {
        toast('Não foi possível copiar automaticamente.');
      }
    });
  }

  bindPortfolioEvents();
})();
