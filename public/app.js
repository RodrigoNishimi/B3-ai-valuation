/* ValuationIA • B3 — Frontend SPA */
(function () {
'use strict';

const state = {
  stocks: [],
  filtered: [],
  selic: 13.75,
  updatedAt: null,
  userState: {
    favorites: [],
    portfolio: [],
    projections: {},
    presets: {}
  },
  config: {
    aiProvider: 'local',
    model: 'gemini-helium',
    thinkingLevel: 'XHIGH',
    hasApiKey: false,
    allowFallback: false,
    useWebIntel: true,
    rpmLimit: 5,
    tpmLimit: 250000,
    rpdLimit: 20,
    aiCacheMinutes: 360,
    quota: null
  },
  sortKey: 'composite',
  sortDir: 'desc',
  page: 1,
  pageSize: 20,
  selectedSegments: new Set(),
  selectedPromptTickers: new Set(),
  realPortfolioTickers: new Set(),
  aiHubMode: 'ranking',
  aiHubTab: 'web',
  aiHubSource: 'top10',
  quickFilters: {
    favorites: false,
    portfolio: false,
    positiveAll: false
  },
  currentIntelTab: 'news',
  detailBazinBase: '12M'
};

const {
  escapeHtml, sanitizeHttpUrl, sanitizeImageUrl, sanitizeCssToken, mdToHtml, copyTextToClipboard,
  parsePt, fmtMoney, fmtPct, fmtNum, fmtInt,
  calcBazin, calcGraham, calcPeterLynch, calcDcfPrice, calcProjectedTarget,
  computeQuantAi, enrichStock, filterAndSortStocks,
  buildWebAiRankingPrompt, buildWebAiStockPrompt
} = window.ValuationCore;

function showToast(msg) {
  const el = document.getElementById('toast');
  el.textContent = msg;
  el.classList.remove('hidden');
  clearTimeout(showToast._t);
  showToast._t = setTimeout(() => el.classList.add('hidden'), 3200);
}

// ===== Valuation Engine (Shared Formulas via ValuationCore) =====
function getValuationParams() {
  const bazinRate = parsePt(document.getElementById('pBazinRate').value) ?? 6.0;
  const grahamCoef = parsePt(document.getElementById('pGrahamCoef').value) ?? 22.5;
  const lynchGrowth = parsePt(document.getElementById('pLynchGrowth').value) ?? 3.0;
  const dcfGrowth = parsePt(document.getElementById('pDcfGrowth').value) ?? 6.0;
  const dcfDiscount = parsePt(document.getElementById('pDcfDiscount').value) ?? 14.5;
  return { bazinRate, grahamCoef, lynchGrowth, dcfGrowth, dcfDiscount, dcfPerp: 2.5 };
}

// ===== Filtering & Sorting =====
function getFilterValues() {
  const q = document.getElementById('tableTickerSearch').value || '';
  return {
    search: q.trim(),
    dyMin: parsePt(document.getElementById('fDyMin').value),
    dyMax: parsePt(document.getElementById('fDyMax').value),
    plMin: parsePt(document.getElementById('fPlMin').value),
    plMax: parsePt(document.getElementById('fPlMax').value),
    dlMin: parsePt(document.getElementById('fDlMin').value),
    dlMax: parsePt(document.getElementById('fDlMax').value),
    roeMin: parsePt(document.getElementById('fRoeMin').value),
    liqMin: parsePt(document.getElementById('fLiqMin').value),
    marginMin: parsePt(document.getElementById('fMarginMin').value),
    includeNoMargin: document.getElementById('fIncludeNoMargin').checked
  };
}

function syncSearchInputs(val) {
  const tblEl = document.getElementById('tableTickerSearch');
  if (tblEl && tblEl.value !== val) tblEl.value = val;
  const hasTxt = String(val || '').trim().length > 0;
  const clearBtn = document.getElementById('tableTickerSearchClear');
  if (clearBtn) clearBtn.classList.toggle('hidden', !hasTxt);
}

function updateActiveFiltersBadge(f) {
  const badge = document.getElementById('activeFiltersBadge');
  if (!badge) return;
  let count = 0;
  ['dyMin', 'dyMax', 'plMin', 'plMax', 'dlMin', 'dlMax', 'roeMin', 'liqMin', 'marginMin'].forEach(k => {
    if (f[k] !== null && f[k] !== undefined) count += 1;
  });
  if (state.selectedSegments.size > 0) count += 1;
  Object.values(state.quickFilters).forEach(active => {
    if (active) count += 1;
  });
  badge.textContent = count === 0 ? 'Sem filtros' : (count === 1 ? '1 filtro ativo' : `${count} filtros ativos`);
  badge.classList.toggle('has-filters', count > 0);
}

function applyFiltersAndRender() {
  const params = getValuationParams();
  const f = getFilterValues();
  updateActiveFiltersBadge(f);
  const favSet = new Set(state.userState.favorites || []);
  const portSet = state.realPortfolioTickers;

  const enriched = state.stocks.map(s => enrichStock(s, params, state.selic));
  const { items } = filterAndSortStocks({
    enriched,
    filters: f,
    quickFilters: state.quickFilters,
    selectedSegments: state.selectedSegments,
    favSet,
    portSet,
    sortKey: state.sortKey,
    sortDir: state.sortDir
  });

  state.filtered = items;
  renderRankingTable();
}

function buildPaginationItems(current, totalPages) {
  if (totalPages <= 7) {
    return Array.from({ length: totalPages }, (_, i) => i + 1);
  }
  const items = [1];
  const left = Math.max(2, current - 1);
  const right = Math.min(totalPages - 1, current + 1);
  if (left > 2) items.push('...');
  for (let p = left; p <= right; p++) items.push(p);
  if (right < totalPages - 1) items.push('...');
  items.push(totalPages);
  return items;
}

function renderPaginationControls(totalPages) {
  const wrap = document.getElementById('paginationControls');
  if (!wrap) return;
  if (state.filtered.length === 0) {
    wrap.innerHTML = '';
    return;
  }
  const cur = state.page;
  const parts = [];
  parts.push(`<button type="button" class="pg-btn" data-page="${cur - 1}" ${cur <= 1 ? 'disabled' : ''} aria-label="Página anterior">« Anterior</button>`);
  buildPaginationItems(cur, totalPages).forEach(it => {
    if (it === '...') {
      parts.push('<span class="pg-ellipsis">…</span>');
    } else {
      parts.push(`<button type="button" class="pg-btn${it === cur ? ' active' : ''}" data-page="${it}" ${it === cur ? 'aria-current="page"' : ''}>${it}</button>`);
    }
  });
  parts.push(`<button type="button" class="pg-btn" data-page="${cur + 1}" ${cur >= totalPages ? 'disabled' : ''} aria-label="Próxima página">Próxima »</button>`);
  wrap.innerHTML = parts.join('');
}

function renderRankingTable() {
  const tbody = document.getElementById('rankingTbody');
  const total = state.filtered.length;
  const totalPages = Math.max(1, Math.ceil(total / state.pageSize));
  state.page = Math.max(1, Math.min(state.page, totalPages));
  const startIdx = (state.page - 1) * state.pageSize;
  const slice = state.filtered.slice(startIdx, startIdx + state.pageSize);
  const favSet = new Set(state.userState.favorites || []);

  document.getElementById('filteredCount').textContent = total;
  document.getElementById('shownCount').textContent = total === 0 ? '0' : `${startIdx + 1}–${startIdx + slice.length}`;
  renderPaginationControls(totalPages);

  if (slice.length === 0) {
    tbody.innerHTML = `<tr><td colspan="16" style="padding:28px;color:#8b9bb4;">Nenhuma ação encontrada com os filtros atuais. Clique em "Limpar tudo" ou ajuste os critérios.</td></tr>`;
    syncPromptSelectionUi();
    return;
  }

  const rowsHtml = slice.map((s, idx) => {
    const isFav = favSet.has(s.ticker);
    const isSel = state.selectedPromptTickers.has(s.ticker);
    const displayRank = s.rank ?? (startIdx + idx + 1);
    const v = s.valuations;
    const initials = s.ticker.slice(0, 2);

    const scoreCls = s.aiScore >= 75 ? 'score-high' : (s.aiScore >= 55 ? 'score-mid' : 'score-low');
    const upTag = (u) => {
      if (u === null || u === undefined) return '';
      const cls = u >= 0 ? 'txt-green' : 'txt-red';
      const sign = u >= 0 ? '+' : '';
      return `<span class="val-upside-tag ${cls}">${sign}${fmtNum(u, 1)}%</span>`;
    };

    const marginStr = (s.margemLiquida === null || s.margemLiquida === 0) ? '-' : fmtPct(s.margemLiquida);

    return `
      <tr data-ticker="${escapeHtml(s.ticker)}" class="${isSel ? 'row-selected' : ''}">
        <td class="col-check">
          <input type="checkbox" class="row-prompt-cb" data-action="select-prompt" data-ticker="${escapeHtml(s.ticker)}" aria-label="Selecionar ${escapeHtml(s.ticker)} para Análise IA" ${isSel ? 'checked' : ''} />
        </td>
        <td class="col-icon">
          <button type="button" class="row-icon-btn ${isFav ? 'fav-active' : ''}" data-action="fav" data-ticker="${escapeHtml(s.ticker)}" title="Favoritar">★</button>
        </td>
        <td class="rank-num">#${displayRank}</td>
        <td class="td-ticker">
          <div class="ticker-cell">
            ${sanitizeImageUrl(s.logo)
              ? `<img class="ticker-logo" src="${escapeHtml(sanitizeImageUrl(s.logo))}" alt="${escapeHtml(s.ticker)}" referrerpolicy="no-referrer" /><span class="ticker-fallback" style="display:none;">${escapeHtml(initials)}</span>`
              : `<span class="ticker-fallback" style="display:inline-flex;">${escapeHtml(initials)}</span>`}
            <div>
              <span class="ticker-sym">${escapeHtml(s.ticker)}</span>
              <div class="ticker-name-sub" title="${escapeHtml(s.companyName || '')}">${escapeHtml(s.companyName && s.companyName !== s.ticker ? s.companyName : '')}</div>
            </div>
          </div>
        </td>
        <td>${fmtMoney(s.price)}</td>
        <td><span class="seg-pill seg-${escapeHtml(sanitizeCssToken(s.segmentoColor, 'slate'))}" title="${escapeHtml(s.segment || s.segmentoLabel)}">${escapeHtml(s.segmentoLabel)}</span></td>
        <td>${fmtPct(s.dy)}</td>
        <td>${fmtNum(s.pl)}</td>
        <td>${marginStr}</td>
        <td>${fmtPct(s.roe)}</td>
        <td>${s.dlEbitda !== null ? fmtNum(s.dlEbitda) : '—'}</td>
        <td class="col-bazin"><span class="val-above">${fmtMoney(v.bazinPrice)}</span>${upTag(v.bazinUpside)}</td>
        <td class="col-graham"><span class="val-above">${fmtMoney(v.grahamPrice)}</span>${upTag(v.grahamUpside)}</td>
        <td class="col-lynch"><span class="${v.lynchRatio !== null && Number.isFinite(v.lynchRatio) ? (v.lynchRatio >= 1.5 ? 'txt-green' : (v.lynchRatio < 1 ? 'txt-red' : '')) : ''}">${fmtNum(v.lynchRatio)}</span></td>
        <td class="col-dcf"><span class="val-above">${fmtMoney(v.dcfPrice)}</span>${upTag(v.dcfUpside)}</td>
        <td><span class="score-badge ${scoreCls}">${s.aiScore}</span></td>
      </tr>
    `;
  }).join('');

  tbody.innerHTML = rowsHtml;
  syncPromptSelectionUi();
}

function syncPromptSelectionUi() {
  const count = state.selectedPromptTickers.size;
  const badge = document.getElementById('aiHubCountBadge');
  if (badge) {
    badge.textContent = String(count);
    badge.classList.toggle('hidden', count === 0);
  }
  const master = document.getElementById('chkSelectAllVisible');
  if (master) {
    const startIdx = (state.page - 1) * state.pageSize;
    const visible = state.filtered.slice(startIdx, startIdx + state.pageSize);
    if (visible.length === 0) {
      master.checked = false;
      master.indeterminate = false;
    } else {
      const selVisible = visible.filter(s => state.selectedPromptTickers.has(s.ticker)).length;
      master.checked = selVisible === visible.length;
      master.indeterminate = selVisible > 0 && selVisible < visible.length;
    }
  }
}

function getPromptSourceLabel(source) {
  switch (source) {
    case 'selected': return 'Selecionadas na tabela';
    case 'top10': return 'Top 10 do Ranking filtrado';
    case 'favorites': return 'Favoritos';
    case 'portfolio': return 'Minha Carteira';
    default: return 'Top 10 do Ranking filtrado';
  }
}

function getStocksForPromptSource(source) {
  const params = getValuationParams();
  const allEnriched = state.stocks.map(s => enrichStock(s, params, state.selic));
  const allByTicker = new Map(allEnriched.map(s => [s.ticker, s]));
  const filteredByTicker = new Map(state.filtered.map(s => [s.ticker, s]));

  switch (source) {
    case 'selected': {
      const out = [];
      state.filtered.forEach(s => {
        if (state.selectedPromptTickers.has(s.ticker)) out.push(s);
      });
      state.selectedPromptTickers.forEach(tk => {
        if (!filteredByTicker.has(tk) && allByTicker.has(tk)) out.push(allByTicker.get(tk));
      });
      return out.slice(0, 15);
    }
    case 'top10':
      return state.filtered.slice(0, 10);
    case 'favorites': {
      const favSet = new Set(state.userState.favorites || []);
      return allEnriched
        .filter(s => favSet.has(s.ticker))
        .sort((a, b) => b.composite - a.composite)
        .slice(0, 15);
    }
    case 'portfolio': {
      const portSet = state.realPortfolioTickers;
      return allEnriched
        .filter(s => portSet.has(s.ticker))
        .sort((a, b) => b.composite - a.composite)
        .slice(0, 15);
    }
    default:
      return state.filtered.slice(0, 10);
  }
}

function switchAiHubTab(tabName) {
  state.aiHubTab = tabName === 'web' ? 'web' : 'api';
  const isWeb = state.aiHubTab === 'web';
  document.querySelectorAll('.ai-hub-tab').forEach(btn => {
    const active = btn.dataset.aiHubTab === state.aiHubTab;
    btn.classList.toggle('active', active);
    btn.setAttribute('aria-selected', active ? 'true' : 'false');
  });
  const paneApi = document.getElementById('aiHubPaneApi');
  const paneWeb = document.getElementById('aiHubPaneWeb');
  const webFooter = document.getElementById('aiHubWebFooter');
  if (paneApi) paneApi.classList.toggle('hidden', isWeb);
  if (paneWeb) paneWeb.classList.toggle('hidden', !isWeb);
  if (webFooter) webFooter.classList.toggle('hidden', !isWeb);
}

function refreshAiHubModal() {
  const srcSection = document.getElementById('aiHubSourceSection');
  const modeTabs = document.getElementById('aiHubModeTabs');
  const tickersBar = document.getElementById('aiHubTickersBar');
  const focusMode = document.getElementById('webPromptFocus').value || 'balanced';
  const userNotes = document.getElementById('webPromptUserNotes').value || '';
  const textarea = document.getElementById('webPromptTextarea');
  const stats = document.getElementById('webPromptStats');
  const btnCopy = document.getElementById('btnCopyWebPrompt');
  const btnCopyOpen = document.getElementById('btnCopyOpenGemini');
  const btnRunApi = document.getElementById('btnRunAiHubApi');
  const apiHint = document.getElementById('aiHubApiProviderHint');
  const apiBody = document.getElementById('aiRankingBody');

  if (state.aiHubMode === 'stock') {
    if (srcSection) srcSection.classList.add('hidden');
    if (modeTabs) modeTabs.classList.add('hidden');
    switchAiHubTab('web');
    const base = state.stocks.find(s => s.ticker === state.currentTicker);
    if (!base) {
      textarea.value = 'Nenhuma ação aberta no momento.';
      btnCopy.disabled = true;
      btnCopyOpen.disabled = true;
      return;
    }
    const params = getValuationParams();
    const enriched = enrichStock(base, params, state.selic);
    const calculators = {
      bazin: {
        base: state.detailBazinBase || '12M',
        dpa: parsePt(document.getElementById('dBazinDpa').value),
        dyTarget: parsePt(document.getElementById('dBazinDy').value),
        price: parsePt(document.getElementById('dBazinPrice').textContent),
        margin: parsePt(document.getElementById('dBazinMargin').textContent)
      },
      graham: {
        lpa: parsePt(document.getElementById('dGrahamLpa').value),
        vpa: parsePt(document.getElementById('dGrahamVpa').value),
        coef: params.grahamCoef || 22.5,
        price: parsePt(document.getElementById('dGrahamPrice').textContent),
        margin: parsePt(document.getElementById('dGrahamMargin').textContent)
      },
      lynch: {
        dy: base.dy || 0,
        growth: parsePt(document.getElementById('dLynchGrowth').value),
        pl: base.pl || 0,
        ratio: parsePt(document.getElementById('dLynchRatio').textContent),
        label: document.getElementById('dLynchBadge').textContent
      },
      proj: {
        lucroProj: parsePt(document.getElementById('dProjLucro').value),
        growth: parsePt(document.getElementById('dProjGrowth').value),
        payout: parsePt(document.getElementById('dProjPayout').value),
        dyTarget: parsePt(document.getElementById('dProjDy').value),
        dpa: parsePt(document.getElementById('dKpiDpa').textContent),
        target: parsePt(document.getElementById('dKpiTarget').textContent),
        yieldPct: parsePt(document.getElementById('dKpiYield').textContent),
        margin: parsePt(document.getElementById('dKpiMargin').textContent)
      },
      dcf: {
        fcl: parsePt(document.getElementById('dDcfFcl').value),
        growth: parsePt(document.getElementById('dDcfGrowth').value),
        discount: parsePt(document.getElementById('dDcfDiscount').value),
        perp: parsePt(document.getElementById('dDcfPerp').value),
        price: parsePt(document.getElementById('dDcfPrice').textContent),
        upside: parsePt(document.getElementById('dDcfUpside').textContent)
      }
    };
    const prompt = buildWebAiStockPrompt({
      stock: enriched,
      detail: state.currentDetail,
      calculators,
      selic: state.selic,
      updatedAt: state.updatedAt,
      userNotes,
      focusMode
    });
    textarea.value = prompt;
    const estTok = Math.ceil(prompt.length / 3.5);
    stats.textContent = `Deep Dive: ${enriched.ticker} • ${prompt.length.toLocaleString('pt-BR')} caracteres (~${estTok.toLocaleString('pt-BR')} tokens) • 0 RPD gastos na API`;
    btnCopy.disabled = false;
    btnCopyOpen.disabled = false;
    return;
  }

  if (srcSection) srcSection.classList.remove('hidden');
  if (modeTabs) modeTabs.classList.remove('hidden');
  switchAiHubTab(state.aiHubTab);

  const selCount = state.selectedPromptTickers.size;
  const selPill = document.querySelector('[data-prompt-source="selected"]');
  if (selPill) selPill.textContent = `Selecionadas (${selCount})`;

  document.querySelectorAll('.prompt-source-pill').forEach(p => {
    p.classList.toggle('active', p.dataset.promptSource === state.aiHubSource);
  });

  const chosen = getStocksForPromptSource(state.aiHubSource);
  const prov = (state.config.aiProvider || 'local').toUpperCase();
  const mdl = state.config.model || 'gemini-helium';
  const srcLabel = getPromptSourceLabel(state.aiHubSource);

  if (apiHint) {
    apiHint.innerHTML = chosen.length > 0
      ? `<strong>${chosen.length}</strong> ${chosen.length === 1 ? 'ação selecionada' : 'ações selecionadas'} (${escapeHtml(srcLabel)}) • Provedor: <strong>${escapeHtml(prov)}</strong>${prov !== 'LOCAL' ? ` (${escapeHtml(mdl)})` : ''}`
      : 'Nenhuma ação nesta origem. Marque ações na tabela ou escolha outro atalho acima.';
  }
  if (btnRunApi) {
    btnRunApi.disabled = chosen.length === 0;
    btnRunApi.textContent = chosen.length > 0 ? `Gerar Análise IA (${chosen.length})` : 'Gerar Análise IA';
  }

  if (chosen.length === 0) {
    tickersBar.innerHTML = '<span class="muted-note">Nenhuma ação encontrada nesta origem. Marque checkboxes na tabela ou escolha outro atalho acima.</span>';
    textarea.value = 'Nenhuma ação selecionada para gerar o prompt. Selecione ações na tabela ou clique em "Top 10 Ranking" acima.';
    stats.textContent = '0 ações incluídas • 0 caracteres (~0 tokens) • 0 RPD gastos na API';
    btnCopy.disabled = true;
    btnCopyOpen.disabled = true;
    if (apiBody && !apiBody.dataset.hasResult) {
      apiBody.innerHTML = '<div class="ai-hub-empty-state">Escolha um grupo de ações acima (ou marque os checkboxes na tabela) para habilitar a análise IA.</div>';
    }
    return;
  }

  const chipsHtml = chosen.map(s => `<span class="prompt-ticker-chip">${escapeHtml(s.ticker)}</span>`).join('');
  const clearHtml = selCount > 0
    ? '<button type="button" id="btnClearPromptSelection" class="btn-link" style="margin-left:6px;">Limpar seleção da tabela</button>'
    : '';
  tickersBar.innerHTML = chipsHtml + clearHtml;
  const clearBtn = document.getElementById('btnClearPromptSelection');
  if (clearBtn) {
    clearBtn.addEventListener('click', () => {
      state.selectedPromptTickers.clear();
      renderRankingTable();
      if (state.aiHubSource === 'selected') state.aiHubSource = 'top10';
      refreshAiHubModal();
    });
  }

  if (apiBody && !apiBody.dataset.hasResult) {
    apiBody.innerHTML = `<div class="ai-hub-empty-state">Clique em <strong>Gerar Análise IA (${chosen.length})</strong> para consultar a API configurada (${escapeHtml(prov)}) com as ações selecionadas acima, ou mude para a aba <strong>Prompt IA</strong> para copiar o prompt gratuito com pesquisa na internet.</div>`;
  }

  const prompt = buildWebAiRankingPrompt({
    stocks: chosen,
    selic: state.selic,
    params: getValuationParams(),
    updatedAt: state.updatedAt,
    userNotes,
    focusMode,
    sourceLabel: srcLabel
  });
  textarea.value = prompt;
  const estTok = Math.ceil(prompt.length / 3.5);
  stats.textContent = `${chosen.length} ${chosen.length === 1 ? 'ação incluída' : 'ações incluídas'} • ${prompt.length.toLocaleString('pt-BR')} caracteres (~${estTok.toLocaleString('pt-BR')} tokens) • 0 RPD gastos na API`;
  btnCopy.disabled = false;
  btnCopyOpen.disabled = false;
}

function openAiHubModal(mode = 'ranking', initialTab = 'web') {
  state.aiHubMode = mode === 'stock' ? 'stock' : 'ranking';
  const titleEl = document.getElementById('aiHubTitle');
  if (state.aiHubMode === 'stock') {
    state.aiHubTab = 'web';
    titleEl.textContent = `Prompt Deep Dive para IA Web — ${state.currentTicker || ''}`;
  } else {
    state.aiHubTab = initialTab === 'api' ? 'api' : 'web';
    state.aiHubSource = state.selectedPromptTickers.size > 0 ? 'selected' : 'top10';
    titleEl.textContent = 'Análise IA — Escolha as ações e o modo';
    const apiBody = document.getElementById('aiRankingBody');
    if (apiBody) {
      delete apiBody.dataset.hasResult;
      apiBody.innerHTML = '';
    }
  }
  refreshAiHubModal();
  document.getElementById('aiHubModal').classList.remove('hidden');
}

async function copyPromptText(text) {
  if (!text) return false;
  try {
    if (navigator.clipboard && window.isSecureContext) {
      await navigator.clipboard.writeText(text);
      return true;
    }
  } catch {}
  try {
    const tmp = document.createElement('textarea');
    tmp.value = text;
    tmp.style.position = 'fixed';
    tmp.style.opacity = '0';
    document.body.appendChild(tmp);
    tmp.focus();
    tmp.select();
    const ok = document.execCommand('copy');
    document.body.removeChild(tmp);
    return ok;
  } catch {
    return false;
  }
}

// ===== Segment Multi-Select =====
function populateSegmentsDropdown() {
  const segs = Array.from(new Set(state.stocks.map(s => s.segmentoLabel).filter(Boolean))).sort((a, b) => a.localeCompare(b, 'pt-BR'));
  const menu = document.getElementById('segmentMenu');
  menu.innerHTML = segs.map(seg => `
    <label class="segment-opt">
      <input type="checkbox" value="${escapeHtml(seg)}" ${state.selectedSegments.has(seg) ? 'checked' : ''} />
      <span>${escapeHtml(seg)}</span>
    </label>
  `).join('');

  menu.querySelectorAll('input[type="checkbox"]').forEach(cb => {
    cb.addEventListener('change', () => {
      if (cb.checked) state.selectedSegments.add(cb.value);
      else state.selectedSegments.delete(cb.value);
      updateSegmentTriggerText();
      applyFiltersAndRender();
    });
  });
  updateSegmentTriggerText();
}

function updateSegmentTriggerText() {
  const el = document.getElementById('segmentTriggerText');
  if (state.selectedSegments.size === 0) el.textContent = 'Selecione';
  else if (state.selectedSegments.size === 1) el.textContent = Array.from(state.selectedSegments)[0];
  else el.textContent = `${state.selectedSegments.size} selecionados`;
}

// ===== Detail View (Image 3) =====
async function openStockDetail(ticker) {
  const base = state.stocks.find(s => s.ticker === ticker);
  if (!base) return;

  state.currentTicker = ticker;
  state.detailBazinBase = '12M';

  switchMainView('detail');
  window.scrollTo({ top: 0, behavior: 'smooth' });

  // Populate immediate base data
  const params = getValuationParams();
  const enriched = enrichStock(base, params, state.selic);

  document.getElementById('dTicker').textContent = base.ticker;
  document.getElementById('dCompanyName').textContent = base.companyName;
  const segEl = document.getElementById('dSegmentBadge');
  segEl.textContent = base.segmentoLabel;
  segEl.className = `seg-pill seg-${sanitizeCssToken(base.segmentoColor, 'slate')}`;
  const dLogo = document.getElementById('dLogo');
  const safeLogo = sanitizeImageUrl(base.logo);
  if (safeLogo) {
    dLogo.style.display = '';
    dLogo.src = safeLogo;
  } else {
    dLogo.removeAttribute('src');
    dLogo.style.display = 'none';
  }
  document.getElementById('dPriceHeader').textContent = fmtMoney(base.price);

  const chgEl = document.getElementById('dChangeHeader');
  const chg = base.change || 0;
  chgEl.textContent = `${chg >= 0 ? '+' : ''}${fmtPct(chg)}`;
  chgEl.className = `change-pill ${chg >= 0 ? 'txt-green' : 'txt-red'}`;

  syncDetailActionButtons();

  // Fill initial calculator inputs
  const dpa12m = base.dpa12m > 0 ? base.dpa12m : (base.price * ((base.dy || 0) / 100));
  document.getElementById('dBazinToggleBase').textContent = 'Base: 12M';
  document.getElementById('dBazinDpa').value = fmtNum(dpa12m, 2);
  document.getElementById('dBazinDy').value = fmtNum(params.bazinRate, 1) + '%';

  document.getElementById('dGrahamLpa').value = fmtNum(base.lpa || 0, 2);
  document.getElementById('dGrahamVpa').value = fmtNum(base.vpa || 0, 2);

  document.getElementById('dLynchDy').textContent = fmtPct(base.dy || 0);
  document.getElementById('dLynchGrowth').value = fmtNum(params.lynchGrowth, 2) + '%';
  document.getElementById('dLynchPl').textContent = fmtNum(base.pl || 0, 2);

  // Saved projection or default
  const savedProj = (state.userState.projections && state.userState.projections[ticker]) || null;
  const estProfit = (base.numeroPapeis > 0 && base.lpa > 0) ? Math.round(base.numeroPapeis * base.lpa) : 0;

  document.getElementById('dProjDy').value = savedProj ? `${fmtNum(savedProj.dyTarget, 0)}%` : '9%';
  document.getElementById('dProjPayout').value = savedProj ? `${fmtNum(savedProj.payout, 0)}%` : '80%';
  document.getElementById('dProjLucro').value = savedProj ? fmtMoney(savedProj.lucroProj) : fmtMoney(estProfit);
  document.getElementById('dProjGrowth').value = savedProj ? fmtPct(savedProj.growth || 0) : '0,00%';
  document.getElementById('dProjSavedBadge').textContent = savedProj ? 'Salvo' : 'Padrão';

  document.getElementById('dKpiPrice').textContent = fmtMoney(base.price);
  document.getElementById('dKpiShares').textContent = fmtInt(base.numeroPapeis);

  // DCF
  document.getElementById('dDcfGrowth').value = fmtPct(params.dcfGrowth);
  document.getElementById('dDcfDiscount').value = fmtPct(params.dcfDiscount);
  document.getElementById('dDcfFcl').value = fmtNum(base.fclPerShare || (base.lpa > 0 ? base.lpa * 0.85 : 0), 2);
  document.getElementById('dDcfPerp').value = '2,50%';

  recalculateDetailView();
  renderLocalAiPanel(enriched);
  state.currentIntel = null;
  loadStockPublicIntel(ticker, false);

  // Fetch deep dive (Yahoo 5Y dividends + Fundamentus exact shares/profit)
  state.currentDetail = null;
  document.getElementById('chartDividends').innerHTML = '<div style="padding:32px;color:#8b9bb4;text-align:center;">Carregando dividendos de 5 anos (Yahoo Finance)...</div>';
  try {
    const resp = await fetch(`/api/stock?ticker=${encodeURIComponent(ticker)}`);
    if (resp.ok) {
      const data = await resp.json();
      if (state.currentTicker !== ticker) return;
      state.currentDetail = data.deepDive;

      const fd = data.deepDive && data.deepDive.fundamentus;
      const sharesEl = document.getElementById('dKpiShares');
      if (fd && fd.numeroPapeis > 0) {
        sharesEl.textContent = fmtInt(fd.numeroPapeis);
        sharesEl.title = (fd.unitFactor && fd.unitFactor >= 2)
          ? `Equivalente em Units (fator 1:${fd.unitFactor} sobre ${fmtInt(fd.numeroPapeisRaw)} ações)`
          : '';
      }
      if (!savedProj && fd && fd.lucroLiquido12m > 0) {
        document.getElementById('dProjLucro').value = fmtMoney(fd.lucroLiquido12m);
      }
      if (data.deepDive && data.deepDive.dpa5yAvg) {
        document.getElementById('dBazinToggleBase').title = `Média 5A móvel (Yahoo): R$ ${fmtNum(data.deepDive.dpa5yAvg, 2)} | 12M: R$ ${fmtNum(dpa12m, 2)}`;
      }
      recalculateDetailView();
      renderDividendsChart(data.deepDive ? data.deepDive.yearlyDivs : []);
    }
  } catch (err) {
    console.warn('Deep dive erro:', err);
  }
}

function syncDetailActionButtons() {
  const tk = state.currentTicker;
  const isFav = (state.userState.favorites || []).includes(tk);
  document.getElementById('dFavBtn').classList.toggle('fav-active', isFav);
  const badge = document.getElementById('dInPortfolioBadge');
  if (badge) badge.classList.toggle('hidden', !state.realPortfolioTickers.has(tk));
}

function recalculateDetailView() {
  const base = state.stocks.find(s => s.ticker === state.currentTicker);
  if (!base) return;
  const price = base.price;

  // 1. Bazin (delegated to ValuationCore)
  const dpa = parsePt(document.getElementById('dBazinDpa').value) ?? 0;
  const bazinDy = parsePt(document.getElementById('dBazinDy').value) ?? 6.0;
  const bazinRes = calcBazin(dpa, bazinDy, price);
  const bazinPrice = bazinRes.price;
  const bazinMargin = bazinRes.upside;

  const bazinEl = document.getElementById('dBazinPrice');
  bazinEl.textContent = fmtMoney(bazinPrice);
  bazinEl.className = (bazinPrice !== null && bazinPrice >= price) ? 'txt-green' : 'txt-red';

  const bazinMarginEl = document.getElementById('dBazinMargin');
  bazinMarginEl.textContent = fmtPct(bazinMargin);
  bazinMarginEl.className = (bazinMargin !== null && bazinMargin >= 0) ? 'txt-blue' : 'txt-red';

  // 2. Graham (delegated to ValuationCore)
  const lpa = parsePt(document.getElementById('dGrahamLpa').value) ?? 0;
  const vpa = parsePt(document.getElementById('dGrahamVpa').value) ?? 0;
  const grahamCoef = getValuationParams().grahamCoef || 22.5;
  const grahamRes = calcGraham(lpa, vpa, grahamCoef, price);
  const grahamPrice = grahamRes.price;
  const grahamMargin = grahamRes.upside;

  const grahamEl = document.getElementById('dGrahamPrice');
  grahamEl.textContent = fmtMoney(grahamPrice);
  grahamEl.className = (grahamPrice !== null && grahamPrice >= price) ? 'txt-green' : 'txt-red';

  const gmEl = document.getElementById('dGrahamMargin');
  gmEl.textContent = fmtPct(grahamMargin);
  gmEl.className = (grahamMargin !== null && grahamMargin >= 0) ? 'txt-green' : 'txt-red';

  // 3. Peter Lynch (delegated to ValuationCore)
  const dy12 = base.dy || 0;
  const lynchG = parsePt(document.getElementById('dLynchGrowth').value) ?? 0;
  const pl = base.pl || 0;
  const lynchRes = calcPeterLynch(dy12, lynchG, pl);
  const lynchRatio = lynchRes.ratio;

  const lrEl = document.getElementById('dLynchRatio');
  lrEl.textContent = fmtNum(lynchRatio);
  lrEl.className = (lynchRatio !== null && Number.isFinite(lynchRatio))
    ? (lynchRatio >= 1.5 ? 'txt-green' : (lynchRatio < 1 ? 'txt-red' : 'txt-amber'))
    : '';
  document.getElementById('dLynchBadge').textContent = lynchRes.label;

  // 4. Preço Teto Projetivo (delegated to ValuationCore — never defaults shares to 1!)
  const projDy = parsePt(document.getElementById('dProjDy').value) ?? 9;
  const projPayout = parsePt(document.getElementById('dProjPayout').value) ?? 80;
  const projLucro = parsePt(document.getElementById('dProjLucro').value) ?? 0;
  const projGrowth = parsePt(document.getElementById('dProjGrowth').value) ?? 0;
  const shares = parsePt(document.getElementById('dKpiShares').textContent) || base.numeroPapeis || 0;

  const projRes = calcProjectedTarget({
    lucroProj: projLucro,
    projGrowth,
    payout: projPayout,
    dyTarget: projDy,
    shares,
    price
  });
  document.getElementById('dKpiTarget').textContent = fmtMoney(projRes.target);
  document.getElementById('dKpiDpa').textContent = fmtMoney(projRes.dpa);
  document.getElementById('dKpiYield').textContent = fmtPct(projRes.yieldPct);
  const kpiMarginEl = document.getElementById('dKpiMargin');
  kpiMarginEl.textContent = fmtPct(projRes.margin);
  kpiMarginEl.className = `kpi-val ${projRes.margin !== null && projRes.margin >= 0 ? 'txt-green' : (projRes.margin !== null ? 'txt-red' : '')}`;

  // 5. Fluxo de Caixa (DCF)
  const dcfG = parsePt(document.getElementById('dDcfGrowth').value) ?? 6;
  const dcfR = parsePt(document.getElementById('dDcfDiscount').value) ?? 14.5;
  const dcfFcl = parsePt(document.getElementById('dDcfFcl').value) ?? 0;
  const dcfPerp = parsePt(document.getElementById('dDcfPerp').value) ?? 2.5;

  const dcfPrice = calcDcfPrice(dcfFcl, dcfG, dcfR, dcfPerp);
  const dcfUpside = (dcfPrice && price > 0) ? ((dcfPrice - price) / price) * 100 : null;

  document.getElementById('dDcfPrice').textContent = fmtMoney(dcfPrice);
  const upEl = document.getElementById('dDcfUpside');
  const upBox = document.getElementById('dDcfUpsideBox');
  upEl.textContent = fmtPct(dcfUpside);
  upBox.classList.remove('pos', 'neg');
  if (dcfUpside !== null) upBox.classList.add(dcfUpside >= 0 ? 'pos' : 'neg');

  // Update Valuation Chart
  renderValuationChart(price, bazinPrice, grahamPrice, dcfPrice, projRes.target);
}

// ===== SVG Charts =====
function renderValuationChart(price, bazin, graham, dcf, projetivo) {
  const wrap = document.getElementById('chartValuation');
  const items = [
    { label: 'Cotação Atual', val: price, color: '#64748b' },
    { label: 'Bazin', val: bazin || 0, color: '#fde68a' },
    { label: 'Graham', val: graham || 0, color: '#93c5fd' },
    { label: 'Fluxo de Caixa (DCF)', val: dcf || 0, color: '#6ee7b7' },
    { label: 'Preço Teto Projetivo', val: projetivo || 0, color: '#c084fc' }
  ];
  const maxVal = Math.max(...items.map(i => i.val), 1) * 1.15;
  const rowH = 34;
  const h = items.length * rowH + 16;

  const bars = items.map((it, i) => {
    const y = 8 + i * rowH;
    const pct = Math.max(0, Math.min(100, (it.val / maxVal) * 100));
    return `
      <g transform="translate(0,${y})">
        <text x="0" y="16" fill="#cbd5e1" font-size="11.5">${escapeHtml(it.label)}</text>
        <rect x="145" y="4" width="260" height="18" rx="4" fill="#182032"></rect>
        <rect x="145" y="4" width="${(2.6 * pct).toFixed(1)}" height="18" rx="4" fill="${it.color}"></rect>
        <text x="415" y="17" fill="#f8fafc" font-size="11.5" font-weight="700">${it.val > 0 ? fmtMoney(it.val) : 'N/A'}</text>
      </g>
    `;
  }).join('');

  wrap.innerHTML = `<svg viewBox="0 0 510 ${h}" width="100%" height="${h}">${bars}</svg>`;
}

function renderDividendsChart(yearlyDivs) {
  const wrap = document.getElementById('chartDividends');
  if (!yearlyDivs || yearlyDivs.length === 0) {
    wrap.innerHTML = '<div style="padding:36px;color:#8b9bb4;text-align:center;">Histórico de dividendos indisponível para este ticker no Yahoo Finance.</div>';
    return;
  }
  const last6 = yearlyDivs.slice(-6);
  const maxD = Math.max(...last6.map(d => d.total), 0.1);
  const w = 480;
  const h = 185;
  const barW = 42;
  const gap = (w - 40) / last6.length;

  const bars = last6.map((d, i) => {
    const x = 25 + i * gap + (gap - barW) / 2;
    const barH = Math.max(4, (d.total / maxD) * 115);
    const y = 145 - barH;
    return `
      <g>
        <rect x="${x.toFixed(1)}" y="${y.toFixed(1)}" width="${barW}" height="${barH.toFixed(1)}" rx="5" fill="#38bdf8" opacity="0.85"></rect>
        <text x="${(x + barW / 2).toFixed(1)}" y="${(y - 6).toFixed(1)}" text-anchor="middle" fill="#e2e8f0" font-size="11" font-weight="600">R$ ${fmtNum(d.total, 2)}</text>
        <text x="${(x + barW / 2).toFixed(1)}" y="168" text-anchor="middle" fill="#94a3b8" font-size="11">${escapeHtml(d.year)}</text>
      </g>
    `;
  }).join('');

  wrap.innerHTML = `<svg viewBox="0 0 ${w} ${h}" width="100%" height="${h}">${bars}</svg>`;
}

function fmtCompactMoney(v) {
  if (v === null || v === undefined || !Number.isFinite(v)) return '—';
  const abs = Math.abs(v);
  if (abs >= 1e9) return `R$ ${fmtNum(v / 1e9, 2)} bi`;
  if (abs >= 1e6) return `R$ ${fmtNum(v / 1e6, 2)} mi`;
  return fmtMoney(v);
}

async function loadStockPublicIntel(ticker, forceRefresh = false) {
  const sumEl = document.getElementById('dIntelSummary');
  const bodyEl = document.getElementById('dIntelBody');
  const btn = document.getElementById('dBtnRefreshIntel');
  if (!sumEl || !bodyEl) return;

  sumEl.textContent = forceRefresh
    ? `Atualizando fontes públicas gratuitas para ${ticker}...`
    : `Coletando CVM, proventos, balanço 3M/12M e notícias gratuitas para ${ticker}...`;
  bodyEl.innerHTML = '<div class="muted-note" style="padding:10px 0;">Carregando fontes públicas gratuitas...</div>';
  if (btn) { btn.disabled = true; btn.textContent = 'Atualizando...'; }

  try {
    const url = `/api/intel?ticker=${encodeURIComponent(ticker)}${forceRefresh ? '&refresh=1' : ''}`;
    const resp = await fetch(url);
    if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
    const intel = await resp.json();
    if (state.currentTicker !== ticker) return;
    state.currentIntel = intel;
    renderPublicIntelPanel();
  } catch (err) {
    if (state.currentTicker !== ticker) return;
    sumEl.textContent = `Não foi possível coletar fontes públicas agora (${err.message}).`;
    bodyEl.innerHTML = '<div class="muted-note" style="padding:10px 0;">Tente novamente clicando em "Atualizar fontes".</div>';
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = 'Atualizar fontes'; }
  }
}

function renderPublicIntelPanel() {
  const sumEl = document.getElementById('dIntelSummary');
  const bodyEl = document.getElementById('dIntelBody');
  const intel = state.currentIntel;
  if (!sumEl || !bodyEl || !intel) return;

  const news = Array.isArray(intel.news) ? intel.news : [];
  const cvm = Array.isArray(intel.cvmFilings) ? intel.cvmFilings : [];
  const prov = Array.isArray(intel.proventos) ? intel.proventos : [];
  const fin = intel.financials || null;
  const ultBal = (fin && fin.ultimoBalanco) ? ` • Balanço: ${fin.ultimoBalanco}` : '';

  sumEl.textContent = `${news.length} notícias • ${cvm.length} docs CVM • ${prov.length} proventos${ultBal} • Atualizado: ${intel.fetchedAt || 'agora'}`;

  document.querySelectorAll('.intel-tab').forEach(tab => {
    const key = tab.dataset.intelTab;
    tab.classList.toggle('active', key === state.currentIntelTab);
    if (key === 'news') tab.textContent = `Notícias Recentes (${news.length})`;
    if (key === 'cvm') tab.textContent = `Fatos Relevantes & CVM (${cvm.length})`;
    if (key === 'proventos') tab.textContent = `Proventos & Balanço 3M (${prov.length})`;
  });

  if (state.currentIntelTab === 'news') {
    if (news.length === 0) {
      bodyEl.innerHTML = '<div class="muted-note" style="padding:10px 0;">Nenhuma notícia recente encontrada no Google News RSS para este ticker.</div>';
      return;
    }
    bodyEl.innerHTML = `<div class="intel-list">${news.map(n => {
      const safeLink = sanitizeHttpUrl(n.link);
      return `
      <div class="intel-item">
        ${safeLink
          ? `<a class="intel-item-title" href="${escapeHtml(safeLink)}" target="_blank" rel="noopener noreferrer">${escapeHtml(n.title)} ↗</a>`
          : `<span class="intel-item-title">${escapeHtml(n.title)}</span>`}
        <div class="intel-item-meta">
          ${n.date ? `<span>${escapeHtml(n.date)}</span>` : ''}
          ${n.source ? `<span>• ${escapeHtml(n.source)}</span>` : ''}
        </div>
      </div>
    `;
    }).join('')}</div>`;
    return;
  }

  if (state.currentIntelTab === 'cvm') {
    if (cvm.length === 0) {
      bodyEl.innerHTML = '<div class="muted-note" style="padding:10px 0;">Nenhum documento recente localizado na CVM Dados Abertos para esta razão social.</div>';
      return;
    }
    bodyEl.innerHTML = `<div class="intel-list">${cvm.map(c => {
      const cat = String(c.category || '');
      const cls = /Fato Relevante/i.test(cat) ? 'fr' : (/Aviso/i.test(cat) ? 'aviso' : '');
      const label = c.subject || c.type || cat;
      const safeUrl = sanitizeHttpUrl(c.url);
      return `
        <div class="intel-item">
          ${safeUrl
            ? `<a class="intel-item-title" href="${escapeHtml(safeUrl)}" target="_blank" rel="noopener noreferrer">${escapeHtml(label)} ↗</a>`
            : `<span class="intel-item-title">${escapeHtml(label)}</span>`}
          <div class="intel-item-meta">
            <span class="intel-cat-badge ${cls}">${escapeHtml(cat)}</span>
            ${c.date ? `<span>${escapeHtml(c.date)}</span>` : ''}
            ${c.type && c.type !== label ? `<span>• ${escapeHtml(c.type)}</span>` : ''}
          </div>
        </div>
      `;
    }).join('')}</div>`;
    return;
  }

  // Tab: proventos & balanco 3M
  let finHtml = '';
  if (fin) {
    finHtml = `
      <div class="intel-fin-grid">
        <div class="intel-fin-box">
          <span>Receita Líquida (3M)</span>
          <strong>${fmtCompactMoney(fin.receitaLiquida3m)}</strong>
          <small>12M: ${fmtCompactMoney(fin.receitaLiquida12m)}</small>
        </div>
        <div class="intel-fin-box">
          <span>EBIT (3M)</span>
          <strong>${fmtCompactMoney(fin.ebit3m)}</strong>
          <small>12M: ${fmtCompactMoney(fin.ebit12m)}</small>
        </div>
        <div class="intel-fin-box">
          <span>Lucro Líquido (3M)</span>
          <strong>${fmtCompactMoney(fin.lucroLiquido3m)}</strong>
          <small>12M: ${fmtCompactMoney(fin.lucroLiquido12m)}</small>
        </div>
        <div class="intel-fin-box">
          <span>Dívida Bruta / Líquida</span>
          <strong>${fmtCompactMoney(fin.dividaLiquida)}</strong>
          <small>Bruta: ${fmtCompactMoney(fin.dividaBruta)} • Caixa: ${fmtCompactMoney(fin.disponibilidades)}</small>
        </div>
      </div>
    `;
  }

  const provHtml = prov.length === 0
    ? '<div class="muted-note" style="padding:8px 0;">Nenhum provento recente retornado pelo Fundamentus para este ticker.</div>'
    : `
      <div class="table-scroll">
        <table class="intel-table">
          <thead>
            <tr>
              <th>Data-Com</th>
              <th>Tipo</th>
              <th>Valor (R$)</th>
              <th>Data Pagamento</th>
              <th>Por ações</th>
            </tr>
          </thead>
          <tbody>
            ${prov.map(p => `
              <tr>
                <td>${escapeHtml(p.dataCom || '—')}</td>
                <td>${escapeHtml(p.tipo || '—')}</td>
                <td><strong>${p.valor !== null && p.valor !== undefined ? 'R$ ' + fmtNum(p.valor, 4) : escapeHtml(p.valorRaw || '—')}</strong></td>
                <td>${escapeHtml(p.dataPagamento || '—')}</td>
                <td>${escapeHtml(p.porAcoes || '—')}</td>
              </tr>
            `).join('')}
          </tbody>
        </table>
      </div>
    `;

  bodyEl.innerHTML = finHtml + provHtml;
}

// ===== AI Integration =====
function renderLocalAiPanel(enriched) {
  const q = enriched.quant;
  const pill = document.getElementById('dAiScorePill');
  pill.textContent = `Score IA: ${q.score}/100`;
  pill.className = `ai-score-pill ${q.score >= 75 ? 'score-high' : (q.score >= 55 ? 'score-mid' : 'score-low')}`;

  document.getElementById('dAiProviderLabel').textContent =
    `Consenso positivo: ${q.consensusCount}/4 métodos • Selic BCB: ${fmtPct(state.selic)} • Premissas DCF sugeridas: Cresc. ${fmtPct(q.suggestedGrowth)} / Desc. ${fmtPct(q.suggestedDiscount)}`;

  const lines = [
    `### Diagnóstico Quantitativo Instantâneo — ${enriched.ticker}`,
    `**Consenso de Valuation:** ${q.consensusCount} de 4 modelos indicam margem positiva ou atratividade.`,
    q.strengths.length ? `**Pontos Fortes:**\n${q.strengths.map(s => `- ${s}`).join('\n')}` : '',
    q.risks.length ? `**Pontos de Atenção / Value Trap:**\n${q.risks.map(r => `- ${r}`).join('\n')}` : '',
    `Clique em **Gerar Análise IA Completa** para executar o parecer detalhado (local ou via ${state.config.aiProvider.toUpperCase()}).`
  ].filter(Boolean).join('\n\n');

  document.getElementById('dAiContent').innerHTML = mdToHtml(lines);
}

function buildAiMetaBar(res, onRefreshFnName) {
  const parts = [`Provedor: <strong>${escapeHtml(res.provider)}</strong>`];
  if (res.modelUsed) {
    const thinkSuffix = res.thinkingLevel ? ` (${escapeHtml(res.thinkingLevel)})` : '';
    parts.push(`Modelo: <strong>${escapeHtml(res.modelUsed)}${thinkSuffix}</strong>`);
  }
  if (res.fromCache) {
    parts.push('Origem: <strong>Cache local (0 tokens)</strong>');
  } else {
    if (res.latencyMs > 0) parts.push(`Tempo: <strong>${(res.latencyMs / 1000).toFixed(2).replace('.', ',')}s</strong>`);
    if (res.usage && res.usage.totalTokens) {
      const totFmt = Number(res.usage.totalTokens).toLocaleString('pt-BR');
      const thinkTok = Number(res.usage.thoughtsTokens || 0);
      const tip = thinkTok > 0
        ? ` title="Entrada: ${Number(res.usage.promptTokens || 0).toLocaleString('pt-BR')} • Thinking: ${thinkTok.toLocaleString('pt-BR')} • Saída: ${Number(res.usage.outputTokens || 0).toLocaleString('pt-BR')}"`
        : '';
      parts.push(`<span${tip}>Tokens: <strong>${totFmt}</strong></span>`);
    }
  }
  if (res.quota) {
    state.config.quota = res.quota;
    parts.push(`Cota hoje: <strong>${Number(res.quota.rpdUsed) || 0}/${Number(res.quota.rpdLimit) || 0} RPD</strong>`);
  }
  if (res.webIntelUsed) {
    const st = res.webIntelStats;
    const tipParts = [];
    if (st && Array.isArray(st.sourcesUsed) && st.sourcesUsed.length > 0) tipParts.push(`Fontes: ${st.sourcesUsed.join(', ')}`);
    if (st && st.cvmTotal !== undefined) tipParts.push(`CVM: ${Number(st.cvmTotal) || 0} docs | Notícias: ${Number(st.newsTotal) || 0}`);
    else if (st && st.cvmCount !== undefined) tipParts.push(`CVM: ${Number(st.cvmCount) || 0} | Proventos: ${Number(st.proventosCount) || 0} | Notícias: ${Number(st.newsCount) || 0}${st.ultimoBalanco ? ' | Balanço: ' + st.ultimoBalanco : ''}`);
    parts.push(`<span class="ai-intel-pill" title="${escapeHtml(tipParts.join(' • '))}">Contexto Web: CVM + Notícias</span>`);
  }
  if (res.fallbackUsed) parts.push('<span class="txt-amber">Fallback automático aplicado</span>');
  return `
    <div class="ai-meta-bar">
      <span>${parts.join(' • ')} • ${escapeHtml(res.analyzedAt || '')}</span>
      ${res.llmUsed ? `<button type="button" class="ai-refresh-btn" data-ai-refresh="${escapeHtml(onRefreshFnName)}">Regerar (nova chamada API)</button>` : ''}
    </div>
  `;
}

function getAiLoadingMessage(prefix, overrideModel = null) {
  const safePrefix = escapeHtml(prefix);
  const prov = (state.config.aiProvider || 'local').toUpperCase();
  const mdl = overrideModel || state.config.model || 'gemini-helium';
  const think = overrideModel ? '' : (state.config.thinkingLevel || 'XHIGH');
  const intelNote = (state.config.aiProvider !== 'local' && state.config.useWebIntel !== false)
    ? ' — coletando CVM/notícias gratuitas + análise IA'
    : '';
  if (state.config.aiProvider === 'gemini' && /^gemini-(4-)?helium$/i.test(mdl) && (!think || think === 'XHIGH' || think === 'HIGH')) {
    return `${safePrefix} via <strong>${escapeHtml(mdl)} (${escapeHtml(think || 'XHIGH')})</strong>${intelNote} (aguarde 20–70s; inclui raciocínio profundo e retentativa automática em picos 503)...`;
  }
  if (state.config.aiProvider === 'gemini' && /^gemini-4-hydrogen/i.test(mdl)) {
    return `${safePrefix} via <strong>${escapeHtml(mdl)}</strong>${intelNote} (aguarde 30–110s; inclui retentativa automática em picos 503)...`;
  }
  return `${safePrefix} (${escapeHtml(prov)}${mdl ? ' • ' + escapeHtml(mdl) : ''})${intelNote}...`;
}

function buildAiErrorRecoveryHtml(errMsg, mode) {
  const mdlLabel = state.config.model || 'gemini-helium';
  return `
    <div class="ai-warn-box">
      <div><strong>Aviso da API externa:</strong> ${escapeHtml(errMsg)}</div>
      <div class="ai-warn-actions">
        <button type="button" class="mini-pill-btn" data-ai-retry="${escapeHtml(mode)}">Tentar novamente (${escapeHtml(mdlLabel)})</button>
        ${state.config.aiProvider === 'gemini' ? `<button type="button" class="mini-pill-btn" data-ai-fast="${escapeHtml(mode)}">Usar Gemini 3.1 Flash Lite agora (~2s)</button>` : ''}
      </div>
    </div>
  `;
}

function bindAiRecoveryButtons(container, mode) {
  const retryBtn = container.querySelector(`[data-ai-retry="${mode}"]`);
  if (retryBtn) {
    retryBtn.addEventListener('click', () => {
      if (mode === 'stock') runSingleStockAi(true, null);
      else runRankingAi(true, null);
    });
  }
  const fastBtn = container.querySelector(`[data-ai-fast="${mode}"]`);
  if (fastBtn) {
    fastBtn.addEventListener('click', () => {
      if (mode === 'stock') runSingleStockAi(true, 'gemini-3.1-flash-lite');
      else runRankingAi(true, 'gemini-3.1-flash-lite');
    });
  }
}

async function runSingleStockAi(forceRefresh = false, overrideModel = null) {
  const base = state.stocks.find(s => s.ticker === state.currentTicker);
  if (!base) return;

  const btn = document.getElementById('dBtnRunAi');
  btn.disabled = true;
  btn.textContent = 'Analisando...';
  const contentEl = document.getElementById('dAiContent');
  contentEl.innerHTML = `<p>${getAiLoadingMessage('Consultando IA', overrideModel)}</p>`;

  const vals = {
    bazinPrice: parsePt(document.getElementById('dBazinPrice').textContent),
    bazinMargin: parsePt(document.getElementById('dBazinMargin').textContent),
    grahamPrice: parsePt(document.getElementById('dGrahamPrice').textContent),
    grahamMargin: parsePt(document.getElementById('dGrahamMargin').textContent),
    lynchRatio: parsePt(document.getElementById('dLynchRatio').textContent),
    dcfPrice: parsePt(document.getElementById('dDcfPrice').textContent),
    dcfUpside: parsePt(document.getElementById('dDcfUpside').textContent)
  };

  try {
    const reqBody = { mode: 'stock', selic: state.selic, stock: base, valuations: vals, forceRefresh: Boolean(forceRefresh) };
    if (overrideModel) reqBody.overrideModel = overrideModel;
    const resp = await fetch('/api/ai-analyze', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-Requested-With': 'ValuationIA' },
      body: JSON.stringify(reqBody)
    });
    const res = await resp.json();
    if (!resp.ok || res.error) {
      throw new Error(res.error || `HTTP ${resp.status}`);
    }
    let html = buildAiMetaBar(res, 'stock') + mdToHtml(res.markdown || '');
    if (res.llmError) {
      html += buildAiErrorRecoveryHtml(res.llmError, 'stock');
    }
    contentEl.innerHTML = html;
    const refreshBtn = contentEl.querySelector('[data-ai-refresh="stock"]');
    if (refreshBtn) refreshBtn.addEventListener('click', () => runSingleStockAi(true, overrideModel));
    bindAiRecoveryButtons(contentEl, 'stock');
    document.getElementById('dAiProviderLabel').textContent = `Analisado via: ${res.provider}${res.modelUsed ? ' (' + res.modelUsed + (res.thinkingLevel ? ' • ' + res.thinkingLevel : '') + ')' : ''} • ${res.analyzedAt}`;
  } catch (err) {
    const friendly = /Failed to fetch/i.test(err.message)
      ? 'Não foi possível conectar ao servidor no momento. Tente novamente em instantes.'
      : err.message;
    contentEl.innerHTML = `<div class="ai-warn-box"><strong>Falha na análise IA:</strong> ${escapeHtml(friendly)}</div>`;
    showToast('Erro ao gerar análise IA: ' + friendly);
  } finally {
    btn.disabled = false;
    btn.textContent = 'Gerar Análise IA Completa';
  }
}

