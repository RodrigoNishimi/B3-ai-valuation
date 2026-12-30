from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from backend.ai_engine import (
    extract_gemini_text,
    get_ai_cache_key,
    get_ai_quota_status,
    get_gemini_fallback_chain,
    get_gemini_request_settings,
    invoke_ai_analysis,
    read_ai_cache,
    record_ai_quota_usage,
    reset_ai_quota,
    test_ai_quota_allowance as check_ai_quota_allowance,
    write_ai_cache,
)
from backend.app import app
from backend.market_data import (
    get_stock_deep_dive,
    test_market_data_quality as validate_market_data_quality,
)
from backend.public_intel import (
    format_public_intel_for_prompt,
    get_stock_public_intel,
    normalize_company_match_name,
)
from backend.storage import read_json_file
from backend.valuation import (
    compute_default_stock_valuations,
    export_ranking_csv,
    format_pt_num,
    get_quant_ai_assessment,
    get_segment_info,
    parse_pt_number,
)

MOCK_BBSE = {
    "ticker": "BBSE3",
    "companyName": "BB SEGURIDADE PARTICIPAÇÕES S.A.",
    "price": 35.60,
    "dy": 13.07,
    "pl": 7.52,
    "pvp": 5.13,
    "lpa": 4.73,
    "vpa": 6.94,
    "dpa12m": 4.6529,
    "fclPerShare": 4.257,
    "margemLiquida": None,
    "roe": 68.17,
    "dlEbitda": None,
    "receitasCagr5": None,
    "liquidez": 327950000,
    "segmentoLabel": "Seguradora",
}


# 1. Parsers & Formatters
def test_parsers_and_formatters() -> None:
    assert parse_pt_number("R$ 35,60") == pytest.approx(35.6, abs=1e-4)
    assert parse_pt_number("12,52%") == pytest.approx(12.52, abs=1e-4)
    assert parse_pt_number("1.941.400.000") == pytest.approx(1941400000.0, abs=0.1)
    assert parse_pt_number("-0,46") == pytest.approx(-0.46, abs=1e-4)
    assert parse_pt_number("-") is None
    assert parse_pt_number("N/A") is None
    assert parse_pt_number(None) is None
    assert format_pt_num(13.75) == "13,75"
    assert format_pt_num(1234.5) == "1.234,50"
    assert format_pt_num(None) == "N/A"


# 2. Segment & BESST classification
@pytest.mark.parametrize(
    "sector,subsector,segment,expected_label,expected_besst",
    [
        ("Finance", "Seguros", "BB SEGURIDADE PARTICIPAÇÕES S.A.", "Seguradora", True),
        ("Finance", "Intermediários financeiros", "ITAU UNIBANCO HOLDING S.A.", "Bancos", True),
        ("Finance", "", "ITAUSA S.A.", "Holding", False),
        ("Utilities", "Energia Elétrica", "CEMIG", "Energia Elétrica", True),
        ("Utilities", "Água e Saneamento", "SANEPAR", "Saneamento", True),
        ("Communications", "", "TIM S.A.", "Telecomunicações", True),
        ("Energy Minerals", "Petróleo", "PETROBRAS", "Petrolífera/Biocomb.", False),
        ("Finance", "Real Estate Development", "MOURA DUBEUX ENGENHARIA", "Construção/Imóveis", False),
        ("Finance", "Construção Civil", "TRISUL S.A.", "Construção/Imóveis", False),
    ],
)
def test_segment_info(sector: str, subsector: str, segment: str, expected_label: str, expected_besst: bool) -> None:
    seg = get_segment_info(sector=sector, subsector=subsector, segment=segment)
    assert seg["label"] == expected_label
    assert seg["isBesst"] is expected_besst


# 3. Valuation Formulas
def test_valuation_formulas_and_edge_cases() -> None:
    v = compute_default_stock_valuations(MOCK_BBSE)
    assert v["bazinPrice"] == pytest.approx(77.55, abs=0.05)
    assert v["grahamPrice"] == pytest.approx(27.18, abs=0.05)
    assert v["lynchRatio"] == pytest.approx(2.14, abs=0.02)
    assert v["dcfPrice"] == pytest.approx(41.71, abs=0.15)

    edge = compute_default_stock_valuations(
        {"price": 10.0, "dy": 0.0, "pl": -5.0, "lpa": -1.0, "vpa": 5.0, "dpa12m": 0.0, "fclPerShare": 0.0}
    )
    assert edge["bazinPrice"] is None
    assert edge["grahamPrice"] is None
    assert edge["lynchRatio"] is None
    assert edge["dcfPrice"] is None

    dcf_inv = compute_default_stock_valuations(MOCK_BBSE, dcf_discount=2.5, dcf_perp=2.5)
    assert dcf_inv["dcfPrice"] is None


