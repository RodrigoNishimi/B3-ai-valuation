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
    } else if (/^-?\d{1,3}(\.\d{3})+$/.test(s)) {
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

  function enrichStock(stock, params, selic = 13.75) {
    const price = stock.price || 0;
    const dpa = stock.dpa12m > 0 ? stock.dpa12m : price * ((stock.dy || 0) / 100);
    const bazin = calcBazin(dpa, params.bazinRate, price);
    const graham = calcGraham(stock.lpa, stock.vpa, params.grahamCoef, price);
    const lynch = calcPeterLynch(stock.dy || 0, params.lynchGrowth, stock.pl);

    const fcl = stock.fclPerShare > 0 ? stock.fclPerShare : (stock.lpa > 0 ? stock.lpa * 0.82 : 0);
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
    if (quickFilters.besst && !s.isBesst) return false;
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
    sortDir = 'desc',
    ignoreAdvancedOnSearch = false
  }) {
    const hasSearch = Boolean(normalizeText(filters.search));
    let hiddenByFiltersCount = 0;

    const out = enriched.filter(s => {
      if (hasSearch && !matchesTickerQuery(s, filters.search)) return false;
      const passesFilters = passesAdvancedAndQuickFilters(s, filters, quickFilters, selectedSegments, favSet, portSet);
      if (!passesFilters) {
        if (hasSearch) hiddenByFiltersCount++;
        if (!(hasSearch && ignoreAdvancedOnSearch)) return false;
      }
      return true;
    });

    const dir = sortDir === 'asc' ? 1 : -1;
    out.sort((a, b) => {
      const getVal = (item) => {
        switch (sortKey) {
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
          default: return item[sortKey];
        }
      };
      const va = getVal(a);
      const vb = getVal(b);
      if (va === null || va === undefined) return 1;
      if (vb === null || vb === undefined) return -1;
      if (typeof va === 'string') return va.localeCompare(vb, 'pt-BR') * dir;
      return (va - vb) * dir;
    });

    return { items: out, hiddenByFiltersCount };
  }

  root.ValuationCore = {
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
    filterAndSortStocks
  };
})(typeof window !== 'undefined' ? window : globalThis);