async function runRankingAi(forceRefresh = false, overrideModel = null) {
  const chosen = getStocksForPromptSource(state.aiHubSource);
  const srcLabel = getPromptSourceLabel(state.aiHubSource);
  const body = document.getElementById('aiRankingBody');
  const runBtn = document.getElementById('btnRunAiHubApi');
  if (chosen.length === 0) {
    showToast('Selecione ao menos uma ação para analisar.');
    return;
  }

  switchAiHubTab('api');
  if (runBtn) runBtn.disabled = true;
  body.dataset.hasResult = '1';
  body.innerHTML = `<p>${getAiLoadingMessage(`Consultando IA para ${chosen.length} ações (${srcLabel})`, overrideModel)}</p>`;

  const payloadStocks = chosen.map(s => ({
    ticker: s.ticker,
    companyName: s.companyName,
    segmentoLabel: s.segmentoLabel,
    price: s.price,
    dy: s.dy,
    pl: s.pl,
    pvp: s.pvp,
    roe: s.roe,
    margemLiquida: s.margemLiquida,
    dlEbitda: s.dlEbitda,
    receitasCagr5: s.receitasCagr5,
    lucrosCagr5: s.lucrosCagr5,
    liquidez: s.liquidez,
    valuations: {
      bazinPrice: s.valuations.bazinPrice !== null ? Number(s.valuations.bazinPrice.toFixed(2)) : null,
      grahamPrice: s.valuations.grahamPrice !== null ? Number(s.valuations.grahamPrice.toFixed(2)) : null,
      lynchRatio: s.valuations.lynchRatio !== null ? Number(s.valuations.lynchRatio.toFixed(2)) : null,
      dcfPrice: s.valuations.dcfPrice !== null ? Number(s.valuations.dcfPrice.toFixed(2)) : null
    }
  }));

  try {
    const reqBody = {
      mode: 'ranking',
      selic: state.selic,
      stocks: payloadStocks,
      sourceLabel: srcLabel,
      forceRefresh: Boolean(forceRefresh)
    };
    if (overrideModel) reqBody.overrideModel = overrideModel;
    const resp = await fetch('/api/ai-analyze', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-Requested-With': 'ValuationIA' },
      body: JSON.stringify(reqBody)
    });
    const res = await resp.json();
    if (!resp.ok || res.error) {
      throw new Error(res.error || `HTTP ${resp.status}`);
    }
    let html = buildAiMetaBar(res, 'ranking') + mdToHtml(res.markdown || '');
    if (res.llmError) {
      html += buildAiErrorRecoveryHtml(res.llmError, 'ranking');
    }
    body.innerHTML = html;
    const refreshBtn = body.querySelector('[data-ai-refresh="ranking"]');
    if (refreshBtn) refreshBtn.addEventListener('click', () => runRankingAi(true, overrideModel));
    bindAiRecoveryButtons(body, 'ranking');
  } catch (err) {
    const friendly = /Failed to fetch/i.test(err.message)
      ? 'Não foi possível conectar ao servidor no momento. Tente novamente em instantes.'
      : err.message;
    body.innerHTML = `<div class="ai-warn-box"><strong>Falha na análise:</strong> ${escapeHtml(friendly)}</div>`;
  } finally {
    if (runBtn) runBtn.disabled = getStocksForPromptSource(state.aiHubSource).length === 0;
  }
}