# 4. Quant AI, Gemini Helpers, Quota & Cache
def test_quant_ai_and_local_reports() -> None:
    v = compute_default_stock_valuations(MOCK_BBSE)
    q = get_quant_ai_assessment(MOCK_BBSE, selic=13.75, valuations=v)
    assert 0 <= q["score"] <= 100
    assert q["consensusCount"] == 3
    assert q["suggestedDiscount"] == pytest.approx(14.50, abs=0.01)

    trap = {
        "ticker": "TRAP3",
        "companyName": "TRAP S.A.",
        "price": 10.0,
        "dy": 18.5,
        "pl": 3.5,
        "roe": 4.0,
        "margemLiquida": 2.0,
        "dlEbitda": 4.9,
        "receitasCagr5": -12.0,
        "liquidez": 100000,
        "segmentoLabel": "Varejo/Consumo",
    }
    q_trap = get_quant_ai_assessment(trap, selic=13.75)
    risks_joined = " ".join(q_trap["risks"])
    assert "Value Trap" in risks_joined
    assert "CAGR Receita 5A" in risks_joined

    local_cfg = {"aiProvider": "local", "apiKey": ""}
    ai_stock = asyncio.run(
        invoke_ai_analysis({"mode": "stock", "selic": 13.75, "stock": MOCK_BBSE, "valuations": v}, local_cfg)
    )
    assert "13,75%" in ai_stock["markdown"] and "13.75%" not in ai_stock["markdown"]

    ai_rank = asyncio.run(
        invoke_ai_analysis(
            {
                "mode": "ranking",
                "selic": 13.75,
                "stocks": [
                    {
                        "ticker": "BBSE3",
                        "segmentoLabel": "Seguradora",
                        "price": 35.6,
                        "dy": 13.07,
                        "pl": 7.52,
                        "roe": 68.17,
                        "margemLiquida": None,
                        "dlEbitda": None,
                        "valuations": v,
                    }
                ],
            },
            local_cfg,
        )
    )
    assert "DL/EBITDA N/A" in ai_rank["markdown"] and "35,60" in ai_rank["markdown"]


