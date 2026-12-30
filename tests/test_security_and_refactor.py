from __future__ import annotations

import asyncio
import time
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from backend import ai_engine, app as app_mod, auth, portfolio_engine
from backend.b3_importer import classify_asset_class, parse_b3_file
from backend.database import UserPortfolio, dispose_all_engines, get_session
from backend.time_utils import sanitize_http_url, sanitize_ticker
from backend.valuation import build_ranking_csv_bytes
from backend.vault import VaultDecryptionError


@pytest.fixture()
def isolated_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    db_file = tmp_path / "sec_test.db"
    dispose_all_engines()
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{db_file.resolve().as_posix()}")
    monkeypatch.setenv("APP_SECRET_KEY", "test-secret-key-with-sufficient-entropy-123456")
    monkeypatch.setattr(app_mod, "_runtime_root", lambda: tmp_path)
    app_mod._MANUAL_SYNC_LAST_TS.clear()
    yield tmp_path
    app_mod._MANUAL_SYNC_LAST_TS.clear()
    dispose_all_engines()


def test_ticker_and_url_sanitizers() -> None:
    assert sanitize_ticker("petr4") == "PETR4"
    assert sanitize_ticker(" TAEE11 ") == "TAEE11"
    for bad in ("../stocks_cache", "a/b", "PETR4?x=1", "a b", ""):
        with pytest.raises(ValueError):
            sanitize_ticker(bad)

    assert sanitize_http_url("https://www.rad.cvm.gov.br/doc") == "https://www.rad.cvm.gov.br/doc"
    assert sanitize_http_url("http://example.com/a") == "http://example.com/a"
    assert sanitize_http_url("javascript:alert(1)") == ""
    assert sanitize_http_url("data:text/html,<script>") == ""
    assert sanitize_http_url("https://evil.com/\nfoo") == ""


def test_path_traversal_blocked_and_webhook_removed(isolated_env: Path) -> None:
    client = TestClient(app_mod.app)
    r1 = client.get("/api/stock?ticker=../stocks_cache")
    assert r1.status_code == 400
    r2 = client.get("/api/intel?ticker=../../config")
    assert r2.status_code == 400

    # Dead SSRF endpoint removed
    r_wh = client.post("/api/test-webhook", json={"webhookUrl": "http://127.0.0.1:9999"})
    assert r_wh.status_code in (404, 405)

    # Security headers present on responses
    r_h = client.get("/api/health")
    assert r_h.status_code == 200
    assert r_h.headers.get("X-Content-Type-Options") == "nosniff"
    assert r_h.headers.get("X-Frame-Options") == "DENY"
    assert r_h.headers.get("Referrer-Policy") == "strict-origin-when-cross-origin"
    assert r_h.headers.get("Cache-Control") == "no-store"

    # Malformed JSON returns 400, not 500
    r_bad_json = client.post("/api/ai-analyze", content="{bad", headers={"Content-Type": "application/json"})
    assert r_bad_json.status_code == 400


def test_gemini_model_path_injection_rejected() -> None:
    with pytest.raises(RuntimeError, match="inválido"):
        asyncio.run(ai_engine.invoke_gemini_generate("fake-key", "gemini-helium/../../evil", "hi"))


def test_server_portfolio_decryption_error_does_not_wipe(isolated_env: Path) -> None:
    user, _ = auth.register_user(isolated_env, "Alice", "alice@example.com", "strongpass123")
    with get_session(isolated_env) as session:
        row = session.get(UserPortfolio, user["id"])
        assert row is not None
        row.encrypted_payload = "corrupted-ciphertext-token"
        session.commit()

    with pytest.raises(VaultDecryptionError):
        auth.read_user_portfolio(isolated_env, user["id"])


def test_user_state_size_limit_and_password_max_len(isolated_env: Path) -> None:
    client = TestClient(app_mod.app)
    r_reg = client.post(
        "/api/auth/register",
        json={"name": "Bob", "email": "bob@example.com", "password": "a" * 200},
    )
    assert r_reg.status_code == 400

    r_ok = client.post(
        "/api/auth/register",
        json={"name": "Bob", "email": "bob@example.com", "password": "strongpass123"},
    )
    assert r_ok.status_code == 200

    big_payload = {"favorites": ["X" * 1000] * 300}
    r_big = client.post("/api/user-state", json=big_payload)
    assert r_big.status_code == 413