// ===== Persistence =====
async function saveUserState() {
  if (window.ValuationAuth && !window.ValuationAuth.isAuthenticated()) {
    return;
  }
  try {
    await fetch('/api/user-state', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-Requested-With': 'ValuationIA' },
      body: JSON.stringify(state.userState)
    });
  } catch {}
}

function toggleFavorite(ticker) {
  if (window.ValuationAuth && !window.ValuationAuth.isAuthenticated()) {
    showToast('Faça login para salvar ações favoritas na sua conta.');
    return;
  }
  const arr = state.userState.favorites || [];
  const i = arr.indexOf(ticker);
  if (i >= 0) arr.splice(i, 1); else arr.push(ticker);
  state.userState.favorites = arr;
  saveUserState();
  renderRankingTable();
  if (state.currentTicker === ticker) syncDetailActionButtons();
}

function setRealPortfolioTickers(tickers) {
  state.realPortfolioTickers = new Set(
    (Array.isArray(tickers) ? tickers : [])
      .map(t => String(t || '').trim().toUpperCase())
      .filter(Boolean)
  );
  if (state.quickFilters.portfolio) applyFiltersAndRender();
  if (state.currentTicker) syncDetailActionButtons();
  const modal = document.getElementById('aiHubModal');
  if (modal && !modal.classList.contains('hidden') && state.aiHubMode === 'ranking' && state.aiHubSource === 'portfolio') {
    refreshAiHubModal();
  }
}