def test_gemini_settings_fallback_and_thought_filter(tmp_path: Path) -> None:
    s_helium = get_gemini_request_settings("gemini-helium", base_max_tokens=700)
    assert s_helium["thinkingLevel"] == "XHIGH"
    assert s_helium["timeoutSec"] == 120
    assert s_helium["maxOutputTokens"] >= 24576

    s_helium_low = get_gemini_request_settings("gemini-helium", base_max_tokens=700, thinking_level="LOW")
    assert s_helium_low["thinkingLevel"] == "LOW"
    assert s_helium_low["timeoutSec"] == 60
    assert s_helium_low["maxOutputTokens"] == 4096

    s_hyd = get_gemini_request_settings("gemini-4-hydrogen", base_max_tokens=700)
    assert s_hyd["thinkingLevel"] == "LOW" and s_hyd["timeoutSec"] == 110 and s_hyd["maxOutputTokens"] >= 4096

    s_lite = get_gemini_request_settings("gemini-3.1-flash-lite", base_max_tokens=650)
    assert s_lite["thinkingLevel"] == "MINIMAL" and s_lite["timeoutSec"] == 25

    assert get_gemini_fallback_chain("", allow_fallback=False) == ["gemini-helium"]
    assert get_gemini_fallback_chain("models/gemini-4-hydrogen", allow_fallback=False) == ["gemini-4-hydrogen"]
    chain_fb = get_gemini_fallback_chain("models/gemini-4-hydrogen", allow_fallback=True)
    assert len(chain_fb) == 5 and chain_fb[0] == "gemini-4-hydrogen" and chain_fb[1] == "gemini-4-helium"
    chain_no_dup = get_gemini_fallback_chain("gemini-3.1-flash-lite", allow_fallback=True)
    assert len(chain_no_dup) == 4 and chain_no_dup[0] == "gemini-3.1-flash-lite"

    fake_resp = {
        "candidates": [
            {
                "content": {
                    "parts": [
                        {"thought": True, "text": "Raciocínio interno"},
                        {"text": "Resposta final em português."},
                    ]
                }
            }
        ]
    }
    assert extract_gemini_text(fake_resp) == "Resposta final em português."
    assert extract_gemini_text(None) is None

    # Cache & Quota Guardian
    ck = get_ai_cache_key("teste-cache-bbse3")
    write_ai_cache(tmp_path, ck, {"markdown": "Em cache", "provider": "gemini"})
    cached = read_ai_cache(tmp_path, ck, ttl_minutes=360)
    assert cached is not None and cached["markdown"] == "Em cache"

    q_cfg = {"rpmLimit": 5, "tpmLimit": 250000, "rpdLimit": 20}
    for _ in range(5):
        record_ai_quota_usage(tmp_path, "gemini-helium", 1000, 1500)
    q5 = get_ai_quota_status(tmp_path, q_cfg)
    assert q5["rpmUsed"] == 5 and q5["rpdUsed"] == 5
    rpm_block = check_ai_quota_allowance(tmp_path, q_cfg, estimated_input_tokens=500)
    assert not rpm_block["allowed"] and "RPM" in rpm_block["reason"]

    q_high_rpm = {"rpmLimit": 100, "tpmLimit": 250000, "rpdLimit": 20}
    tpm_block = check_ai_quota_allowance(tmp_path, q_high_rpm, estimated_input_tokens=246000)
    assert not tpm_block["allowed"] and "TPM" in tpm_block["reason"]

    for _ in range(15):
        record_ai_quota_usage(tmp_path, "gemini-helium", 100, 200)
    rpd_block = check_ai_quota_allowance(tmp_path, q_high_rpm, estimated_input_tokens=100)
    assert not rpd_block["allowed"] and "RPD" in rpd_block["reason"]

    reset_ai_quota(tmp_path)
    q_reset = get_ai_quota_status(tmp_path, q_cfg)
    assert q_reset["rpdUsed"] == 0 and q_reset["rpmUsed"] == 0


def test_public_intel_helpers() -> None:
    n_petr = normalize_company_match_name("PETRÓLEO BRASILEIRO S.A. - PETROBRAS")
    assert n_petr["full"] == "PETROLEO BRASILEIRO PETROBRAS" and "PETROBRAS" in n_petr["core"]
    n_sanb = normalize_company_match_name("BCO SANTANDER (BRASIL) S.A.")
    assert "BANCO SANTANDER" in n_sanb["full"] and n_sanb["core"] == "SANTANDER"

    mock_intel = {
        "ticker": "PETR4",
        "financials": {
            "ultimoBalanco": "30/09/2026",
            "receitaLiquida3m": 169353000000,
            "receitaLiquida12m": 589940000000,
            "ebit3m": 79023000000,
            "ebit12m": 262571000000,
            "lucroLiquido3m": 39750000000,
            "lucroLiquido12m": 140421000000,
            "dividaBruta": 362505000000,
            "disponibilidades": 62636000000,
            "dividaLiquida": 299869000000,
        },
        "proventos": [
            {"dataCom": "07/12/2026", "tipo": "DIVIDENDO", "valor": 1.2104, "valorRaw": "1,2104", "dataPagamento": "23/12/2026"}
        ],
        "cvmFilings": [{"date": "10/11/2026", "category": "Fato Relevante", "subject": "Resultado do 3T26 e dividendos"}],
        "news": [{"date": "07/12/2026", "source": "Seu Dinheiro", "title": "Petrobras anuncia proventos"}],
    }
    full = format_public_intel_for_prompt(mock_intel, compact=False)
    assert "30/09/2026" in full and "1,2104" in full and "Fato Relevante" in full and "Seu Dinheiro" in full
    comp = format_public_intel_for_prompt(mock_intel, compact=True)
    assert comp.startswith("PETR4: CVM [") and "Notícias [" in comp


# 5. CSV Export
def test_csv_export_utf8_bom_ptbr(tmp_path: Path) -> None:
    out_csv = tmp_path / "ranking_test.csv"
    export_ranking_csv(out_csv, [MOCK_BBSE], selic=13.75)
    raw = out_csv.read_bytes()
    assert raw.startswith(b"\xef\xbb\xbf")
    lines = raw.decode("utf-8-sig").splitlines()
    assert len(lines) == 2
    assert len(lines[0].split(";")) == 15
    assert "BBSE3" in lines[1] and "35,6" in lines[1]


