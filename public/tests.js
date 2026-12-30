(function () {
  'use strict';
  const C = window.ValuationCore;
  const results = [];

  function test(suite, name, fn) {
    try {
      fn();
      results.push({ suite, name, passed: true, detail: 'OK' });
    } catch (err) {
      results.push({ suite, name, passed: false, detail: err && err.message ? err.message : String(err) });
    }
  }

  function assert(cond, msg) {
    if (!cond) throw new Error(msg || 'Asserção falhou');
  }

  function assertClose(actual, expected, tol = 0.02, label = '') {
    assert(actual !== null && actual !== undefined && Number.isFinite(actual), `${label}: valor inválido (${actual})`);
    const diff = Math.abs(actual - expected);
    assert(diff <= tol, `${label}: esperado ~${expected}, obtido ${actual} (diff ${diff.toFixed(4)})`);
  }

  // 1. Parsers & Formatters
  test('Parser/Format', 'parsePt converte valores monetários, percentuais, inteiros pt-BR e decimais pequenos', () => {
    assertClose(C.parsePt('R$ 35,60'), 35.6, 0.001, 'R$ 35,60');
    assertClose(C.parsePt('12,52%'), 12.52, 0.001, '12,52%');
    assertClose(C.parsePt('1.941.400.000'), 1941400000, 0.1, 'milhar sem decimal');
    assertClose(C.parsePt('1.000'), 1000, 0.001, 'milhar 1.000');
    assertClose(C.parsePt('0.001'), 0.001, 1e-9, 'decimal com ponto 0.001');
    assertClose(C.parsePt('0.00000001'), 1e-8, 1e-12, 'satoshi com ponto');
    assertClose(C.parsePt('0,00000001'), 1e-8, 1e-12, 'satoshi com virgula');
    assertClose(C.parsePt('-0,46'), -0.46, 0.001, 'negativo');
    assert(C.parsePt('-') === null, 'hífen -> null');
    assert(C.parsePt('N/A') === null, 'N/A -> null');
    assert(C.parsePt(null) === null, 'null -> null');
  });

  test('Parser/Format', 'normalizeText remove acentos e espaços', () => {
    assert(C.normalizeText('  ITAÚSA S.A.  ') === 'itausa s.a.', 'normalização de acento');
    assert(C.normalizeText('Construção/Imóveis') === 'construcao/imoveis', 'cedilha/acento');
  });

  test('Parser/Format', 'fmtMoney, fmtPct, fmtNum e fmtInt formatam em pt-BR', () => {
    assert(C.fmtMoney(35.6) === 'R$ 35,60', 'fmtMoney');
    assert(C.fmtPct(13.75) === '13,75%', 'fmtPct');
    assert(C.fmtNum(2.143, 2) === '2,14', 'fmtNum');
    assert(C.fmtInt(344500000) === '344.500.000', 'fmtInt');
    assert(C.fmtMoney(null) === '—', 'fmtMoney null');
  });

  // 2. Valuation Formulas
  test('Valuation Bazin', 'Calcula preço-teto e margem com DPA e taxa Bazin', () => {
    const res = C.calcBazin(4.65, 6.0, 35.6);
    assertClose(res.price, 77.5, 0.02, 'Bazin price');
    assertClose(res.upside, 117.7, 0.1, 'Bazin upside');
    assert(C.calcBazin(0, 6.0, 35.6).price === null, 'DPA zero -> null');
  });

  test('Valuation Graham', 'Calcula √(22,5 × LPA × VPA) e bloqueia LPA/VPA negativos', () => {
    const res = C.calcGraham(4.73, 6.94, 22.5, 35.6);
    assertClose(res.price, 27.18, 0.02, 'Graham BBSE3');
    assertClose(res.upside, -23.66, 0.1, 'Graham upside BBSE3');
    assert(C.calcGraham(-1.5, 6.94, 22.5, 10).price === null, 'LPA negativo -> null');
    assert(C.calcGraham(2.0, -3.0, 22.5, 10).price === null, 'VPA negativo -> null');
  });

  test('Valuation Peter Lynch', 'Calcula (DY + g)/P/L e classifica corretamente', () => {
    const bbse = C.calcPeterLynch(13.07, 3.0, 7.52);
    assertClose(bbse.ratio, 2.137, 0.01, 'Lynch BBSE3');
    assert(bbse.label.startsWith('Excelente'), 'Classificação Excelente');
    const caro = C.calcPeterLynch(2.0, 3.0, 10.0);
    assertClose(caro.ratio, 0.5, 0.01, 'Lynch caro');
    assert(caro.label.startsWith('Caro'), 'Classificação Caro');
    assert(C.calcPeterLynch(5.0, 3.0, -4.0).ratio === null, 'P/L negativo -> null');
  });

  test('Valuation DCF', 'Calcula fluxo de caixa descontado de 5 anos + Gordon e protege r <= g_perp', () => {
    const dcf = C.calcDcfPrice(4.26, 6.0, 14.5, 2.5);
    assertClose(dcf, 41.74, 0.15, 'DCF BBSE3');
    assert(C.calcDcfPrice(4.26, 6.0, 2.5, 2.5) === null, 'r == gp -> null');
    assert(C.calcDcfPrice(4.26, 6.0, 2.0, 2.5) === null, 'r < gp -> null');
    assert(C.calcDcfPrice(0, 6.0, 14.5, 2.5) === null, 'FCL <= 0 -> null');
  });

  test('Preço Teto Projetivo', 'Calcula projeção de Barsi para BBSE3 e TAEE11 (Units)', () => {
    const p = C.calcProjectedTarget({
      lucroProj: 9188290000,
      projGrowth: 0,
      payout: 80,
      dyTarget: 9,
      shares: 1941400000,
      price: 35.6
    });
    assertClose(p.dpa, 3.786, 0.02, 'DPA projetivo BBSE3');
    assertClose(p.target, 42.07, 0.05, 'Preço teto projetivo BBSE3');
    assertClose(p.margin, 18.17, 0.15, 'Margem projetiva BBSE3');

    const taee = C.calcProjectedTarget({
      lucroProj: 1645600000,
      projGrowth: 0,
      payout: 80,
      dyTarget: 8,
      shares: 344500000,
      price: 39.15
    });
    assertClose(taee.dpa, 3.821, 0.02, 'DPA TAEE11 com Units ajustadas');
    assertClose(taee.target, 47.77, 0.15, 'Preço teto TAEE11 com Units ajustadas');
  });

  // 3. Quantitative AI & Value Trap
  test('Motor IA', 'Score entre 0 e 100, alerta de Value Trap e rótulo exato CAGR Receita 5A', () => {
    const trap = {
      ticker: 'TRAP3', dy: 18.0, pl: 30, roe: 3, margemLiquida: -2,
      dlEbitda: 5.2, receitasCagr5: -12, liquidez: 100000, segmentoLabel: 'Varejo/Consumo', price: 10
    };
    const ai = C.computeQuantAi(trap, { bazinPrice: 30, grahamPrice: null, dcfPrice: null, lynchRatio: 0.7 }, 13.75);
    assert(ai.score >= 0 && ai.score <= 100, 'Score fora do intervalo [0,100]');
    assert(ai.risks.some(r => r.includes('Value Trap')), 'Deveria alertar Value Trap');
    assert(ai.risks.some(r => r.includes('CAGR Receita 5A')), 'Deveria usar rótulo CAGR Receita 5A');
    assert(!ai.risks.some(r => r.includes('lucros')), 'Não deve confundir receita com lucro');
  });

  // 4. Ticker Search & Filtering
  const sampleStocks = [
    { ticker: 'BBSE3', companyName: 'BB SEGURIDADE PARTICIPAÇÕES S.A.', price: 35.6, dy: 13.07, pl: 7.52, pvp: 5.13, lpa: 4.73, vpa: 6.94, dpa12m: 4.65, fclPerShare: 4.26, margemLiquida: null, roe: 68.17, dlEbitda: null, liquidez: 327950000, segmentoLabel: 'Seguradora', isBesst: true },
    { ticker: 'PETR4', companyName: 'PETROLEO BRASILEIRO S.A. PETROBRAS', price: 41.78, dy: 8.72, pl: 3.83, pvp: 1.07, lpa: 10.91, vpa: 39.05, dpa12m: 3.64, fclPerShare: 8.73, margemLiquida: 23.85, roe: 27.82, dlEbitda: 0.85, liquidez: 2721730000, segmentoLabel: 'Petrolífera/Biocomb.', isBesst: false },
    { ticker: 'ITSA4', companyName: 'ITAÚSA S.A.', price: 13.39, dy: 8.43, pl: 7.94, pvp: 1.53, lpa: 1.69, vpa: 8.75, dpa12m: 1.13, fclPerShare: 1.52, margemLiquida: 217.48, roe: 19.3, dlEbitda: 1.89, liquidez: 524725000, segmentoLabel: 'Holding', isBesst: false },
    { ticker: 'WEGE3', companyName: 'WEG S.A.', price: 49.59, dy: 3.13, pl: 33.2, pvp: 10.43, lpa: 1.49, vpa: 4.75, dpa12m: 1.55, fclPerShare: 1.19, margemLiquida: 16.43, roe: 31.41, dlEbitda: -0.5, liquidez: 400000000, segmentoLabel: 'Bens Ind./Logística', isBesst: false }
  ];
  const defaultParams = { bazinRate: 6.0, grahamCoef: 22.5, lynchGrowth: 3.0, dcfGrowth: 6.0, dcfDiscount: 14.5, dcfPerp: 2.5 };
  const defaultFilters = { search: '', dyMin: 6, dyMax: null, plMin: 3, plMax: 15, dlMin: null, dlMax: 5, roeMin: 10, liqMin: 1000000, marginMin: 10, includeNoMargin: true };
  const emptyQuick = { favorites: false, portfolio: false, positiveAll: false };

  test('Busca Ticker', 'Pesquisa exata, sem acento e múltipla (separada por vírgula)', () => {
    assert(C.matchesTickerQuery(sampleStocks[0], 'bbse3'), 'ticker lowercase');
    assert(C.matchesTickerQuery(sampleStocks[2], 'itausa'), 'empresa sem acento');
    assert(C.matchesTickerQuery(sampleStocks[1], 'BBSE3, PETR4'), 'lista múltipla');
    assert(!C.matchesTickerQuery(sampleStocks[3], 'BBSE3, PETR4'), 'fora da lista múltipla');
  });

  test('Filtros e Ordenação', 'Busca sempre ignora filtros e preserva o Rank global real da ação', () => {
    const enriched = sampleStocks.map(s => C.enrichStock(s, defaultParams, 13.75));
    const rAll = C.filterAndSortStocks({
      enriched,
      filters: defaultFilters,
      quickFilters: emptyQuick,
      selectedSegments: new Set(),
      favSet: new Set(),
      portSet: new Set()
    });
    const rWege = C.filterAndSortStocks({
      enriched,
      filters: { ...defaultFilters, search: 'WEGE3' },
      quickFilters: emptyQuick,
      selectedSegments: new Set(),
      favSet: new Set(),
      portSet: new Set()
    });
    assert(rWege.items.length === 1 && rWege.items[0].ticker === 'WEGE3', 'Busca sempre encontra WEGE3 mesmo fora dos filtros');

    const rUnfiltered = C.filterAndSortStocks({
      enriched,
      filters: { search: '', dyMin: null, dyMax: null, plMin: null, plMax: null, dlMin: null, dlMax: null, roeMin: null, liqMin: null, marginMin: null, includeNoMargin: true },
      quickFilters: emptyQuick,
      selectedSegments: new Set(),
      favSet: new Set(),
      portSet: new Set()
    });
    const petrGlobalRank = rUnfiltered.items.findIndex(x => x.ticker === 'PETR4') + 1;
    const rPetr = C.filterAndSortStocks({
      enriched,
      filters: { ...defaultFilters, search: 'PETR4' },
      quickFilters: emptyQuick,
      selectedSegments: new Set(),
      favSet: new Set(),
      portSet: new Set()
    });
    assert(rPetr.items.length === 1 && rPetr.items[0].rank === petrGlobalRank, `Rank de PETR4 deveria ser #${petrGlobalRank}, veio #${rPetr.items[0] && rPetr.items[0].rank}`);
    assert(rAll.items.length >= 2, 'Filtros padrão continuam ativos sem busca');
  });

  test('Filtros e Ordenação', 'includeNoMargin mantém BBSE3 e filtros Minha carteira / Favoritos funcionam', () => {
    const enriched = sampleStocks.map(s => C.enrichStock(s, defaultParams, 13.75));
    const rAll = C.filterAndSortStocks({
      enriched, filters: defaultFilters, quickFilters: emptyQuick,
      selectedSegments: new Set(), favSet: new Set(), portSet: new Set()
    });
    assert(rAll.items.some(x => x.ticker === 'BBSE3'), 'BBSE3 presente com includeNoMargin=true');

    const rPort = C.filterAndSortStocks({
      enriched, filters: defaultFilters, quickFilters: { ...emptyQuick, portfolio: true },
      selectedSegments: new Set(), favSet: new Set(), portSet: new Set(['PETR4'])
    });
    assert(rPort.items.length === 1 && rPort.items[0].ticker === 'PETR4', 'Somente PETR4 está na carteira na amostra');

    const rFav = C.filterAndSortStocks({
      enriched, filters: defaultFilters, quickFilters: { ...emptyQuick, favorites: true },
      selectedSegments: new Set(), favSet: new Set(['ITSA4']), portSet: new Set()
    });
    assert(rFav.items.length === 1 && rFav.items[0].ticker === 'ITSA4', 'Somente ITSA4 é favorito na amostra');
  });

  // 5. Web AI Prompt Generator
  test('Prompt IA Web', 'buildWebAiRankingPrompt gera tabela Markdown, Selic pt-BR, Value Trap e instruções web', () => {
    const enriched = sampleStocks.slice(0, 2).map(s => C.enrichStock(s, defaultParams, 13.75));
    enriched[1].quant.risks.push('Alerta Value Trap: DY muito alto com receita em queda em 5A');
    const prompt = C.buildWebAiRankingPrompt({
      stocks: enriched,
      selic: 13.75,
      params: defaultParams,
      updatedAt: '2026-12-18T18:00:00Z',
      userNotes: 'Já tenho 25% em bancos',
      focusMode: 'dividends',
      sourceLabel: 'Selecionadas na tabela'
    });
    assert(prompt.includes('BBSE3') && prompt.includes('PETR4'), 'Deve incluir tickers selecionados');
    assert(prompt.includes('Selic BCB 13,75%'), 'Deve formatar Selic em pt-BR');
    assert(prompt.includes('Foco em Dividendos'), 'Deve aplicar modo de foco');
    assert(prompt.includes('Já tenho 25% em bancos'), 'Deve incluir observações do usuário');
    assert(prompt.includes('Alerta Value Trap'), 'Deve incluir alerta Value Trap local');
    assert(prompt.includes('Último resultado trimestral'), 'Deve instruir busca de resultados trimestrais');
    assert(prompt.includes('Fatos Relevantes'), 'Deve instruir busca de fatos relevantes');
    assert(prompt.includes('Ranking Final Recomendado'), 'Deve solicitar ranking final');
  });

  test('Prompt IA Web', 'buildWebAiStockPrompt gera Deep Dive com calculadoras personalizadas e dividendos 5A', () => {
    const enriched = C.enrichStock(sampleStocks[1], defaultParams, 13.75);
    const prompt = C.buildWebAiStockPrompt({
      stock: enriched,
      detail: {
        dpa5yAvg: 6.45,
        yearlyDivs: [{ year: 2024, total: 7.93 }, { year: 2025, total: 3.28 }],
        fundamentus: { numeroPapeis: 12888000000 }
      },
      calculators: {
        bazin: { base: '5A', dpa: 6.45, dyTarget: 6, price: 107.5, margin: 157.3 },
        graham: { lpa: 10.91, vpa: 39.05, coef: 22.5, price: 97.91, margin: 134.3 },
        lynch: { dy: 8.72, growth: 3, pl: 3.83, ratio: 3.06, label: 'Excelente (>= 2,0)' },
        proj: { lucroProj: 140000000000, growth: 0, payout: 45, dyTarget: 9, dpa: 4.89, target: 54.33, yieldPct: 11.7, margin: 30.0 },
        dcf: { fcl: 8.73, growth: 6, discount: 14.5, perp: 2.5, price: 85.47, upside: 104.6 }
      },
      selic: 13.75,
      focusMode: 'balanced'
    });
    assert(prompt.includes('Deep Dive completo de PETR4'), 'Deve mencionar PETR4');
    assert(prompt.includes('Bazin (5A)') && prompt.includes('R$ 107,50'), 'Deve incluir Bazin personalizado');
    assert(prompt.includes('Preço Teto Projetivo (Barsi)') && prompt.includes('R$ 54,33'), 'Deve incluir Projetivo');
    assert(prompt.includes('R$ 85,47'), 'Deve incluir DCF');
    assert(prompt.includes('2024: R$ 7,93') && prompt.includes('R$ 6,45'), 'Deve incluir histórico Yahoo 5A');
  });

  test('Segurança', 'escapeHtml, sanitizeHttpUrl, sanitizeImageUrl, sanitizeCssColor e sanitizeCssToken', () => {
    const scriptTag = '<scr' + 'ipt>"x"</scr' + 'ipt>';
    assert(C.escapeHtml(scriptTag).includes('&lt;script&gt;&quot;x&quot;&lt;/script&gt;'), 'escapeHtml deve escapar HTML');
    assert(C.sanitizeHttpUrl('javascript:alert(1)') === '', 'sanitizeHttpUrl deve bloquear javascript:');
    assert(C.sanitizeHttpUrl('data:text/html,<b>x</b>') === '', 'sanitizeHttpUrl deve bloquear data:');
    assert(C.sanitizeHttpUrl('https://user:pass@evil.com/x') === '', 'sanitizeHttpUrl deve bloquear credenciais embutidas');
    assert(C.sanitizeHttpUrl('https://www.rad.cvm.gov.br/doc?a=1').startsWith('https://'), 'sanitizeHttpUrl deve permitir https');
    assert(C.sanitizeImageUrl('https://icons.brapi.dev/icons/PETR4.svg').startsWith('https://icons.brapi.dev/'), 'logo brapi permitido');
    assert(C.sanitizeImageUrl('https://lh3.googleusercontent.com/avatar.png').startsWith('https://lh3.googleusercontent.com/'), 'avatar google permitido');
    assert(C.sanitizeImageUrl('http://icons.brapi.dev/icons/PETR4.svg') === '', 'logo http inseguro bloqueado');
    assert(C.sanitizeImageUrl('https://evil.example/tracker.png') === '', 'imagem de host arbitrário bloqueada');
    assert(C.sanitizeCssColor('#ff00aa') === '#ff00aa', 'sanitizeCssColor deve aceitar hex 6');
    assert(C.sanitizeCssColor('#12345', '#123456') === '#123456', 'sanitizeCssColor deve rejeitar hex 5 inválido');
    assert(C.sanitizeCssColor('red;background:url(x)', '#123456') === '#123456', 'sanitizeCssColor deve bloquear CSS injection');
    assert(C.sanitizeCssToken('compra') === 'compra', 'sanitizeCssToken válido');
    assert(C.sanitizeCssToken('compra hidden', 'safe') === 'safe', 'sanitizeCssToken bloqueia espaço/injeção');
  });

  test('Segurança', 'mdToHtml protege código inline, tabela, HTML bruto e amplificação com null-byte', () => {
    const imgTag = '<i' + 'mg src=x onerror=alert(1)>';
    const html = C.mdToHtml('### Título\n| A | B |\n|---|---|\n| `x*y*z` | ' + imgTag + ' |');
    assert(html.includes('<table class="md-table">'), 'Deve renderizar tabela Markdown');
    assert(html.includes('<code>x*y*z</code>'), 'Não deve corromper * dentro de code');
    assert(!html.includes('<i' + 'mg src='), 'Não deve permitir HTML bruto');
    const bomb = '`BIGSECRET` ' + '\u0000CODE0\u0000'.repeat(10);
    const outBomb = C.mdToHtml(bomb);
    assert((outBomb.match(/BIGSECRET/g) || []).length === 1, 'Null-byte placeholder não deve amplificar conteúdo');
  });

  test('Valuation', 'Fallback de FCL por ação usa 0.85 (paridade backend)', () => {
    const enriched = C.enrichStock({ ticker: 'TEST3', price: 20, dy: 8, pl: 5, pvp: 1, lpa: 4, vpa: 20, fclPerShare: 0, roe: 20 }, { bazinRate: 6, grahamCoef: 22.5, lynchGrowth: 3, dcfGrowth: 6, dcfDiscount: 14.5, dcfPerp: 2.5 }, 13.75);
    const expected = C.calcDcfPrice(4 * 0.85, 6, 14.5, 2.5);
    assertClose(enriched.valuations.dcfPrice, expected, 0.01, 'FCL fallback deve usar 0.85 * LPA');
  });

  // Render Summary & Expose Result
  const passed = results.filter(r => r.passed).length;
  const failed = results.length - passed;
  window.__TEST_RESULTS__ = { total: results.length, passed, failed, failures: results.filter(r => !r.passed) };

  document.getElementById('summary').innerHTML = `
    <div class="badge">Total: ${results.length}</div>
    <div class="badge ok">Aprovados: ${passed}</div>
    <div class="badge ${failed > 0 ? 'fail' : 'ok'}">Falhas: ${failed}</div>
  `;

  document.getElementById('resultsBody').innerHTML = results.map(r => `
    <tr>
      <td class="${r.passed ? 'status-pass' : 'status-fail'}">${r.passed ? 'PASS' : 'FAIL'}</td>
      <td>${C.escapeHtml(r.suite)}</td>
      <td>${C.escapeHtml(r.name)}</td>
      <td class="${r.passed ? '' : 'err-detail'}">${C.escapeHtml(r.detail)}</td>
    </tr>
  `).join('');
})();