// ===== Data Loading =====
const MANUAL_SYNC_COOLDOWN_MS = 120 * 1000;
const MANUAL_SYNC_STORAGE_KEY = 'b3_last_manual_sync_at';
let syncCooldownTimer = null;

function formatCooldownPt(seconds) {
  const sec = Math.max(0, Math.ceil(Number(seconds) || 0));
  if (sec >= 60) {
    const mins = Math.floor(sec / 60);
    const rem = sec % 60;
    return rem === 0 ? `${mins} min` : `${mins}m ${rem}s`;
  }
  return `${sec}s`;
}

function getSyncCooldownRemainingSec() {
  try {
    const raw = localStorage.getItem(MANUAL_SYNC_STORAGE_KEY);
    const unlockAt = raw ? Number(raw) : 0;
    if (!Number.isFinite(unlockAt) || unlockAt <= 0) return 0;
    const remMs = unlockAt - Date.now();
    return remMs > 0 ? Math.ceil(remMs / 1000) : 0;
  } catch {
    return 0;
  }
}

function updateSyncCooldownUi() {
  const btn = document.getElementById('btnSync');
  if (!btn) return;
  if (btn.classList.contains('is-syncing')) return;
  const rem = getSyncCooldownRemainingSec();
  if (rem > 0) {
    btn.classList.add('is-cooldown');
    btn.setAttribute('aria-disabled', 'true');
    btn.title = `Atualização manual disponível em ${formatCooldownPt(rem)}`;
    if (!syncCooldownTimer) {
      syncCooldownTimer = setInterval(updateSyncCooldownUi, 1000);
    }
  } else {
    btn.classList.remove('is-cooldown');
    btn.removeAttribute('aria-disabled');
    btn.title = 'Sincronizar APIs e cotações da carteira (Fundamentus, Brapi, Yahoo, Tesouro, BCB)';
    if (syncCooldownTimer) {
      clearInterval(syncCooldownTimer);
      syncCooldownTimer = null;
    }
  }
}