# 6. Cached Dataset Integrity
def test_cached_dataset_integrity() -> None:
    dq = asyncio.run(validate_market_data_quality(ROOT_DIR, include_live=False))
    assert dq["ok"] is True
    assert dq["count"] >= 300
    assert len(dq["duplicateTickers"]) == 0
    assert len(dq["invalidPriceTickers"]) == 0
    assert dq["replacementCharCount"] == 0

    cache = read_json_file(ROOT_DIR / "data" / "stocks_cache.json")
    by_tk = {s["ticker"]: s for s in cache["stocks"]}
    assert by_tk["BRBI11"]["dlEbitda"] is None
    assert -1.0 < by_tk["WIZC3"]["dlEbitda"] < 0
    assert 0.4 < by_tk["PETR4"]["dlEbitda"] < 2.0
    assert by_tk["ITUB4"]["segmentoLabel"] == "Bancos" and by_tk["ITUB4"]["isBesst"] is True
    assert by_tk["MDNE3"]["segmentoLabel"] == "Construção/Imóveis" and by_tk["MDNE3"]["isBesst"] is False
    assert by_tk["PETR4"]["lucrosCagr5"] is None and by_tk["PETR4"]["receitasCagr5"] is not None


# 7. Live API Cross-Checks
def test_live_apis_and_public_intel() -> None:
    dq_live = asyncio.run(validate_market_data_quality(ROOT_DIR, include_live=True))
    assert dq_live["liveSelic"] is not None and abs(dq_live["liveSelic"] - dq_live["selic"]) <= 0.5
    for lc in dq_live["livePriceChecks"]:
        assert "error" not in lc, f"Yahoo error on {lc['ticker']}: {lc.get('error')}"
        assert abs(lc["diffPct"]) <= 8.0, f"Price drift on {lc['ticker']}: {lc['diffPct']}%"

    dd_bbse = asyncio.run(get_stock_deep_dive(ROOT_DIR, "BBSE3"))
    assert dd_bbse["dpa5yAvg"] is not None and 2.5 <= dd_bbse["dpa5yAvg"] <= 5.0
    assert 1_900_000_000 <= dd_bbse["fundamentus"]["numeroPapeis"] <= 2_000_000_000

    dd_taee = asyncio.run(get_stock_deep_dive(ROOT_DIR, "TAEE11"))
    assert dd_taee["fundamentus"]["unitFactor"] == 3
    assert 330_000_000 <= dd_taee["fundamentus"]["numeroPapeis"] <= 360_000_000

    petr_intel = asyncio.run(
        get_stock_public_intel(
            ROOT_DIR,
            ticker="PETR4",
            company_name="PETROLEO BRASILEIRO S.A. PETROBRAS",
            force_refresh=True,
        )
    )
    assert len(petr_intel["proventos"]) >= 1
    assert len(petr_intel["cvmFilings"]) >= 1
    assert len(petr_intel["news"]) >= 1
    assert petr_intel["financials"]["receitaLiquida12m"] > petr_intel["financials"]["receitaLiquida3m"] > 0
    assert petr_intel["financials"]["lucroLiquido3m"] > 0