def test_google_link_revokes_previous_session_token(isolated_env: Path) -> None:
    user, _ = auth.register_user(isolated_env, "Carol", "carol@gmail.com", "strongpass123")
    old_tv = int(user["tokenVersion"])
    linked, meta = auth.login_or_register_google_user(
        isolated_env,
        sub="google-sub-carol",
        email="carol@gmail.com",
        name="Carol",
        picture="https://lh3.googleusercontent.com/avatar.png",
    )
    assert meta["linked"] is True
    assert linked["authProvider"] == "both"
    assert linked["hasPassword"] is True
    assert int(linked["tokenVersion"]) == old_tv + 1


def test_b3_importer_cri_fii_desdobro_zero_price_and_bad_xlsx() -> None:
    # CRI/CRA FIIs must NOT be classified as renda_fixa
    assert classify_asset_class("KNHY11", "KINEA HIGH YIELD CRI FDO INV IMOB", fii_tickers={"KNHY11"}) == "fii"
    assert classify_asset_class("RURA11", "ITAU ASSET RURAL FIAGRO CRA", fii_tickers={"RURA11"}) == "fii"
    assert classify_asset_class("KNCR11", "KINEA RENDIMENTOS IMOBILIARIOS CRI") == "fii"
    assert classify_asset_class("TESOURO IPCA+ 2035", "Tesouro IPCA+ 2035") == "renda_fixa"
    assert classify_asset_class("BNB", "Binance Coin") == "cripto"

    # Corrupt xlsx raises ValueError cleanly
    with pytest.raises(ValueError):
        parse_b3_file(b"not-a-valid-xlsx", "extrato.xlsx")
    with pytest.raises(ValueError):
        parse_b3_file(b"legacy-xls", "extrato.xls")

    # CSV Movimentação: Desdobro -> bonificacao (unitPrice 0), price=0 w/ val>0 -> val/qty, Debito dividend skipped, invalid date skipped
    csv_lines = [
        "Entrada/Saída;Data;Movimentação;Produto;Instituição;Quantidade;Preço unitário;Valor da Operação",
        "Credito;10/06/2026;Desdobro;ITSA4 - ITAUSA S.A.;XP;50;-;-",
        "Credito;11/06/2026;Transferência - Liquidação;PETR4 - PETROBRAS;XP;10;0,00;400,00",
        "Debito;12/06/2026;Dividendo;PETR4 - PETROBRAS;XP;10;1,00;10,00",
        "Credito;31/02/2026;Dividendo;PETR4 - PETROBRAS;XP;10;1,00;10,00",
    ]
    parsed = parse_b3_file(
        "\n".join(csv_lines).encode("utf-8"),
        "mov.csv",
        stock_tickers={"ITSA4", "PETR4"},
    )
    tx_by_tk = {t["ticker"]: t for t in parsed["transactions"]}
    assert tx_by_tk["ITSA4"]["operation"] == "bonificacao"
    assert tx_by_tk["ITSA4"]["unitPrice"] == 0.0
    assert tx_by_tk["ITSA4"]["quantity"] == 50.0
    assert tx_by_tk["PETR4"]["operation"] == "compra"
    assert tx_by_tk["PETR4"]["unitPrice"] == 40.0
    assert len(parsed["dividends"]) == 0


def test_fixed_income_default_rate_and_non_unit_redemption() -> None:
    txs_ipca = [
        {"id": "1", "date": "2025-01-01", "operation": "compra", "indexer": "IPCA", "unitPrice": 1000.0, "quantity": 1.0}
    ]
    pos = portfolio_engine.compute_fixed_income_position(txs_ipca, {"selic": 13.75, "cdi": 13.65, "ipca12m": 4.5}, as_of=date(2026, 1, 1))
    assert pos["rate"] == 0.0
    assert pos["currentValue"] < 1100.0  # NOT compounding at 100% a.a.!

    txs_cdb = [
        {"id": "1", "date": "2025-01-01", "operation": "compra", "indexer": "CDI", "rate": 100.0, "unitPrice": 1000.0, "quantity": 1.0},
        {"id": "2", "date": "2026-01-01", "operation": "venda", "indexer": "CDI", "rate": 100.0, "unitPrice": 1136.5, "quantity": 1.0, "fees": 0.0},
    ]
    pos_redeem = portfolio_engine.compute_fixed_income_position(txs_cdb, {"selic": 13.75, "cdi": 13.65, "ipca12m": 4.5}, as_of=date(2026, 1, 1))
    assert pos_redeem["realizedGain"] > 100.0