function setManualSyncCooldown(remainingSec = 120) {
  const sec = Math.max(1, Math.ceil(Number(remainingSec) || (MANUAL_SYNC_COOLDOWN_MS / 1000)));
  try {
    localStorage.setItem(MANUAL_SYNC_STORAGE_KEY, String(Date.now() + sec * 1000));
  } catch {
    // ignore storage errors
  }
  updateSyncCooldownUi();
}

function setSyncBtnState(busy) {
  const btn = document.getElementById('btnSync');
  if (!btn) return;
  btn.classList.toggle('is-syncing', Boolean(busy));
  btn.setAttribute('aria-busy', busy ? 'true' : 'false');
  if (busy) {
    btn.classList.remove('is-cooldown');
    btn.title = 'Sincronizando APIs e cotações da carteira...';
  } else {
    updateSyncCooldownUi();
  }
}

function formatShortDateTime(input) {
  const dt = input instanceof Date ? input : new Date(input);
  if (!Number.isFinite(dt.getTime())) return '--';
  const pad = (n) => String(n).padStart(2, '0');
  const dd = pad(dt.getDate());
  const mm = pad(dt.getMonth() + 1);
  const yy = String(dt.getFullYear()).slice(-2);
  const hh = pad(dt.getHours());
  const mi = pad(dt.getMinutes());
  return `${dd}/${mm}/${yy}, ${hh}:${mi}`;
}

