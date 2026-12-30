/* ValuationIA • B3 — Núcleo puro de cálculo, busca, filtro e IA (compartilhado entre App e Testes) */
(function (root) {
  'use strict';

  function normalizeText(str) {
    return String(str ?? '')
      .normalize('NFD')
      .replace(/[\u0300-\u036f]/g, '')
      .toLowerCase()
      .trim();
  }

  function parsePt(val) {
    if (val === null || val === undefined) return null;
    if (typeof val === 'number') return Number.isFinite(val) ? val : null;
    let s = String(val).trim();
    if (!s || s === '-' || s.toUpperCase() === 'N/A') return null;
    s = s.replace(/R\$/gi, '').replace(/%/g, '').replace(/\s+/g, '');
    if (s.includes(',')) {
      s = s.replace(/\./g, '').replace(',', '.');
    } else if (/^-?[1-9]\d{0,2}(\.\d{3})+$/.test(s)) {
      s = s.replace(/\./g, '');
    }
    const n = Number(s);
    return Number.isFinite(n) ? n : null;
  }

  function fmtMoney(v) {
    if (v === null || v === undefined || !Number.isFinite(v)) return '—';
    return 'R$ ' + v.toLocaleString('pt-BR', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  }

  function fmtPct(v) {
    if (v === null || v === undefined || !Number.isFinite(v)) return '—';
    return v.toLocaleString('pt-BR', { minimumFractionDigits: 2, maximumFractionDigits: 2 }) + '%';
  }

  function fmtNum(v, dec = 2) {
    if (v === null || v === undefined || !Number.isFinite(v)) return '—';
    return v.toLocaleString('pt-BR', { minimumFractionDigits: dec, maximumFractionDigits: dec });
  }

  function fmtInt(v) {
    if (v === null || v === undefined || !Number.isFinite(v) || v <= 0) return '—';
    return Math.round(v).toLocaleString('pt-BR');
  }

  function calcBazin(dpa, bazinRate, price) {
    const validDpa = dpa !== null && dpa !== undefined && dpa > 0;
    const validRate = bazinRate !== null && bazinRate !== undefined && bazinRate > 0;
    const bazinPrice = (validDpa && validRate) ? dpa / (bazinRate / 100) : null;
    const upside = (bazinPrice !== null && price > 0) ? ((bazinPrice - price) / price) * 100 : null;
    return { price: bazinPrice, upside };
  }

  function calcGraham(lpa, vpa, grahamCoef, price) {
    const valid = lpa > 0 && vpa > 0 && grahamCoef > 0;
    const grahamPrice = valid ? Math.sqrt(grahamCoef * lpa * vpa) : null;
    const upside = (grahamPrice !== null && price > 0) ? ((grahamPrice - price) / price) * 100 : null;
    return { price: grahamPrice, upside };
  }

  function calcPeterLynch(dy, growthPct, pl) {
    if (pl === null || pl === undefined || pl <= 0) {
      return { ratio: null, label: 'N/A' };
    }
    const num = (dy || 0) + (growthPct || 0);
    if (num <= 0) return { ratio: null, label: 'N/A' };
    const ratio = num / pl;
    let label = 'Caro (< 1,0)';
    if (ratio >= 2.0) label = 'Excelente (>= 2,0)';
    else if (ratio >= 1.5) label = 'Atrativo (>= 1,5)';
    else if (ratio >= 1.0) label = 'Neutro (1,0–1,5)';
    return { ratio, label };
  }

  function calcDcfPrice(fclPerShare, growthPct, discountPct, perpPct = 2.5) {
    if (!fclPerShare || fclPerShare <= 0) return null;
    const g = growthPct / 100;
    const r = discountPct / 100;
    const gp = perpPct / 100;
    if (r <= gp || r <= 0) return null;

    let pv = 0;
    let cf = fclPerShare;
    for (let yr = 1; yr <= 5; yr++) {
      cf = cf * (1 + g);
      pv += cf / Math.pow(1 + r, yr);
    }
    const tv = (cf * (1 + gp)) / (r - gp);
    const pvTv = tv / Math.pow(1 + r, 5);
    return pv + pvTv;
  }

  function calcProjectedTarget({ lucroProj, projGrowth, payout, dyTarget, shares, price }) {
    const dpa = (shares > 0 && lucroProj > 0)
      ? ((lucroProj * (1 + (projGrowth || 0) / 100)) * ((payout || 0) / 100)) / shares
      : null;
    const target = (dpa !== null && dyTarget > 0) ? dpa / (dyTarget / 100) : null;
    const yieldPct = (dpa !== null && price > 0) ? (dpa / price) * 100 : null;
    const margin = (target !== null && price > 0) ? ((target - price) / price) * 100 : null;
    return { dpa, target, yieldPct, margin };
  }

  function computeQuantAi(stock, vals, selic = 13.75) {
    let score = 50;
    const strengths = [];
    const risks = [];

    const { dy, pl, roe, margemLiquida, dlEbitda, liquidez } = stock;
    const cagrRec = (stock.receitasCagr5 !== null && stock.receitasCagr5 !== undefined)
      ? stock.receitasCagr5
      : (stock.lucrosCagr5 ?? null);

    if (dy !== null && dy !== undefined) {
      if (dy >= 10) { score += 14; strengths.push(`Dividend Yield elevado (${fmtPct(dy)})`); }
      else if (dy >= 6) { score += 9; strengths.push(`Dividend Yield acima da regra de Bazin (${fmtPct(dy)})`); }
      else if (dy < 3) { score -= 6; risks.push(`Dividend Yield baixo (${fmtPct(dy)})`); }
    }
    if (pl !== null && pl !== undefined) {
      if (pl > 0 && pl <= 8) { score += 12; strengths.push(`P/L descontado (${fmtNum(pl)}x)`); }
      else if (pl > 8 && pl <= 15) { score += 6; }
      else if (pl > 25) { score -= 10; risks.push(`P/L esticado (${fmtNum(pl)}x)`); }
      else if (pl <= 0) { score -= 20; risks.push('Prejuízo nos últimos 12 meses (P/L negativo)'); }
    }
    if (roe !== null && roe !== undefined) {
      if (roe >= 20) { score += 12; strengths.push(`ROE elevado (${fmtPct(roe)})`); }
      else if (roe >= 12) { score += 6; }
      else if (roe < 5) { score -= 10; risks.push(`ROE baixo (${fmtPct(roe)})`); }
    }
    if (margemLiquida !== null && margemLiquida !== undefined) {
      if (margemLiquida >= 20) { score += 7; strengths.push(`Margem líquida robusta (${fmtPct(margemLiquida)})`); }
      else if (margemLiquida >= 0 && margemLiquida < 5) { score -= 6; risks.push(`Margem líquida apertada (${fmtPct(margemLiquida)})`); }
      else if (margemLiquida < 0) { score -= 15; risks.push('Margem líquida negativa'); }
    }
    if (dlEbitda !== null && dlEbitda !== undefined) {
      if (dlEbitda <= 0) { score += 8; strengths.push(`Caixa líquido positivo (DL/EBITDA ${fmtNum(dlEbitda)}x)`); }
      else if (dlEbitda <= 2.5) { score += 4; }
      else if (dlEbitda > 3.8) { score -= 12; risks.push(`Alavancagem alta (DL/EBITDA ${fmtNum(dlEbitda)}x)`); }
    }
    if (cagrRec !== null && cagrRec !== undefined) {
      if (cagrRec >= 10) { score += 6; strengths.push(`CAGR Receita 5A sólido (${fmtPct(cagrRec)})`); }
      else if (cagrRec < -5) { score -= 8; risks.push(`Queda de receita em 5A (CAGR Receita 5A: ${fmtPct(cagrRec)})`); }
    }
    if (liquidez !== null && liquidez !== undefined && liquidez < 500000) {
      score -= 10;
      risks.push('Baixa liquidez diária');
    }
    if (dy !== null && dy > 14 && cagrRec !== null && cagrRec < 0) {
      score -= 5;
      risks.push('Alerta Value Trap: DY muito alto com receita em queda em 5A');
    }

    const seg = stock.segmentoLabel || '';
    let riskPremium = 1.75;
    let suggestedGrowth = 5.5;
    if (['Energia Elétrica', 'Saneamento', 'Seguradora', 'Telecomunicações'].includes(seg)) {
      riskPremium = 0.75; suggestedGrowth = 5.0;
    } else if (['Bancos', 'Holding', 'Serv. Financeiros'].includes(seg)) {
      riskPremium = 1.0; suggestedGrowth = 6.0;
    } else if (['Petrolífera/Biocomb.', 'Mineração/Sider.', 'Papel e Indústria', 'Papel e Celulose'].includes(seg)) {
      riskPremium = 2.5; suggestedGrowth = 3.5;
    } else if (['Varejo', 'Varejo/Consumo', 'Construção/Imóveis'].includes(seg)) {
      riskPremium = 2.75; suggestedGrowth = 6.5;
    }
    if (cagrRec !== null && cagrRec > 0) {
      suggestedGrowth = Math.min(12, Math.max(3, (suggestedGrowth + cagrRec) / 2));
    }
    const suggestedDiscount = Math.min(18.5, Math.max(11, selic + riskPremium));

    score = Math.max(0, Math.min(100, Math.round(score)));

    let consensusCount = 0;
    if (vals.bazinPrice && vals.bazinPrice > stock.price) consensusCount++;
    if (vals.grahamPrice && vals.grahamPrice > stock.price) consensusCount++;
    if (vals.dcfPrice && vals.dcfPrice > stock.price) consensusCount++;
    if (vals.lynchRatio && vals.lynchRatio >= 1.5) consensusCount++;

    const upsideArr = [vals.bazinUpside, vals.grahamUpside, vals.dcfUpside].filter(x => x !== null && Number.isFinite(x));
    const avgUpside = upsideArr.length ? upsideArr.reduce((a, b) => a + Math.max(-60, Math.min(150, b)), 0) / upsideArr.length : -30;
    const lynchBonus = vals.lynchRatio ? Math.min(35, Math.max(0, vals.lynchRatio * 12)) : 0;
    const composite = score * 0.65 + avgUpside * 0.45 + lynchBonus + consensusCount * 6;

    return {
      score,
      consensusCount,
      strengths,
      risks,
      suggestedGrowth: Number(suggestedGrowth.toFixed(2)),
      suggestedDiscount: Number(suggestedDiscount.toFixed(2)),
      composite
    };
  }

  function escapeHtml(str) {
    return String(str ?? '')
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;');
  }

  function _hostMatchesAllowed(hostname, allowedHosts) {
    const h = String(hostname || '').toLowerCase();
    return allowedHosts.some((entry) => {
      const rule = String(entry || '').toLowerCase().trim();
      if (!rule) return false;
      if (rule.startsWith('*.')) {
        const suffix = rule.slice(1); // '.googleusercontent.com'
        return h.endsWith(suffix) && h.length > suffix.length;
      }
      return h === rule;
    });
  }

  function sanitizeHttpUrl(raw, opts) {
    const s = String(raw ?? '').trim();
    if (!s) return '';
    try {
      const parsed = new URL(s);
      if (parsed.username || parsed.password) return '';
      const httpsOnly = Boolean(opts && opts.httpsOnly);
      const allowedProto = httpsOnly ? parsed.protocol === 'https:' : (parsed.protocol === 'https:' || parsed.protocol === 'http:');
      if (!allowedProto || !parsed.hostname) return '';
      if (opts && Array.isArray(opts.allowedHosts) && opts.allowedHosts.length > 0) {
        if (!_hostMatchesAllowed(parsed.hostname, opts.allowedHosts)) return '';
      }
      return parsed.href;
    } catch {
      return '';
    }
  }

  function sanitizeImageUrl(raw, allowedHosts) {
    const hosts = Array.isArray(allowedHosts) && allowedHosts.length > 0
      ? allowedHosts
      : ['icons.brapi.dev', '*.brapi.dev', '*.googleusercontent.com'];
    return sanitizeHttpUrl(raw, { httpsOnly: true, allowedHosts: hosts });
  }

  function sanitizeCssColor(raw, fallback = '#38bdf8') {
    const s = String(raw ?? '').trim();
    if (/^#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{4}|[0-9a-fA-F]{6}|[0-9a-fA-F]{8})$/.test(s)) return s;
    if (/^rgba?\(\s*\d{1,3}\s*,\s*\d{1,3}\s*,\s*\d{1,3}(\s*,\s*(0|1|0?\.\d+))?\s*\)$/.test(s)) return s;
    if (/^var\(--[a-zA-Z0-9_-]+\)$/.test(s)) return s;
    return fallback;
  }

  function sanitizeCssToken(raw, fallback = '') {
    const s = String(raw ?? '').trim();
    return /^[a-zA-Z0-9_-]{1,64}$/.test(s) ? s : fallback;
  }

  function mdToHtml(md) {
    const rawStr = String(md ?? '').slice(0, 100000).replace(/\u0000/g, '');
    const safe = escapeHtml(rawStr);
    const fmtInline = (t) => {
      const codeSpans = [];
      let out = t.replace(/`([^`\n]+)`/g, (_m, code) => {
        const idx = codeSpans.length;
        codeSpans.push(`<code>${code}</code>`);
        return `\u0000CODE${idx}\u0000`;
      });
      out = out
        .replace(/\*\*([^*\n]+?)\*\*/g, '<strong>$1</strong>')
        .replace(/\*([^*\n]+?)\*/g, '<em>$1</em>');
      return out.replace(/\u0000CODE(\d+)\u0000/g, (_m, i) => codeSpans[Number(i)] || '');
    };

    const lines = safe.split(/\r?\n/);
    let html = '';
    let listTag = '';
    let inTable = false;
    let tableHeaderPending = false;

    const closeList = () => {
      if (listTag) { html += `</${listTag}>`; listTag = ''; }
    };
    const closeTable = () => {
      if (inTable) { html += '</tbody></table></div>'; inTable = false; tableHeaderPending = false; }
    };

    for (const raw of lines) {
      const line = raw.trim();
      if (!line) {
        closeList();
        closeTable();
        continue;
      }
      if (/^\|.+\|$/.test(line)) {
        closeList();
        const cells = line.slice(1, -1).split('|').map(c => c.trim());
        if (cells.every(c => /^:?-{2,}:?$/.test(c))) {
          tableHeaderPending = false;
          continue;
        }
        if (!inTable) {
          html += '<div class="md-table-wrap"><table class="md-table"><thead><tr>'
            + cells.map(c => `<th>${fmtInline(c)}</th>`).join('')
            + '</tr></thead><tbody>';
          inTable = true;
          tableHeaderPending = true;
        } else {
          html += '<tr>' + cells.map(c => `<td>${fmtInline(c)}</td>`).join('') + '</tr>';
          tableHeaderPending = false;
        }
        continue;
      }
      closeTable();
      if (/^-{3,}$/.test(line)) {
        closeList();
        html += '<hr />';
      } else if (line.startsWith('#### ')) {
        closeList();
        html += `<h4>${fmtInline(line.slice(5))}</h4>`;
      } else if (line.startsWith('### ')) {
        closeList();
        html += `<h3>${fmtInline(line.slice(4))}</h3>`;
      } else if (line.startsWith('## ')) {
        closeList();
        html += `<h3>${fmtInline(line.slice(3))}</h3>`;
      } else if (line.startsWith('# ')) {
        closeList();
        html += `<h3>${fmtInline(line.slice(2))}</h3>`;
      } else if (/^[-*]\s+/.test(line)) {
        if (listTag !== 'ul') { closeList(); html += '<ul>'; listTag = 'ul'; }
        html += `<li>${fmtInline(line.replace(/^[-*]\s+/, ''))}</li>`;
      } else if (/^\d+\.\s+/.test(line)) {
        if (listTag !== 'ol') { closeList(); html += '<ol>'; listTag = 'ol'; }
        html += `<li>${fmtInline(line.replace(/^\d+\.\s+/, ''))}</li>`;
      } else {
        closeList();
        html += `<p>${fmtInline(line)}</p>`;
      }
    }
    closeList();
    closeTable();
    return html;
  }

  async function copyTextToClipboard(text) {
    const str = String(text ?? '');
    if (navigator.clipboard && window.isSecureContext) {
      await navigator.clipboard.writeText(str);
      return true;
    }
    const ta = document.createElement('textarea');
    ta.value = str;
    ta.style.position = 'fixed';
    ta.style.opacity = '0';
    document.body.appendChild(ta);
    ta.focus();
    ta.select();
    let ok = false;
    try {
      ok = document.execCommand('copy');
    } finally {
      document.body.removeChild(ta);
    }
    if (!ok) throw new Error('Não foi possível copiar para a área de transferência.');
    return true;
  }

  function enrichStock(stock, params, selic = 13.75) {
    const price = stock.price || 0;
    const dpa = stock.dpa12m > 0 ? stock.dpa12m : price * ((stock.dy || 0) / 100);
    const bazin = calcBazin(dpa, params.bazinRate, price);
    const graham = calcGraham(stock.lpa, stock.vpa, params.grahamCoef, price);
    const lynch = calcPeterLynch(stock.dy || 0, params.lynchGrowth, stock.pl);

    const fcl = stock.fclPerShare > 0 ? stock.fclPerShare : (stock.lpa > 0 ? stock.lpa * 0.85 : 0);
    const dcfPrice = calcDcfPrice(fcl, params.dcfGrowth, params.dcfDiscount, params.dcfPerp ?? 2.5);
    const dcfUpside = (dcfPrice !== null && price > 0) ? ((dcfPrice - price) / price) * 100 : null;

    const valuations = {
      bazinPrice: bazin.price,
      bazinUpside: bazin.upside,
      grahamPrice: graham.price,
      grahamUpside: graham.upside,
      lynchRatio: lynch.ratio,
      dcfPrice,
      dcfUpside
    };
    const ai = computeQuantAi(stock, valuations, selic);

    return { ...stock, valuations, aiScore: ai.score, composite: ai.composite, quant: ai };
  }

  function matchesTickerQuery(stock, query) {
    const q = normalizeText(query);
    if (!q) return true;
    const hay = normalizeText(`${stock.ticker} ${stock.companyName || ''} ${stock.segmentoLabel || ''}`);
    if (q.includes(',') || q.includes(';')) {
      const tokens = q.split(/[;,]+/).map(t => t.trim()).filter(Boolean);
      if (tokens.length === 0) return true;
      return tokens.some(tok => hay.includes(tok));
    }
    return hay.includes(q);
  }

  function passesAdvancedAndQuickFilters(s, filters, quickFilters, selectedSegments, favSet, portSet) {
    if (quickFilters.favorites && !favSet.has(s.ticker)) return false;
    if (quickFilters.portfolio && !portSet.has(s.ticker)) return false;
    if (quickFilters.positiveAll) {
      const v = s.valuations;
      if (!(v.bazinUpside > 0 && v.grahamUpside > 0 && v.dcfUpside > 0 && v.lynchRatio >= 1.5)) return false;
    }
    if (selectedSegments && selectedSegments.size > 0 && !selectedSegments.has(s.segmentoLabel)) return false;

    if (filters.dyMin !== null && (s.dy === null || s.dy < filters.dyMin)) return false;
    if (filters.dyMax !== null && (s.dy === null || s.dy > filters.dyMax)) return false;
    if (filters.plMin !== null && (s.pl === null || s.pl < filters.plMin)) return false;
    if (filters.plMax !== null && (s.pl === null || s.pl > filters.plMax)) return false;
    if (filters.dlMin !== null && s.dlEbitda !== null && s.dlEbitda < filters.dlMin) return false;
    if (filters.dlMax !== null && s.dlEbitda !== null && s.dlEbitda > filters.dlMax) return false;
    if (filters.roeMin !== null && (s.roe === null || s.roe < filters.roeMin)) return false;
    if (filters.liqMin !== null && (s.liquidez === null || s.liquidez < filters.liqMin)) return false;

    if (filters.marginMin !== null) {
      if (s.margemLiquida === null || s.margemLiquida === 0) {
        if (!filters.includeNoMargin) return false;
      } else if (s.margemLiquida < filters.marginMin) {
        return false;
      }
    }
    return true;
  }

  function filterAndSortStocks({
    enriched,
    filters,
    quickFilters,
    selectedSegments,
    favSet,
    portSet,
    sortKey = 'composite',
    sortDir = 'desc'
  }) {
    const dir = sortDir === 'asc' ? 1 : -1;
    const getSortVal = (item, key) => {
      switch (key) {
        case 'rank':
        case 'composite': return item.composite;
        case 'bazinPrice': return item.valuations.bazinPrice;
        case 'bazinUpside': return item.valuations.bazinUpside;
        case 'grahamPrice': return item.valuations.grahamPrice;
        case 'grahamUpside': return item.valuations.grahamUpside;
        case 'lynchRatio': return item.valuations.lynchRatio;
        case 'dcfPrice': return item.valuations.dcfPrice;
        case 'dcfUpside': return item.valuations.dcfUpside;
        case 'ticker': return item.ticker;
        case 'segmentoLabel': return item.segmentoLabel;
        default: return item[key];
      }
    };
    const sortList = (list, key, direction) => {
      return [...list].sort((a, b) => {
        const va = getSortVal(a, key);
        const vb = getSortVal(b, key);
        if (va === null || va === undefined) return 1;
        if (vb === null || vb === undefined) return -1;
        if (typeof va === 'string') return va.localeCompare(vb, 'pt-BR') * direction;
        return (va - vb) * direction;
      });
    };

    // Global rank across ALL stocks (never distorted by filters or search)
    const canonicalOrder = sortList(enriched, 'composite', -1);
    const canonicalRankMap = new Map(canonicalOrder.map((item, idx) => [item.ticker, idx + 1]));
    let rankMap = canonicalRankMap;
    if (sortKey !== 'rank' && sortKey !== 'composite') {
      const sortedAll = sortList(enriched, sortKey, dir);
      rankMap = new Map(sortedAll.map((item, idx) => [item.ticker, idx + 1]));
    }

    const withGlobalRank = enriched.map(s => ({
      ...s,
      rank: rankMap.get(s.ticker) || canonicalRankMap.get(s.ticker) || null
    }));

    // Search ALWAYS ignores filters and searches across all stocks
    const hasSearch = Boolean(normalizeText(filters.search));
    const filtered = withGlobalRank.filter(s => {
      if (hasSearch) return matchesTickerQuery(s, filters.search);
      return passesAdvancedAndQuickFilters(s, filters, quickFilters, selectedSegments, favSet, portSet);
    });

    const out = sortList(filtered, sortKey, dir);
    return { items: out, hiddenByFiltersCount: 0 };
  }

  function fmtDatePt(updatedAt) {
    if (updatedAt) {
      const dt = new Date(updatedAt);
      if (!Number.isNaN(dt.getTime())) {
        return dt.toLocaleString('pt-BR', { day: '2-digit', month: '2-digit', year: 'numeric', hour: '2-digit', minute: '2-digit' });
      }
    }
    return new Date().toLocaleDateString('pt-BR');
  }

  function getFocusModeLabel(focusMode) {
    switch (focusMode) {
      case 'dividends':
        return 'Foco em Dividendos / Renda Passiva (Bazin, Payout e Sustentabilidade)';
      case 'growth_value':
        return 'Valor + Crescimento / Ganho de Capital (Graham, Peter Lynch e DCF)';
      case 'balanced':
      default:
        return 'Equilibrado (Margem de Segurança + Dividendos + Qualidade)';
    }
  }

  function fmtPriceWithUpside(price, upside) {
    if (price === null || price === undefined || !Number.isFinite(price)) return '—';
    const pStr = fmtMoney(price);
    if (upside === null || upside === undefined || !Number.isFinite(upside)) return pStr;
    const sign = upside >= 0 ? '+' : '';
    return `${pStr} (${sign}${fmtNum(upside, 1)}%)`;
  }

  function buildWebAiRankingPrompt({
    stocks = [],
    selic = 13.75,
    params = {},
    updatedAt = null,
    userNotes = '',
    focusMode = 'balanced',
    sourceLabel = ''
  } = {}) {
    const list = Array.isArray(stocks) ? stocks.slice(0, 15) : [];
    const refDate = fmtDatePt(updatedAt);
    const focusLabel = getFocusModeLabel(focusMode);
    const bazinRate = params.bazinRate ?? 6.0;
    const grahamCoef = params.grahamCoef ?? 22.5;
    const lynchGrowth = params.lynchGrowth ?? 3.0;
    const dcfGrowth = params.dcfGrowth ?? 6.0;
    const dcfDiscount = params.dcfDiscount ?? 14.5;
    const dcfPerp = params.dcfPerp ?? 2.5;

    const header = [
      'Você é um analista CNPI sênior especializado em ações brasileiras da B3, valuation fundamentalista e pesquisa de mercado em tempo real.',
      '',
      `Abaixo estão os dados quantitativos e valuations calculados em **${refDate}** pelo meu sistema **ValuationIA • B3**${sourceLabel ? ` (origem: **${sourceLabel}**)` : ''}.`,
      '',
      `**Objetivo / Perfil da Análise:** ${focusLabel}`,
      `**Premissas de Valuation:** Selic BCB ${fmtPct(selic)} | Taxa Bazin ${fmtPct(bazinRate)} | Coef. Graham ${fmtNum(grahamCoef, 2)} | Cresc. Peter Lynch ${fmtPct(lynchGrowth)} | DCF (Cresc. 5A ${fmtPct(dcfGrowth)} / Desc. ${fmtPct(dcfDiscount)} / Perp. ${fmtPct(dcfPerp)})`,
      ''
    ];

    const tableHeader = [
      `### Dados Quantitativos (${list.length} ações)`,
      '| # | Ticker | Empresa | Segmento | Cotação | DY | P/L | P/VP | Marg. Líq. | ROE | DL/EBITDA | CAGR Rec. 5A | Bazin (Upside) | Graham (Upside) | Lynch | DCF (Upside) | Score IA |',
      '|---:|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|'
    ];

    const rows = list.map((s, idx) => {
      const v = s.valuations || {};
      const cagrRec = (s.receitasCagr5 !== null && s.receitasCagr5 !== undefined) ? s.receitasCagr5 : null;
      const aiScore = (s.aiScore !== null && s.aiScore !== undefined)
        ? s.aiScore
        : (s.quant && s.quant.score !== undefined ? s.quant.score : null);
      const company = s.companyName ? String(s.companyName).replace(/\|/g, ' ') : '—';
      const seg = s.segmentoLabel ? String(s.segmentoLabel).replace(/\|/g, ' ') : '—';
      const marginTxt = (s.margemLiquida === null || s.margemLiquida === undefined || s.margemLiquida === 0)
        ? '—'
        : fmtPct(s.margemLiquida);

      return `| ${idx + 1} | ${s.ticker} | ${company} | ${seg} | ${fmtMoney(s.price)} | ${fmtPct(s.dy)} | ${fmtNum(s.pl)} | ${fmtNum(s.pvp)} | ${marginTxt} | ${fmtPct(s.roe)} | ${fmtNum(s.dlEbitda)} | ${fmtPct(cagrRec)} | ${fmtPriceWithUpside(v.bazinPrice, v.bazinUpside)} | ${fmtPriceWithUpside(v.grahamPrice, v.grahamUpside)} | ${fmtNum(v.lynchRatio)} | ${fmtPriceWithUpside(v.dcfPrice, v.dcfUpside)} | ${aiScore !== null ? `${aiScore}/100` : '—'} |`;
    });

    const trapNotes = [];
    list.forEach(s => {
      const risks = (s.quant && Array.isArray(s.quant.risks)) ? s.quant.risks : [];
      const traps = risks.filter(r => /value trap/i.test(String(r)));
      if (traps.length > 0) {
        trapNotes.push(`- **${s.ticker}:** ${traps.join('; ')}`);
      }
    });

    const parts = [...header, ...tableHeader, ...rows, ''];
    if (trapNotes.length > 0) {
      parts.push('**Alertas locais de possível Value Trap detectados:**');
      parts.push(...trapNotes);
      parts.push('');
    }

    const trimmedNotes = String(userNotes || '').trim();
    if (trimmedNotes) {
      parts.push(`**Observações / Perfil do Investidor:** ${trimmedNotes}`);
      parts.push('');
    }

    parts.push(
      '### Pesquisa Obrigatória na Internet',
      'Antes de concluir, **pesquise na web** (sites de RI das empresas, CVM e portais financeiros confiáveis como InfoMoney, Valor, Brazil Journal, StatusInvest/Investidor10) para **cada um dos tickers acima**:',
      '1. **Último resultado trimestral divulgado:** evolução de receita, EBITDA, lucro líquido, geração de caixa, alavancagem e tendências YoY/QoQ;',
      '2. **Fatos Relevantes, Comunicados ao Mercado e Dividendos/JCP** anunciados nos últimos 6 meses (incluindo datas-com e mudanças de payout);',
      '3. **Catalisadores, *guidance*, contexto macro/setorial** (considerando Selic atual de ' + fmtPct(selic) + ') e **riscos ocultos / *value traps*** que os múltiplos passados ainda não refletem.',
      '',
      '### Estrutura da Resposta Esperada',
      '1. **Ranking Final Recomendado (do 1º ao último lugar)** em tabela Markdown:',
      '   `| Posição | Ticker | Nota 0–10 | Veredito | Preço-teto Consenso | Motivo Principal |`',
      '2. **Análise Individual Resumida:** cruze os indicadores quantitativos enviados acima com os resultados trimestrais e fatos relevantes encontrados na web;',
      '3. **Top 3 Melhores Oportunidades para Investir no Momento** (com tese e faixa de entrada) + **Ações para Aguardar ou Evitar (*Value Traps*)**;',
      '4. **Checklist de Monitoramento** para os próximos balanços e lista das **fontes e datas consultadas**.',
      '',
      'Use os números fornecidos acima como base quantitativa e sinalize explicitamente se encontrar algum dado mais recente ou divergente na pesquisa web. Termine lembrando que a análise é informativa e não constitui recomendação oficial de investimento.'
    );

    return parts.join('\n');
  }

  function buildWebAiStockPrompt({
    stock,
    detail = null,
    calculators = {},
    selic = 13.75,
    updatedAt = null,
    userNotes = '',
    focusMode = 'balanced'
  } = {}) {
    if (!stock || !stock.ticker) return '';
    const refDate = fmtDatePt(updatedAt);
    const focusLabel = getFocusModeLabel(focusMode);
    const fd = (detail && detail.fundamentus) || {};
    const sharesVal = fd.numeroPapeis || stock.numeroPapeis || null;
    const unitNote = (fd.unitFactor && fd.unitFactor >= 2)
      ? ` (equivalente em Units, fator 1:${fd.unitFactor} sobre ${fmtInt(fd.numeroPapeisRaw)} ações)`
      : '';
    const cagrRec = (stock.receitasCagr5 !== null && stock.receitasCagr5 !== undefined) ? stock.receitasCagr5 : null;
    const aiScore = (stock.aiScore !== null && stock.aiScore !== undefined)
      ? stock.aiScore
      : (stock.quant && stock.quant.score !== undefined ? stock.quant.score : null);

    const bazin = calculators.bazin || {};
    const graham = calculators.graham || {};
    const lynch = calculators.lynch || {};
    const proj = calculators.proj || {};
    const dcf = calculators.dcf || {};

    const parts = [
      'Você é um analista CNPI sênior especializado em ações brasileiras da B3 e valuation fundamentalista.',
      '',
      `Faça um **Deep Dive completo de ${stock.ticker} (${stock.companyName || stock.ticker})** combinando os dados do meu sistema **ValuationIA • B3** (atualizados em **${refDate}**) com **pesquisa obrigatória na internet**.`,
      '',
      `**Objetivo / Perfil da Análise:** ${focusLabel}`,
      `**Contexto Macro:** Selic BCB ${fmtPct(selic)}`,
      '',
      `### Indicadores Fundamentalistas — ${stock.ticker}`,
      `- **Segmento:** ${stock.segmentoLabel || '—'}`,
      `- **Cotação Atual:** ${fmtMoney(stock.price)}`,
      `- **Dividend Yield (12M):** ${fmtPct(stock.dy)}`,
      `- **P/L:** ${fmtNum(stock.pl)} | **P/VP:** ${fmtNum(stock.pvp)}`,
      `- **LPA:** ${fmtMoney(stock.lpa)} | **VPA:** ${fmtMoney(stock.vpa)}`,
      `- **Margem Líquida:** ${(stock.margemLiquida === null || stock.margemLiquida === undefined || stock.margemLiquida === 0) ? '—' : fmtPct(stock.margemLiquida)} | **ROE:** ${fmtPct(stock.roe)}`,
      `- **DL/EBITDA:** ${fmtNum(stock.dlEbitda)} | **CAGR Receita 5A:** ${fmtPct(cagrRec)}`,
      `- **Liquidez Diária:** ${fmtMoney(stock.liquidez)}`,
      `- **Nº de Papéis:** ${fmtInt(sharesVal)}${unitNote}`,
      `- **Score IA Local:** ${aiScore !== null ? `${aiScore}/100` : '—'}`
    ];

    if (stock.quant && Array.isArray(stock.quant.strengths) && stock.quant.strengths.length > 0) {
      parts.push(`- **Pontos Fortes (motor local):** ${stock.quant.strengths.join('; ')}`);
    }
    if (stock.quant && Array.isArray(stock.quant.risks) && stock.quant.risks.length > 0) {
      parts.push(`- **Riscos / Alertas (motor local):** ${stock.quant.risks.join('; ')}`);
    }

    parts.push(
      '',
      '### Minhas Calculadoras de Valuation Atuais',
      `- **Bazin (${bazin.base || '12M'}):** DPA ${fmtMoney(bazin.dpa)} | DY desejado ${fmtPct(bazin.dyTarget)} → Preço-teto **${fmtMoney(bazin.price)}** (Margem: **${fmtPct(bazin.margin)}**)`,
      `- **Graham:** LPA ${fmtNum(graham.lpa)} | VPA ${fmtNum(graham.vpa)} | Coef. ${fmtNum(graham.coef ?? 22.5)} → Preço-teto **${fmtMoney(graham.price)}** (Margem: **${fmtPct(graham.margin)}**)`,
      `- **Peter Lynch:** DY ${fmtPct(lynch.dy)} | Cresc. ${fmtPct(lynch.growth)} | P/L ${fmtNum(lynch.pl)} → Indicador **${fmtNum(lynch.ratio)}** (${lynch.label || '—'})`,
      `- **Preço Teto Projetivo (Barsi):** Lucro proj. ${fmtMoney(proj.lucroProj)} | Cresc. ${fmtPct(proj.growth)} | Payout ${fmtPct(proj.payout)} | DY alvo ${fmtPct(proj.dyTarget)} → DPA proj. ${fmtMoney(proj.dpa)} | Preço-teto **${fmtMoney(proj.target)}** | Yield proj. ${fmtPct(proj.yieldPct)} (Margem: **${fmtPct(proj.margin)}**)`,
      `- **Fluxo de Caixa Descontado (DCF):** FCL/Ação ${fmtMoney(dcf.fcl)} | Cresc. 5A ${fmtPct(dcf.growth)} | Desc. (WACC/Ke) ${fmtPct(dcf.discount)} | Perp. ${fmtPct(dcf.perp ?? 2.5)} → Preço-teto **${fmtMoney(dcf.price)}** (Upside/Downside: **${fmtPct(dcf.upside)}**)`
    );

    if (detail && Array.isArray(detail.yearlyDivs) && detail.yearlyDivs.length > 0) {
      const divsStr = detail.yearlyDivs
        .slice(-6)
        .map(d => `${d.year}: ${fmtMoney(d.total)}`)
        .join(' | ');
      parts.push(
        '',
        '### Histórico de Dividendos Anuais (Yahoo Finance)',
        `- ${divsStr}`,
        detail.dpa5yAvg ? `- **Média móvel 5 anos (DPA 5A):** ${fmtMoney(detail.dpa5yAvg)}` : ''
      );
    }

    const trimmedNotes = String(userNotes || '').trim();
    if (trimmedNotes) {
      parts.push('', `**Observações / Perfil do Investidor:** ${trimmedNotes}`);
    }

    parts.push(
      '',
      '### Pesquisa Obrigatória na Internet',
      `Pesquise na web (RI de **${stock.ticker}**, CVM e portais financeiros confiáveis) informações recentes sobre:`,
      '1. **Último balanço trimestral divulgado:** receita, EBITDA, lucro líquido, geração de caixa, dívida e evolução YoY/QoQ;',
      '2. **Fatos Relevantes, Comunicados e anúncios de Dividendos/JCP** dos últimos 6 meses;',
      '3. ***Guidance*, projetos/Capex, concorrência, cenário regulatório e riscos** relevantes para os próximos 12–24 meses.',
      '',
      '### Estrutura da Resposta Esperada',
      '1. **Veredito:** (`Compra Forte` / `Compra` / `Aguardar` / `Evitar`), nota 0–10 e preço-teto consenso;',
      '2. **Revisão crítica das minhas premissas de valuation acima** (o DPA do Bazin é recorrente? o Payout/Lucro projetivo do Barsi é realista? o crescimento e desconto do DCF fazem sentido para o risco atual?);',
      '3. **Principais catalisadores e riscos** (incluindo risco de *value trap*, governança ou ciclo setorial);',
      '4. **O que monitorar nos próximos resultados trimestrais** e lista das **fontes e datas consultadas**.',
      '',
      'Use os dados acima como base quantitativa e sinalize qualquer número mais recente encontrado na pesquisa web. Termine informando que a análise é informativa e não constitui recomendação oficial de investimento.'
    );

    return parts.filter((line, idx, arr) => !(line === '' && arr[idx - 1] === '')).join('\n');
  }

  root.ValuationCore = {
    escapeHtml,
    sanitizeHttpUrl,
    sanitizeImageUrl,
    sanitizeCssColor,
    sanitizeCssToken,
    mdToHtml,
    copyTextToClipboard,
    normalizeText,
    parsePt,
    fmtMoney,
    fmtPct,
    fmtNum,
    fmtInt,
    calcBazin,
    calcGraham,
    calcPeterLynch,
    calcDcfPrice,
    calcProjectedTarget,
    computeQuantAi,
    enrichStock,
    matchesTickerQuery,
    filterAndSortStocks,
    buildWebAiRankingPrompt,
    buildWebAiStockPrompt
  };
})(typeof window !== 'undefined' ? window : globalThis);