def test_lookup_price_on_date_no_lookahead_and_csv_formula_neutralization() -> None:
    series = {"2026-01-10": 50.0, "2026-01-20": 60.0}
    # Date before earliest bar uses trade fallback (no look-ahead!)
    assert portfolio_engine._lookup_price_on_date(series, "2025-12-01", 35.0) == 35.0
    assert portfolio_engine._lookup_price_on_date(series, "2026-01-15", 35.0) == 50.0
    assert portfolio_engine._lookup_price_on_date(series, "2026-01-25", 35.0) == 60.0

    csv_text = build_ranking_csv_bytes(
        [{"ticker": "EVIL3", "companyName": "=SUM(A1:A2)", "segmentoLabel": "+Cmd", "price": 10.0, "dy": 8.0, "pl": 5.0, "pvp": 1.0, "lpa": 2.0, "vpa": 10.0, "roe": 20.0}],
        selic=13.75,
    ).decode("utf-8-sig")
    assert "'=SUM(A1:A2)" in csv_text
    assert "'+Cmd" in csv_text


def test_multiuser_saved_projections_isolation(isolated_env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    async def _noop_macro(_rt=None):
        return {"selic": 13.75, "cdi": 13.65, "ipca12m": 4.5, "updatedAt": "30/12/2026"}

    async def _fake_quotes(_rt, _tks, force_refresh=False, crypto_tickers=None):
        return {"PETR4": {"ticker": "PETR4", "name": "Petrobras", "price": 40.0, "sector": "Petróleo", "dy": 10.0}}

    async def _noop_hist(_rt, _tks, earliest_date=None, force_refresh=False, crypto_tickers=None):
        return {}

    async def _noop_bench(_rt, earliest_date=None, force_refresh=False):
        return {}

    async def _noop_up(_rt, _tks, force_refresh=False):
        return {}

    monkeypatch.setattr(portfolio_engine, "get_bcb_macro_rates", _noop_macro)
    monkeypatch.setattr(portfolio_engine, "fetch_live_quotes_for_tickers", _fake_quotes)
    monkeypatch.setattr(portfolio_engine, "get_portfolio_price_history", _noop_hist)
    monkeypatch.setattr(portfolio_engine, "get_benchmarks_history", _noop_bench)
    monkeypatch.setattr(portfolio_engine, "get_upcoming_dividends_catalog", _noop_up)

    # Seed stocks_cache so valuation enriches PETR4
    portfolio_engine.write_tiered_cache(
        isolated_env,
        isolated_env / "data" / "stocks_cache.json",
        "stocks_cache",
        {"stocks": [{"ticker": "PETR4", "price": 40.0, "dy": 10.0, "lpa": 8.0, "vpa": 30.0, "numeroPapeis": 1000, "pl": 5.0, "roe": 25.0}]},
    )

    vault_data = {
        "transactions": [{"id": "t1", "date": "2026-01-02", "operation": "compra", "assetClass": "acao", "ticker": "PETR4", "quantity": 10.0, "unitPrice": 40.0}],
        "dividends": [],
        "targets": {"byClass": {}},
    }
    dash_default = asyncio.run(
        portfolio_engine.compute_portfolio_dashboard(isolated_env, vault_data, {"mode": "server", "locked": False}, saved_projections={})
    )
    dash_custom = asyncio.run(
        portfolio_engine.compute_portfolio_dashboard(
            isolated_env,
            vault_data,
            {"mode": "server", "locked": False},
            saved_projections={"PETR4": {"dyTarget": 10.0, "payout": 50.0, "growth": 0.0, "lucroProj": 12000.0}},
        )
    )
    p_def = dash_default["holdings"][0]["valuation"]["projectivePrice"]
    p_cust = dash_custom["holdings"][0]["valuation"]["projectivePrice"]
    assert p_cust == pytest.approx(60.0)  # (12000 * 0.5 / 1000) / 0.10 = 60.0
    assert p_def != p_cust
    assert dash_custom["holdings"][0]["valuation"]["projectiveSaved"] is True
    assert dash_default["holdings"][0]["valuation"]["projectiveSaved"] is False