async function syncMarketData(silent = false) {
  const btn = document.getElementById('btnSync');
  if (!btn || btn.classList.contains('is-syncing')) return;
  const rem = getSyncCooldownRemainingSec();
  if (rem > 0) {
    if (!silent) showToast(`Aguarde ${formatCooldownPt(rem)} para atualizar manualmente novamente.`);
    updateSyncCooldownUi();
    return;
  }
  btn.disabled = true;
  setSyncBtnState(true);
  try {
    const resp = await fetch('/api/sync', {
      method: 'POST',
      headers: { 'X-Requested-With': 'ValuationIA' }
    });
    let data = {};
    try {
      data = await resp.json();
    } catch {
      data = {};
    }
    if (resp.status === 401) {
      if (!silent) showToast('Faça login para atualizar os dados manualmente.');
      if (window.ValuationAuth && typeof window.ValuationAuth.goToAuth === 'function') {
        window.ValuationAuth.goToAuth('login');
      }
      return;
    }
    if (resp.status === 429) {
      const waitSec = Number(data.retryAfterSeconds) || 120;
      setManualSyncCooldown(waitSec);
      if (!silent) {
        showToast(data.error || `Aguarde ${formatCooldownPt(waitSec)} antes de sincronizar novamente.`);
      }
      return;
    }
    if (!resp.ok) {
      throw new Error(data.error || `HTTP ${resp.status}`);
    }
    hydrateMarketPayload(data);
    if (window.ValuationPortfolio && typeof window.ValuationPortfolio.refreshQuotes === 'function') {
      await window.ValuationPortfolio.refreshQuotes();
    }
    setManualSyncCooldown(Number(data.cooldownSeconds) || (MANUAL_SYNC_COOLDOWN_MS / 1000));
    if (!silent) showToast(`Sincronizadas ${data.count} ações e cotações da carteira!`);
  } catch (err) {
    if (!silent) showToast('Erro ao sincronizar APIs: ' + err.message);
  } finally {
    btn.disabled = false;
    setSyncBtnState(false);
  }
}

function hydrateMarketPayload(data) {
  state.stocks = data.stocks || [];
  state.selic = data.selic || 13.75;
  state.updatedAt = data.updatedAt;

  if (data.updatedAt) {
    const txt = `Atualizado: ${formatShortDateTime(data.updatedAt)}`;
    const syncTextEl = document.getElementById('syncBadgeText');
    if (syncTextEl) syncTextEl.textContent = txt;
    else {
      const sb = document.getElementById('syncBadge');
      if (sb) sb.textContent = txt;
    }
  }
  populateSegmentsDropdown();
  applyFiltersAndRender();
}

function resetUserScopedStateAndDom() {
  state.userState = { favorites: [], portfolio: [], projections: {}, presets: {} };
  state.config = {
    aiProvider: 'local',
    model: 'gemini-helium',
    thinkingLevel: 'XHIGH',
    hasApiKey: false,
    allowFallback: false,
    useWebIntel: true,
    rpmLimit: 5,
    tpmLimit: 250000,
    rpdLimit: 20,
    aiCacheMinutes: 360,
    quota: null
  };
  state.realPortfolioTickers = new Set();
  state.selectedPromptTickers.clear();
  state.quickFilters.favorites = false;
  state.quickFilters.portfolio = false;
  const setVal = (id, v) => { const n = document.getElementById(id); if (n) n.value = v; };
  const setTxt = (id, v) => { const n = document.getElementById(id); if (n) n.textContent = v; };
  const setHtml = (id, v) => { const n = document.getElementById(id); if (n) n.innerHTML = v; };
  setVal('cfgApiKey', '');
  setTxt('cfgKeyStatus', '');
  setTxt('cfgAiTestResult', '');
  const tr = document.getElementById('cfgAiTestResult');
  if (tr) tr.classList.add('hidden');
  setTxt('cfgQuotaSummary', 'Hoje: 0/20 RPD • Último min: 0/5 RPM • 0 / 250.000 TPM');
  setVal('webPromptTextarea', '');
  setVal('webPromptUserNotes', '');
  setHtml('aiRankingBody', '');
  const arb = document.getElementById('aiRankingBody');
  if (arb) delete arb.dataset.hasResult;
  setHtml('dAiContent', '');
  ['settingsModal', 'aiHubModal'].forEach(id => {
    const m = document.getElementById(id);
    if (m) m.classList.add('hidden');
  });
}

let _stocksLoadPromise = null;
function ensureStocksLoaded() {
  if (_stocksLoadPromise) return _stocksLoadPromise;
  _stocksLoadPromise = (async () => {
    try {
      const stocksRes = await fetch('/api/stocks');
      if (!stocksRes.ok) throw new Error(`HTTP ${stocksRes.status}`);
      const market = await stocksRes.json();
      hydrateMarketPayload(market);
    } catch (err) {
      _stocksLoadPromise = null;
      showToast('Erro ao carregar dados iniciais: ' + err.message);
    }
  })();
  return _stocksLoadPromise;
}

async function refreshUserScopedData(skipPortfolioTickers = false) {
  const authed = Boolean(window.ValuationAuth && window.ValuationAuth.isAuthenticated());
  if (!authed) {
    resetUserScopedStateAndDom();
  }
  const reqs = [
    fetch('/api/user-state'),
    fetch('/api/config'),
  ];
  if (!skipPortfolioTickers && authed) {
    reqs.push(fetch('/api/portfolio/tickers').catch(() => null));
  }
  const [userRes, cfgRes, pfTksRes] = await Promise.all(reqs);
  if (userRes.ok) {
    const us = await userRes.json().catch(() => null);
    if (us && typeof us === 'object') state.userState = us;
  }
  if (cfgRes.ok) {
    const cf = await cfgRes.json().catch(() => null);
    if (cf && typeof cf === 'object') state.config = cf;
  }
  if (!skipPortfolioTickers) {
    state.realPortfolioTickers = new Set();
    if (pfTksRes && pfTksRes.ok) {
      const pfData = await pfTksRes.json().catch(() => null);
      if (pfData && Array.isArray(pfData.tickers)) {
        state.realPortfolioTickers = new Set(pfData.tickers.map(t => String(t || '').trim().toUpperCase()).filter(Boolean));
      }
    }
  }
}

async function initApp() {
  try {
    if (window.ValuationAuth && window.ValuationAuth.ready) {
      await window.ValuationAuth.ready;
    }
    const authed = Boolean(window.ValuationAuth && window.ValuationAuth.isAuthenticated());
    const pv = document.getElementById('portfolioView');
    const inPortfolio = Boolean(pv && !pv.classList.contains('hidden'));
    if (authed && inPortfolio) {
      // Prioritize Minha Carteira: skip redundant /api/portfolio/tickers (dashboard sets it)
      // and slightly defer the 234 KB /api/stocks payload so dashboard paints first.
      await refreshUserScopedData(true);
      setTimeout(() => { ensureStocksLoaded(); }, 180);
    } else {
      await Promise.all([
        ensureStocksLoaded(),
        refreshUserScopedData(false)
      ]);
    }
  } catch (err) {
    showToast('Erro ao carregar dados iniciais: ' + err.message);
  }
}

async function onAuthChanged() {
  try {
    await refreshUserScopedData();
    const pv = document.getElementById('portfolioView');
    const inPortfolio = pv && !pv.classList.contains('hidden');
    const authed = Boolean(window.ValuationAuth && window.ValuationAuth.isAuthenticated());
    document.querySelectorAll('.portfolio-only').forEach(node => {
      node.classList.toggle('hidden', !inPortfolio || !authed);
    });
    applyFiltersAndRender();
    if (state.currentTicker) syncDetailActionButtons();
  } catch {}
}