# 8. FastAPI HTTP Endpoints
def test_fastapi_endpoints() -> None:
    client = TestClient(app)

    h = client.get("/api/health")
    assert h.status_code == 200
    h_json = h.json()
    assert h_json["ok"] is True and h_json["backend"] == "python-fastapi"

    home = client.get("/")
    assert home.status_code == 200
    assert "tableTickerSearch" in home.text
    assert "btnAiHub" in home.text and "aiHubModal" in home.text
    assert "qfBesst" not in home.text
    assert 'id="searchInput"' not in home.text
    assert "chkSearchAllStocks" not in home.text
    assert "btnShowMore" not in home.text
    assert 'data-prompt-source="top5"' not in home.text
    assert 'data-prompt-source="topAi"' not in home.text
    assert "rankingPagination" in home.text
    assert "Prompt IA" in home.text and "No App (API)" in home.text
    assert "publicIntelCard" in home.text
    assert "<h3>Configurações</h3>" in home.text
    assert 'id="pfTabAnalysis"' in home.text
    assert 'id="pfBtnPrivacy"' in home.text and "portfolio-only" in home.text
    assert 'id="pfTabImport"' not in home.text
    assert 'id="pfBtnGoImport"' not in home.text
    assert "Minha Carteira Consolidada" not in home.text
    assert ">Melhores</button>" in home.text
    assert ">Padrão</button>" not in home.text
    for fid in ("fDyMin", "fDyMax", "fPlMin", "fPlMax", "fDlMin", "fDlMax", "fRoeMin", "fLiqMin", "fMarginMin"):
        assert f'id="{fid}"' in home.text
        marker = f'id="{fid}"'
        tag = home.text[home.text.index(marker) : home.text.index("/>", home.text.index(marker))]
        assert 'value="' not in tag, f"Filter input {fid} should default to empty"
    assert home.text.index('id="shownCount"') > home.text.index('id="rankingPagination"')
    assert 'id="authGateCard"' in home.text
    assert 'id="btnAuthGoogle"' in home.text
    assert 'src="/auth.js"' in home.text
    auth_js = client.get("/auth.js")
    assert auth_js.status_code == 200 and "ValuationAuth" in auth_js.text
    assert client.get("/api/portfolio/dashboard").status_code == 401
    for removed in (
        "pfSecStatusBox",
        "pfCurPw",
        "pfNewPw",
        "pfBtnSavePassword",
        "pfBtnLockVault",
        "vaultLockCard",
        "authLegacyImportWrap",
        "cfgOllamaUrl",
        "cfgAutoMinutes",
        "cfgWebhook",
        "btnTestWebhook",
        "agendar_tarefa.ps1",
        "Cofre Local",
        "Windows DPAPI",
    ):
        assert removed not in home.text, f"Local-only element should be removed: {removed}"

    core = client.get("/valuation_core.js")
    assert core.status_code == 200 and "buildWebAiRankingPrompt" in core.text

    tests_page = client.get("/tests.html")
    assert tests_page.status_code == 200

    val = client.get("/api/validate")
    assert val.status_code == 200 and val.json()["ok"] is True and val.json()["count"] >= 300

    cfg = client.get("/api/config")
    assert cfg.status_code == 200
    cfg_json = cfg.json()
    assert "apiKey" not in cfg_json
    assert cfg_json["model"] == "gemini-helium"
    assert cfg_json["thinkingLevel"] == "XHIGH"
    assert cfg_json["useWebIntel"] is True
    assert (cfg_json["rpmLimit"], cfg_json["tpmLimit"], cfg_json["rpdLimit"]) == (5, 250000, 20)

    quota = client.get("/api/ai-quota")
    assert quota.status_code == 200
    assert (quota.json()["rpmLimit"], quota.json()["tpmLimit"], quota.json()["rpdLimit"]) == (5, 250000, 20)

    intel = client.get("/api/intel?ticker=PETR4")
    assert intel.status_code == 200
    intel_json = intel.json()
    assert intel_json["ticker"] == "PETR4"
    assert len(intel_json["cvmFilings"]) >= 1
    assert len(intel_json["proventos"]) >= 1
    assert len(intel_json["news"]) >= 1

    st_taee = client.get("/api/stock?ticker=TAEE11")
    assert st_taee.status_code == 200
    assert st_taee.json()["deepDive"]["fundamentus"]["unitFactor"] == 3

    csv_resp = client.get("/api/export.csv")
    assert csv_resp.status_code == 200 and len(csv_resp.content) > 5000

    # Path traversal protection check
    trav = client.get("/../data/config.json")
    assert trav.status_code == 404


def test_ranking_ai_custom_source_and_limit_15() -> None:
    from backend.ai_engine import invoke_ai_analysis

    stocks = [
        {
            "ticker": f"TST{i}",
            "companyName": f"Empresa {i}",
            "segmentoLabel": "Bancos",
            "price": 10.0 + i,
            "dy": 8.0,
            "pl": 6.0,
            "roe": 18.0,
            "margemLiquida": 15.0,
            "dlEbitda": 1.0,
            "valuations": {"bazinPrice": 20.0, "grahamPrice": 18.0, "lynchRatio": 1.8, "dcfPrice": 22.0},
        }
        for i in range(1, 13)
    ]
    res = asyncio.run(
        invoke_ai_analysis(
            {"mode": "ranking", "selic": 13.75, "stocks": stocks, "sourceLabel": "Minha Carteira"},
            {"aiProvider": "local"},
        )
    )
    md = res["markdown"]
    assert "Minha Carteira" in md
    assert "(12 ações)" in md
    assert "TST1" in md and "TST12" in md