// ===== Event Bindings =====
function bindEvents() {
  // Collapsible filters
  document.getElementById('filtersToggle').addEventListener('click', (e) => {
    if (e.target.closest('button')) return;
    document.getElementById('filtersBody').classList.toggle('hidden');
    document.getElementById('filtersChevron').classList.toggle('collapsed');
  });

  // Defaults / Clear filters
  document.getElementById('btnResetDefaults').addEventListener('click', () => {
    document.getElementById('fDyMin').value = '6,00%';
    document.getElementById('fDyMax').value = '';
    document.getElementById('fPlMin').value = '3,00';
    document.getElementById('fPlMax').value = '15,00';
    document.getElementById('fDlMin').value = '';
    document.getElementById('fDlMax').value = '5,00';
    document.getElementById('fRoeMin').value = '10,00';
    document.getElementById('fLiqMin').value = '1.000.000,00';
    document.getElementById('fMarginMin').value = '10,00';
    document.getElementById('fIncludeNoMargin').checked = true;
    document.getElementById('pBazinRate').value = '6,00';
    document.getElementById('pGrahamCoef').value = '22,50';
    document.getElementById('pLynchGrowth').value = '3,00';
    document.getElementById('pDcfGrowth').value = '6,00';
    document.getElementById('pDcfDiscount').value = '14,50';
    state.selectedSegments.clear();
    state.page = 1;
    populateSegmentsDropdown();
    applyFiltersAndRender();
  });

  document.getElementById('btnClearFilters').addEventListener('click', () => {
    ['fDyMin', 'fDyMax', 'fPlMin', 'fPlMax', 'fDlMin', 'fDlMax', 'fRoeMin', 'fLiqMin', 'fMarginMin', 'tableTickerSearch'].forEach(id => {
      document.getElementById(id).value = '';
    });
    syncSearchInputs('');
    state.selectedSegments.clear();
    Object.keys(state.quickFilters).forEach(k => { state.quickFilters[k] = false; });
    document.querySelectorAll('.quick-pill').forEach(p => p.classList.remove('active'));
    state.page = 1;
    populateSegmentsDropdown();
    applyFiltersAndRender();
  });

  // Table search input (always searches across all stocks, preserving global rank)
  document.getElementById('tableTickerSearch').addEventListener('input', (e) => {
    syncSearchInputs(e.target.value);
    state.page = 1;
    applyFiltersAndRender();
  });

  document.getElementById('tableTickerSearchClear').addEventListener('click', () => {
    syncSearchInputs('');
    state.page = 1;
    applyFiltersAndRender();
  });

  // Filter inputs
  const filterIds = ['fDyMin', 'fDyMax', 'fPlMin', 'fPlMax', 'fDlMin', 'fDlMax', 'fRoeMin', 'fLiqMin', 'fMarginMin', 'pBazinRate', 'pGrahamCoef', 'pLynchGrowth', 'pDcfGrowth', 'pDcfDiscount'];
  filterIds.forEach(id => {
    document.getElementById(id).addEventListener('input', () => {
      state.page = 1;
      applyFiltersAndRender();
    });
  });
  document.getElementById('fIncludeNoMargin').addEventListener('change', () => {
    state.page = 1;
    applyFiltersAndRender();
  });

  // Quick filters
  const qMap = { qfFavorites: 'favorites', qfPortfolio: 'portfolio', qfPositiveAll: 'positiveAll' };
  Object.entries(qMap).forEach(([btnId, key]) => {
    document.getElementById(btnId).addEventListener('click', () => {
      state.quickFilters[key] = !state.quickFilters[key];
      document.getElementById(btnId).classList.toggle('active', state.quickFilters[key]);
      state.page = 1;
      applyFiltersAndRender();
    });
  });

  // Segment dropdown
  document.getElementById('segmentTrigger').addEventListener('click', (e) => {
    e.stopPropagation();
    document.getElementById('segmentMenu').classList.toggle('hidden');
  });
  document.addEventListener('click', (e) => {
    if (!e.target.closest('#segmentDropdown')) {
      document.getElementById('segmentMenu').classList.add('hidden');
    }
  });

  // Sorting
  document.getElementById('sortSelect').addEventListener('change', (e) => {
    state.sortKey = e.target.value;
    state.sortDir = state.sortKey === 'pl' ? 'asc' : 'desc';
    state.page = 1;
    applyFiltersAndRender();
  });

  document.querySelectorAll('.ranking-table thead th.sortable').forEach(th => {
    th.addEventListener('click', () => {
      const key = th.dataset.sort;
      if (state.sortKey === key) {
        state.sortDir = state.sortDir === 'desc' ? 'asc' : 'desc';
      } else {
        state.sortKey = key;
        state.sortDir = (key === 'ticker' || key === 'segmentoLabel' || key === 'pl') ? 'asc' : 'desc';
      }
      state.page = 1;
      applyFiltersAndRender();
    });
  });

  // Safe logo error fallback (no inline onerror attributes)
  document.getElementById('rankingTbody').addEventListener('error', (e) => {
    const img = e.target;
    if (img && img.tagName === 'IMG' && img.classList.contains('ticker-logo')) {
      img.style.display = 'none';
      if (img.nextElementSibling) img.nextElementSibling.style.display = 'inline-flex';
    }
  }, true);
  const dLogoEl = document.getElementById('dLogo');
  if (dLogoEl) {
    dLogoEl.addEventListener('error', () => { dLogoEl.style.display = 'none'; });
  }

  // Close open modals on Escape key
  document.addEventListener('keydown', (e) => {
    if (e.key !== 'Escape') return;
    ['settingsModal', 'aiHubModal', 'txModal', 'divModal', 'pfAiModal'].forEach(id => {
      const m = document.getElementById(id);
      if (m && !m.classList.contains('hidden')) m.classList.add('hidden');
    });
  });

  // Table row clicks, checkboxes & icon toggles
  document.getElementById('rankingTbody').addEventListener('click', (e) => {
    const checkCell = e.target.closest('.col-check');
    if (checkCell) {
      e.stopPropagation();
      const cb = checkCell.querySelector('.row-prompt-cb');
      if (!cb) return;
      const tk = cb.dataset.ticker;
      if (e.target !== cb) cb.checked = !cb.checked;
      if (cb.checked) state.selectedPromptTickers.add(tk);
      else state.selectedPromptTickers.delete(tk);
      const tr = checkCell.closest('tr');
      if (tr) tr.classList.toggle('row-selected', cb.checked);
      syncPromptSelectionUi();
      return;
    }
    const btn = e.target.closest('[data-action]');
    if (btn) {
      e.stopPropagation();
      const tk = btn.dataset.ticker;
      if (btn.dataset.action === 'fav') toggleFavorite(tk);
      return;
    }
    const tr = e.target.closest('tr[data-ticker]');
    if (tr) openStockDetail(tr.dataset.ticker);
  });

  document.getElementById('chkSelectAllVisible').addEventListener('change', (e) => {
    const check = e.target.checked;
    const startIdx = (state.page - 1) * state.pageSize;
    const visible = state.filtered.slice(startIdx, startIdx + state.pageSize);
    visible.forEach(s => {
      if (check) state.selectedPromptTickers.add(s.ticker);
      else state.selectedPromptTickers.delete(s.ticker);
    });
    document.querySelectorAll('#rankingTbody .row-prompt-cb').forEach(cb => {
      cb.checked = check;
      const tr = cb.closest('tr');
      if (tr) tr.classList.toggle('row-selected', check);
    });
    syncPromptSelectionUi();
  });

  document.getElementById('pageSizeSelect').addEventListener('change', (e) => {
    state.pageSize = Math.max(5, Number(e.target.value) || 20);
    state.page = 1;
    renderRankingTable();
    const scroller = document.querySelector('.ranking-table-scroll');
    if (scroller) scroller.scrollTop = 0;
  });

  document.getElementById('paginationControls').addEventListener('click', (e) => {
    const btn = e.target.closest('button[data-page]');
    if (!btn || btn.disabled) return;
    const nextPage = Number(btn.dataset.page);
    const totalPages = Math.max(1, Math.ceil(state.filtered.length / state.pageSize));
    if (!Number.isInteger(nextPage) || nextPage < 1 || nextPage > totalPages || nextPage === state.page) return;
    state.page = nextPage;
    renderRankingTable();
    const scroller = document.querySelector('.ranking-table-scroll');
    if (scroller) scroller.scrollTop = 0;
  });

  // Detail navigation & toggles
  const goRanking = () => switchMainView('ranking');
  const goHome = () => {
    const navPortfolio = document.getElementById('navPortfolio');
    if (navPortfolio) navPortfolio.click();
    else switchMainView('portfolio');
  };
  document.getElementById('btnBackRanking').addEventListener('click', goRanking);
  document.getElementById('brandHome').addEventListener('click', goHome);
  document.getElementById('dFavBtn').addEventListener('click', () => toggleFavorite(state.currentTicker));

  // Detail live recalculation
  ['dBazinDpa', 'dBazinDy', 'dGrahamLpa', 'dGrahamVpa', 'dLynchGrowth', 'dProjDy', 'dProjPayout', 'dProjLucro', 'dProjGrowth', 'dDcfGrowth', 'dDcfDiscount', 'dDcfFcl', 'dDcfPerp'].forEach(id => {
    document.getElementById(id).addEventListener('input', recalculateDetailView);
  });

  // Steppers
  document.getElementById('dBazinMinus').addEventListener('click', () => {
    const v = Math.max(1, (parsePt(document.getElementById('dBazinDy').value) ?? 6) - 0.5);
    document.getElementById('dBazinDy').value = fmtNum(v, 1) + '%';
    recalculateDetailView();
  });
  document.getElementById('dBazinPlus').addEventListener('click', () => {
    const v = (parsePt(document.getElementById('dBazinDy').value) ?? 6) + 0.5;
    document.getElementById('dBazinDy').value = fmtNum(v, 1) + '%';
    recalculateDetailView();
  });

  document.getElementById('dBazinToggleBase').addEventListener('click', () => {
    const base = state.stocks.find(s => s.ticker === state.currentTicker);
    if (!base) return;
    const dpa12m = base.dpa12m > 0 ? base.dpa12m : (base.price * ((base.dy || 0) / 100));
    const dpa5y = state.currentDetail && state.currentDetail.dpa5yAvg;

    if (state.detailBazinBase === '12M') {
      if (!dpa5y) { showToast('Média de 5 anos ainda carregando ou indisponível no Yahoo Finance.'); return; }
      state.detailBazinBase = '5A';
      document.getElementById('dBazinToggleBase').textContent = 'Base: 5A (Yahoo)';
      document.getElementById('dBazinDpa').value = fmtNum(dpa5y, 2);
    } else {
      state.detailBazinBase = '12M';
      document.getElementById('dBazinToggleBase').textContent = 'Base: 12M';
      document.getElementById('dBazinDpa').value = fmtNum(dpa12m, 2);
    }
    recalculateDetailView();
  });

  document.getElementById('dProjMinus').addEventListener('click', () => {
    const v = (parsePt(document.getElementById('dProjGrowth').value) ?? 0) - 2.0;
    document.getElementById('dProjGrowth').value = fmtPct(v);
    recalculateDetailView();
  });
  document.getElementById('dProjPlus').addEventListener('click', () => {
    const v = (parsePt(document.getElementById('dProjGrowth').value) ?? 0) + 2.0;
    document.getElementById('dProjGrowth').value = fmtPct(v);
    recalculateDetailView();
  });

  document.getElementById('dProjSave').addEventListener('click', () => {
    if (window.ValuationAuth && !window.ValuationAuth.isAuthenticated()) {
      showToast('Faça login para salvar suas projeções personalizadas.');
      return;
    }
    const tk = state.currentTicker;
    if (!state.userState.projections) state.userState.projections = {};
    state.userState.projections[tk] = {
      dyTarget: parsePt(document.getElementById('dProjDy').value) ?? 9,
      payout: parsePt(document.getElementById('dProjPayout').value) ?? 80,
      lucroProj: parsePt(document.getElementById('dProjLucro').value) ?? 0,
      growth: parsePt(document.getElementById('dProjGrowth').value) ?? 0
    };
    document.getElementById('dProjSavedBadge').textContent = 'Salvo';
    saveUserState();
    showToast(`Projeção salva para ${tk}!`);
  });

  document.getElementById('dProjReset').addEventListener('click', () => {
    const tk = state.currentTicker;
    if (state.userState.projections) delete state.userState.projections[tk];
    saveUserState();
    openStockDetail(tk);
  });

  document.getElementById('dDcfApplyAi').addEventListener('click', () => {
    const base = state.stocks.find(s => s.ticker === state.currentTicker);
    if (!base) return;
    const enriched = enrichStock(base, getValuationParams(), state.selic);
    document.getElementById('dDcfGrowth').value = fmtPct(enriched.quant.suggestedGrowth);
    document.getElementById('dDcfDiscount').value = fmtPct(enriched.quant.suggestedDiscount);
    document.getElementById('dDcfPerp').value = '2,50%';
    recalculateDetailView();
    showToast('Premissas DCF sugeridas pela IA aplicadas (Selic + Prêmio Setorial).');
  });

  document.getElementById('dDcfReset').addEventListener('click', () => {
    const base = state.stocks.find(s => s.ticker === state.currentTicker);
    const params = getValuationParams();
    document.getElementById('dDcfGrowth').value = fmtPct(params.dcfGrowth);
    document.getElementById('dDcfDiscount').value = fmtPct(params.dcfDiscount);
    document.getElementById('dDcfFcl').value = fmtNum(base.fclPerShare || (base.lpa > 0 ? base.lpa * 0.85 : 0), 2);
    document.getElementById('dDcfPerp').value = '2,50%';
    recalculateDetailView();
  });

  // Topbar & AI actions
  document.getElementById('btnSync').addEventListener('click', () => syncMarketData(false));
  updateSyncCooldownUi();
  document.getElementById('dBtnRefreshIntel').addEventListener('click', () => {
    if (state.currentTicker) loadStockPublicIntel(state.currentTicker, true);
  });
  document.querySelectorAll('.intel-tab').forEach(tab => {
    tab.addEventListener('click', () => {
      state.currentIntelTab = tab.dataset.intelTab;
      renderPublicIntelPanel();
    });
  });
  document.getElementById('dBtnRunAi').addEventListener('click', () => runSingleStockAi(false));

  // Unified AI Hub modal (Prompt IA default + in-app API analysis)
  document.getElementById('btnAiHub').addEventListener('click', () => openAiHubModal('ranking', 'web'));
  document.getElementById('dBtnWebPrompt').addEventListener('click', () => openAiHubModal('stock', 'web'));
  document.getElementById('closeAiHub').addEventListener('click', () => document.getElementById('aiHubModal').classList.add('hidden'));
  document.getElementById('aiHubModal').addEventListener('click', (e) => {
    if (e.target.id === 'aiHubModal') e.target.classList.add('hidden');
  });
  document.querySelectorAll('.ai-hub-tab').forEach(tab => {
    tab.addEventListener('click', () => switchAiHubTab(tab.dataset.aiHubTab));
  });
  document.querySelectorAll('.prompt-source-pill').forEach(pill => {
    pill.addEventListener('click', () => {
      state.aiHubSource = pill.dataset.promptSource;
      const apiBody = document.getElementById('aiRankingBody');
      if (apiBody) delete apiBody.dataset.hasResult;
      refreshAiHubModal();
    });
  });
  document.getElementById('btnRunAiHubApi').addEventListener('click', () => runRankingAi(false));
  document.getElementById('webPromptFocus').addEventListener('change', refreshAiHubModal);
  document.getElementById('webPromptUserNotes').addEventListener('input', refreshAiHubModal);
  document.getElementById('btnCopyWebPrompt').addEventListener('click', async () => {
    const txt = document.getElementById('webPromptTextarea').value;
    const ok = await copyPromptText(txt);
    showToast(ok ? 'Prompt copiado! Cole no Gemini Web (Ctrl+V).' : 'Não foi possível copiar automaticamente — selecione e use Ctrl+C.');
  });
  document.getElementById('btnCopyOpenGemini').addEventListener('click', async () => {
    const txt = document.getElementById('webPromptTextarea').value;
    const ok = await copyPromptText(txt);
    showToast(ok ? 'Prompt copiado! Abrindo Gemini Web — cole com Ctrl+V.' : 'Abrindo Gemini Web — copie o prompt manualmente.');
    window.open('https://gemini.google.com/app', '_blank', 'noopener,noreferrer');
  });

  // Settings modal
  const renderQuotaSummary = (q) => {
    const el = document.getElementById('cfgQuotaSummary');
    if (!q) {
      el.textContent = 'Hoje: 0/20 RPD • Último minuto: 0/5 RPM • 0 / 250.000 TPM';
      return;
    }
    el.textContent = `Hoje: ${q.rpdUsed}/${q.rpdLimit} RPD (restam ${q.rpdRemaining}) • Último min: ${q.rpmUsed}/${q.rpmLimit} RPM • ${Number(q.tpmUsed || 0).toLocaleString('pt-BR')} / ${Number(q.tpmLimit || 250000).toLocaleString('pt-BR')} TPM`;
  };

  const updateProviderVisibility = () => {
    const p = document.getElementById('cfgProvider').value;
    document.getElementById('cfgModelGroup').classList.toggle('hidden', p === 'local');
    document.getElementById('cfgKeyGroup').classList.toggle('hidden', p === 'local');
    document.getElementById('cfgModelHint').classList.toggle('hidden', p !== 'gemini');
    document.getElementById('cfgThinkingWrap').classList.toggle('hidden', p !== 'gemini');
    document.getElementById('cfgQuotaBox').classList.toggle('hidden', p === 'local');
    const defaults = { gemini: 'gemini-helium', groq: 'llama-3.3-70b-versatile', openrouter: 'meta-llama/llama-3.3-70b-instruct:free' };
    if (defaults[p] && !document.getElementById('cfgModel').value) {
      document.getElementById('cfgModel').value = defaults[p];
    }
  };
  document.getElementById('cfgProvider').addEventListener('change', () => {
    const p = document.getElementById('cfgProvider').value;
    const defaults = { gemini: 'gemini-helium', groq: 'llama-3.3-70b-versatile', openrouter: 'meta-llama/llama-3.3-70b-instruct:free', local: '' };
    document.getElementById('cfgModel').value = defaults[p] || '';
    if (p === 'gemini') document.getElementById('cfgThinkingLevel').value = 'XHIGH';
    document.getElementById('cfgAiTestResult').classList.add('hidden');
    updateProviderVisibility();
  });

  document.getElementById('btnSettings').addEventListener('click', async () => {
    try {
      const cfgResp = await fetch('/api/config');
      if (cfgResp.ok) state.config = await cfgResp.json();
    } catch {}
    document.getElementById('cfgProvider').value = state.config.aiProvider === 'ollama' ? 'local' : (state.config.aiProvider || 'local');
    document.getElementById('cfgModel').value = state.config.model || 'gemini-helium';
    document.getElementById('cfgThinkingLevel').value = state.config.thinkingLevel || 'XHIGH';
    document.getElementById('cfgAllowFallback').checked = Boolean(state.config.allowFallback);
    document.getElementById('cfgUseWebIntel').checked = state.config.useWebIntel !== false;
    document.getElementById('cfgApiKey').value = '';
    document.getElementById('cfgKeyStatus').textContent = state.config.hasApiKey ? `(Chave salva: ${state.config.maskedApiKey})` : '(Nenhuma chave salva)';
    document.getElementById('cfgRpmLimit').value = state.config.rpmLimit ?? 5;
    document.getElementById('cfgTpmLimit').value = state.config.tpmLimit ?? 250000;
    document.getElementById('cfgRpdLimit').value = state.config.rpdLimit ?? 20;
    document.getElementById('cfgCacheMinutes').value = state.config.aiCacheMinutes ?? 360;
    renderQuotaSummary(state.config.quota);
    document.getElementById('cfgAiTestResult').classList.add('hidden');
    updateProviderVisibility();
    document.getElementById('settingsModal').classList.remove('hidden');
  });

  document.getElementById('btnResetQuota').addEventListener('click', async () => {
    try {
      const resp = await fetch('/api/ai-quota/reset', {
        method: 'POST',
        headers: { 'X-Requested-With': 'ValuationIA' }
      });
      const q = await resp.json().catch(() => ({}));
      if (resp.ok) {
        state.config.quota = q;
        renderQuotaSummary(q);
        showToast('Contador diário de cota IA zerado!');
      } else {
        showToast(q.detail || q.error || 'Erro ao zerar contador de cota.');
      }
    } catch (err) {
      showToast('Erro ao zerar cota: ' + err.message);
    }
  });

  document.getElementById('btnTestAi').addEventListener('click', async () => {
    const btn = document.getElementById('btnTestAi');
    const statusEl = document.getElementById('cfgAiTestResult');
    btn.disabled = true;
    btn.textContent = 'Testando...';
    statusEl.className = 'ai-test-status';
    statusEl.textContent = 'Testando conexão com a API de IA (pode levar 15–45s em Thinking Extra High)...';
    statusEl.classList.remove('hidden');
    try {
      const payload = {
        aiProvider: document.getElementById('cfgProvider').value,
        model: document.getElementById('cfgModel').value.trim(),
        thinkingLevel: document.getElementById('cfgThinkingLevel').value,
        apiKey: document.getElementById('cfgApiKey').value.trim(),
        allowFallback: document.getElementById('cfgAllowFallback').checked,
        useWebIntel: document.getElementById('cfgUseWebIntel').checked,
        rpmLimit: Number(document.getElementById('cfgRpmLimit').value) || 5,
        tpmLimit: Number(document.getElementById('cfgTpmLimit').value) || 250000,
        rpdLimit: Number(document.getElementById('cfgRpdLimit').value) || 20
      };
      const resp = await fetch('/api/test-ai', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', 'X-Requested-With': 'ValuationIA' },
        body: JSON.stringify(payload)
      });
      const res = await resp.json();
      if (res.quota) {
        state.config.quota = res.quota;
        renderQuotaSummary(res.quota);
      }
      if (res.ok) {
        statusEl.className = 'ai-test-status ok';
        const sec = res.latencyMs ? `${(res.latencyMs / 1000).toFixed(2).replace('.', ',')}s` : 'instantâneo';
        const tok = (res.usage && res.usage.totalTokens) ? ` • ${Number(res.usage.totalTokens).toLocaleString('pt-BR')} tokens` : '';
        const thinkTxt = res.thinkingLevel ? ` (${res.thinkingLevel})` : '';
        const fb = res.fallbackUsed ? ' (fallback automático aplicado)' : '';
        statusEl.textContent = `Conectado! Modelo: ${res.modelUsed}${thinkTxt} • ${sec}${tok}${fb}`;
      } else {
        statusEl.className = 'ai-test-status err';
        statusEl.textContent = `Falha: ${res.error || 'Erro desconhecido'}`;
      }
    } catch (err) {
      statusEl.className = 'ai-test-status err';
      statusEl.textContent = `Erro na requisição: ${err.message}`;
    } finally {
      btn.disabled = false;
      btn.textContent = 'Testar Conexão IA';
    }
  });

  document.getElementById('closeSettings').addEventListener('click', () => document.getElementById('settingsModal').classList.add('hidden'));

  document.getElementById('btnSaveSettings').addEventListener('click', async () => {
    if (window.ValuationAuth && !window.ValuationAuth.isAuthenticated()) {
      showToast('Faça login para salvar suas configurações.');
      return;
    }
    const payload = {
      aiProvider: document.getElementById('cfgProvider').value,
      model: document.getElementById('cfgModel').value.trim(),
      thinkingLevel: document.getElementById('cfgThinkingLevel').value,
      allowFallback: document.getElementById('cfgAllowFallback').checked,
      useWebIntel: document.getElementById('cfgUseWebIntel').checked,
      apiKey: document.getElementById('cfgApiKey').value.trim(),
      rpmLimit: Number(document.getElementById('cfgRpmLimit').value) || 5,
      tpmLimit: Number(document.getElementById('cfgTpmLimit').value) || 250000,
      rpdLimit: Number(document.getElementById('cfgRpdLimit').value) || 20,
      aiCacheMinutes: Number(document.getElementById('cfgCacheMinutes').value) || 360
    };
    try {
      const resp = await fetch('/api/config', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', 'X-Requested-With': 'ValuationIA' },
        body: JSON.stringify(payload)
      });
      const res = await resp.json().catch(() => ({}));
      if (!resp.ok) {
        showToast(res.detail || res.error || 'Erro ao salvar configurações.');
        return;
      }
      const cfgResp = await fetch('/api/config');
      if (cfgResp.ok) {
        state.config = await cfgResp.json();
      }
      document.getElementById('settingsModal').classList.add('hidden');
      showToast('Configurações salvas!');
    } catch (err) {
      showToast('Erro ao salvar configurações: ' + err.message);
    }
  });
}

function switchMainView(viewName) {
  const rv = document.getElementById('rankingView');
  const dv = document.getElementById('detailView');
  const pv = document.getElementById('portfolioView');
  const nr = document.getElementById('navRanking');
  const np = document.getElementById('navPortfolio');

  rv.classList.toggle('hidden', viewName !== 'ranking');
  dv.classList.toggle('hidden', viewName !== 'detail');
  if (pv) pv.classList.toggle('hidden', viewName !== 'portfolio');
  if (nr) nr.classList.toggle('active', viewName === 'ranking' || viewName === 'detail');
  if (np) np.classList.toggle('active', viewName === 'portfolio');
  document.querySelectorAll('.ranking-only').forEach(node => {
    node.classList.toggle('hidden', viewName === 'portfolio');
  });
  document.querySelectorAll('.portfolio-only').forEach(node => {
    const authed = !window.ValuationAuth || window.ValuationAuth.isAuthenticated();
    node.classList.toggle('hidden', viewName !== 'portfolio' || !authed);
  });
  if ((viewName === 'ranking' || viewName === 'detail') && state.stocks.length === 0) {
    ensureStocksLoaded();
  }
}

window.ValuationApp = {
  openStockDetail,
  showToast,
  switchMainView,
  setRealPortfolioTickers,
  onAuthChanged,
  mdToHtml,
  escapeHtml,
  hasStock: (ticker) => state.stocks.some(s => s.ticker === String(ticker || '').trim().toUpperCase())
};

bindEvents();
initApp();
})();
