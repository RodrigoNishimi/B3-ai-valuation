from __future__ import annotations

import io
import re
import zipfile
from datetime import date
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient
from openpyxl import Workbook

import backend.app as app_mod
from backend.b3_importer import parse_b3_file
from backend.portfolio_engine import (
    compute_fixed_income_position,
    compute_holdings_from_ledger,
    compute_rebalancing,
)
from backend.vault import (
    VaultLockedError,
    default_vault_data,
    get_vault_status,
    lock_vault,
    read_vault,
    set_vault_password,
    unlock_vault,
    write_vault,
)


def _make_xlsx_bytes(headers: list[str], rows: list[list[object]]) -> bytes:
    wb = Workbook()
    ws = wb.active
    ws.append(headers)
    for r in rows:
        ws.append(r)
    buf = io.BytesIO()
    wb.save(buf)
    wb.close()
    return buf.getvalue()


def test_vault_dpapi_roundtrip_and_no_plaintext(tmp_path: Path) -> None:
    data = default_vault_data()
    data["transactions"].append(
        {
            "id": "tx-1",
            "date": "2026-01-10",
            "operation": "compra",
            "assetClass": "acao",
            "ticker": "PETR4",
            "quantity": 100,
            "unitPrice": 12345.67,
        }
    )
    write_vault(tmp_path, data)

    vault_file = tmp_path / "data" / "portfolio_vault.enc"
    assert vault_file.exists()
    raw_text = vault_file.read_text(encoding="utf-8")
    assert "PETR4" not in raw_text
    assert "12345" not in raw_text

    loaded = read_vault(tmp_path)
    assert len(loaded["transactions"]) == 1
    assert loaded["transactions"][0]["ticker"] == "PETR4"
    assert loaded["transactions"][0]["unitPrice"] == 12345.67


def test_vault_password_lock_unlock_and_revert(tmp_path: Path) -> None:
    data = default_vault_data()
    data["transactions"].append(
        {
            "id": "tx-pw",
            "date": "2026-02-01",
            "operation": "compra",
            "assetClass": "fii",
            "ticker": "HGLG11",
            "quantity": 10,
            "unitPrice": 150.0,
        }
    )
    write_vault(tmp_path, data)

    status = set_vault_password(tmp_path, current_password="", new_password="SenhaForte123")
    assert status["mode"] == "password"
    assert status["locked"] is False

    vault_file = tmp_path / "data" / "portfolio_vault.enc"
    raw_text = vault_file.read_text(encoding="utf-8")
    assert "HGLG11" not in raw_text

    lock_vault(tmp_path)
    assert get_vault_status(tmp_path)["locked"] is True
    with pytest.raises(VaultLockedError):
        read_vault(tmp_path)

    assert unlock_vault(tmp_path, "errada") is False
    assert unlock_vault(tmp_path, "SenhaForte123") is True
    assert get_vault_status(tmp_path)["locked"] is False
    assert read_vault(tmp_path)["transactions"][0]["ticker"] == "HGLG11"

    # Revert back to DPAPI mode
    status_back = set_vault_password(tmp_path, current_password="SenhaForte123", new_password="")
    assert status_back["mode"] == "dpapi"
    assert status_back["locked"] is False
    assert read_vault(tmp_path)["transactions"][0]["ticker"] == "HGLG11"


def test_ledger_weighted_avg_sale_bonificacao_and_split() -> None:
    txs = [
        {"id": "1", "date": "2025-01-10", "operation": "compra", "assetClass": "acao", "ticker": "PETR4", "quantity": 100, "unitPrice": 30.0, "fees": 0.0},
        {"id": "2", "date": "2025-02-10", "operation": "compra", "assetClass": "acao", "ticker": "PETR4", "quantity": 100, "unitPrice": 40.0, "fees": 0.0},
        # Avg price = 35.0; sell 50 at 45.0 -> realized = 500.0, remaining qty = 150, cost = 5250.0
        {"id": "3", "date": "2025-03-10", "operation": "venda", "assetClass": "acao", "ticker": "PETR4", "quantity": 50, "unitPrice": 45.0, "fees": 0.0},
        # Bonificação: +10 shares at cost 10.0 -> qty = 160, cost = 5350.0
        {"id": "4", "date": "2025-04-10", "operation": "bonificacao", "assetClass": "acao", "ticker": "PETR4", "quantity": 10, "unitPrice": 10.0, "fees": 0.0},
        # Desdobramento 2:1 -> qty = 320, cost = 5350.0, avg = 16.71875 -> 16.72
        {"id": "5", "date": "2025-05-10", "operation": "desdobramento", "assetClass": "acao", "ticker": "PETR4", "quantity": 2.0, "unitPrice": 0.0, "fees": 0.0},
    ]
    divs = [
        {"id": "d1", "payDate": date.today().strftime("%Y-%m-%d"), "ticker": "PETR4", "assetClass": "acao", "netValue": 320.0}
    ]
    quotes = {"PETR4": {"price": 20.0, "name": "Petrobras", "sector": "Petróleo", "dy": 10.0}}
    holdings = compute_holdings_from_ledger(txs, divs, quotes, {"selic": 13.75, "cdi": 13.65, "ipca12m": 4.5})
    assert len(holdings) == 1
    h = holdings[0]
    assert h["quantity"] == pytest.approx(320.0)
    assert h["invested"] == pytest.approx(5350.0)
    assert h["avgPrice"] == pytest.approx(16.72)
    assert h["realizedGain"] == pytest.approx(500.0)
    assert h["currentValue"] == pytest.approx(6400.0)
    assert h["capitalGain"] == pytest.approx(1050.0)
    assert h["dividendsTotal"] == pytest.approx(320.0)
    assert h["totalReturn"] == pytest.approx(1870.0)


def test_fixed_income_compounding_and_regressive_ir() -> None:
    macro = {"selic": 13.75, "cdi": 13.65, "ipca12m": 4.50}

    # 100 days (IR 22.5%) - CDI 110%
    tx_short = [{"id": "1", "date": "2026-01-01", "operation": "compra", "quantity": 1, "unitPrice": 1000.0, "indexer": "CDI", "rate": 110.0, "isTaxExempt": False}]
    fi_short = compute_fixed_income_position(tx_short, macro, as_of=date(2026, 4, 11))
    assert fi_short["grossValue"] > 1000.0
    assert fi_short["estimatedIr"] == pytest.approx(fi_short["grossGain"] * 0.225, abs=0.05)

    # 300 days (IR 20%) - IPCA + 6%
    tx_mid = [{"id": "2", "date": "2026-01-01", "operation": "compra", "quantity": 1, "unitPrice": 1000.0, "indexer": "IPCA", "rate": 6.0, "isTaxExempt": False}]
    fi_mid = compute_fixed_income_position(tx_mid, macro, as_of=date(2026, 10, 28))
    assert fi_mid["estimatedIr"] == pytest.approx(fi_mid["grossGain"] * 0.20, abs=0.05)

    # 500 days (IR 17.5%) - PREFIXADO 12%
    tx_500 = [{"id": "3", "date": "2025-01-01", "operation": "compra", "quantity": 1, "unitPrice": 1000.0, "indexer": "PREFIXADO", "rate": 12.0, "isTaxExempt": False}]
    fi_500 = compute_fixed_income_position(tx_500, macro, as_of=date(2026, 5, 16))
    assert fi_500["estimatedIr"] == pytest.approx(fi_500["grossGain"] * 0.175, abs=0.05)

    # 800 days (IR 15%) - PREFIXADO 12%
    fi_800 = compute_fixed_income_position(tx_500, macro, as_of=date(2027, 3, 12))
    assert fi_800["estimatedIr"] == pytest.approx(fi_800["grossGain"] * 0.15, abs=0.05)

    # Tax exempt LCI/LCA -> 0% IR
    tx_exempt = [{"id": "4", "date": "2025-01-01", "operation": "compra", "quantity": 1, "unitPrice": 1000.0, "indexer": "CDI", "rate": 90.0, "isTaxExempt": True}]
    fi_ex = compute_fixed_income_position(tx_exempt, macro, as_of=date(2026, 1, 1))
    assert fi_ex["estimatedIr"] == 0.0
    assert fi_ex["netValue"] == fi_ex["grossValue"]


def test_b3_xlsx_importer_negociacao_movimentacao_and_dedup() -> None:
    neg_bytes = _make_xlsx_bytes(
        ["Data do Negócio", "Tipo de Movimentação", "Mercado", "Prazo/Vencimento", "Instituição", "Código de Negociação", "Quantidade", "Preço", "Valor"],
        [
            ["15/06/2026", "Compra", "Mercado Fracionário", "-", "XP INVESTIMENTOS", "PETR4F", 15, 36.50, 547.50],
            ["20/07/2026", "Compra", "Mercado à Vista", "-", "CLEAR", "HGLG11", 10, 152.00, 1520.00],
        ],
    )
    res1 = parse_b3_file(
        neg_bytes,
        "negociacao.xlsx",
        fii_tickers={"HGLG11"},
        stock_tickers={"PETR4"},
    )
    assert res1["formatDetected"] == "b3_negociacao"
    assert len(res1["transactions"]) == 2
    assert res1["transactions"][0]["ticker"] == "PETR4"
    assert res1["transactions"][0]["assetClass"] == "acao"
    assert res1["transactions"][1]["ticker"] == "HGLG11"
    assert res1["transactions"][1]["assetClass"] == "fii"
    assert res1["duplicatesSkipped"] == 0

    hashes = {t["importHash"] for t in res1["transactions"]}
    res1_dup = parse_b3_file(neg_bytes, "negociacao.xlsx", existing_tx_hashes=hashes)
    assert len(res1_dup["transactions"]) == 0
    assert res1_dup["duplicatesSkipped"] == 2

    mov_bytes = _make_xlsx_bytes(
        ["Entrada/Saída", "Data", "Movimentação", "Produto", "Instituição", "Quantidade", "Preço unitário", "Valor da Operação"],
        [
            ["Credito", "10/08/2026", "Dividendo", "PETR4 - PETROLEO BRASILEIRO S.A.", "XP", 15, 1.20, 18.00],
            ["Credito", "12/08/2026", "Juros Sobre Capital Próprio", "ITSA4 - ITAUSA S.A.", "XP", 100, 0.25, 25.00],
            ["Credito", "15/08/2026", "Rendimento", "HGLG11 - CSHG LOGISTICA FII", "CLEAR", 10, 1.10, 11.00],
        ],
    )
    res2 = parse_b3_file(
        mov_bytes,
        "movimentacao.xlsx",
        fii_tickers={"HGLG11"},
        stock_tickers={"PETR4", "ITSA4"},
    )
    assert res2["formatDetected"] == "b3_movimentacao"
    assert len(res2["dividends"]) == 3
    types = {d["ticker"]: d["type"] for d in res2["dividends"]}
    assert types == {"PETR4": "dividendo", "ITSA4": "jcp", "HGLG11": "rendimento"}

    div_hashes = {d["importHash"] for d in res2["dividends"]}
    res2_dup = parse_b3_file(mov_bytes, "movimentacao.xlsx", existing_div_hashes=div_hashes)
    assert len(res2_dup["dividends"]) == 0
    assert res2_dup["duplicatesSkipped"] == 3


def test_rebalancing_distributes_to_underweight_classes() -> None:
    dashboard = {
        "kpis": {"totalValue": 10000.0},
        "holdings": [
            {"ticker": "PETR4", "assetClass": "acao", "currentValue": 8000.0, "weightPct": 80.0, "valuation": {"aiScore": 90}},
            {"ticker": "HGLG11", "assetClass": "fii", "currentValue": 2000.0, "weightPct": 20.0, "valuation": None},
        ],
        "targets": {"byClass": {"acao": 50.0, "fii": 50.0, "renda_fixa": 0.0, "etf": 0.0, "bdr": 0.0, "cripto": 0.0}},
    }
    reb = compute_rebalancing(dashboard, contribution_amount=4000.0)
    by_cls = {r["assetClass"]: r for r in reb["rows"]}
    assert reb["projectedTotal"] == 14000.0
    # Future target is 7000 acao / 7000 fii -> acao has surplus, fii gets all 4000
    assert by_cls["acao"]["suggestedAmount"] == 0.0
    assert by_cls["fii"]["suggestedAmount"] == 4000.0
    assert by_cls["fii"]["suggestedTickers"] == ["HGLG11"]


def test_portfolio_fastapi_crud_import_lock_and_export(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(app_mod, "ROOT_DIR", tmp_path)
    monkeypatch.setattr(app_mod, "CACHE_PATH", tmp_path / "data" / "stocks_cache.json")
    monkeypatch.setattr(
        app_mod,
        "get_fii_catalog",
        AsyncMock(return_value={"HGLG11": {"ticker": "HGLG11", "name": "CSHG Logística", "price": 160.0, "sector": "FII - Logística"}}),
    )

    import backend.portfolio_engine as pe_mod

    monkeypatch.setattr(
        pe_mod,
        "get_bcb_macro_rates",
        AsyncMock(return_value={"selic": 13.75, "cdi": 13.65, "ipca12m": 4.5, "updatedAt": "22/12/2026"}),
    )
    monkeypatch.setattr(
        pe_mod,
        "fetch_live_quotes_for_tickers",
        AsyncMock(return_value={"PETR4": {"ticker": "PETR4", "name": "Petrobras", "price": 40.0, "sector": "Petróleo", "dy": 12.0}}),
    )
    monkeypatch.setattr(
        pe_mod,
        "get_portfolio_price_history",
        AsyncMock(return_value={"PETR4": {"2026-01-10": 35.0, "2026-05-10": 38.0}}),
    )
    monkeypatch.setattr(
        pe_mod,
        "get_benchmarks_history",
        AsyncMock(
            return_value={
                "cdi": {"key": "cdi", "label": "CDI", "color": "#fbbf24", "source": "mock", "monthlyReturns": {"2026-01": 1.0, "2026-05": 1.0}},
                "ipca": {"key": "ipca", "label": "IPCA", "color": "#4ade80", "source": "mock", "monthlyReturns": {"2026-01": 0.4, "2026-05": 0.3}},
            }
        ),
    )

    client = TestClient(app_mod.app)
    r_reg = client.post(
        "/api/auth/register",
        json={"name": "Teste", "email": "pf1@teste.com", "password": "Password123"},
    )
    assert r_reg.status_code == 200

    # Vault status
    st = client.get("/api/portfolio/vault-status")
    assert st.status_code == 200
    assert st.json()["encrypted"] is True

    # Add transaction
    add_tx = client.post(
        "/api/portfolio/transactions",
        json={
            "date": "2026-01-10",
            "operation": "compra",
            "assetClass": "acao",
            "ticker": "PETR4",
            "quantity": 100,
            "unitPrice": 35.0,
        },
    )
    assert add_tx.status_code == 200
    tx_id = add_tx.json()["transaction"]["id"]

    # Update transaction
    upd = client.put(f"/api/portfolio/transactions/{tx_id}", json={"quantity": 120})
    assert upd.status_code == 200
    assert upd.json()["transaction"]["quantity"] == 120

    # Add & delete dividend
    add_div = client.post(
        "/api/portfolio/dividends",
        json={"payDate": "2026-05-10", "ticker": "PETR4", "assetClass": "acao", "type": "dividendo", "netValue": 250.0},
    )
    assert add_div.status_code == 200
    div_id = add_div.json()["dividend"]["id"]

    # Import B3 xlsx preview=true then preview=false
    xlsx_bytes = _make_xlsx_bytes(
        ["Data do Negócio", "Tipo de Movimentação", "Instituição", "Código de Negociação", "Quantidade", "Preço", "Valor"],
        [["15/06/2026", "Compra", "XP", "HGLG11", 10, 150.0, 1500.0]],
    )
    prev = client.post(
        "/api/portfolio/import-b3",
        files={"file": ("neg.xlsx", xlsx_bytes, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
        data={"preview": "true"},
    )
    assert prev.status_code == 200
    assert prev.json()["txCount"] == 1
    assert prev.json()["preview"] is True

    imp = client.post(
        "/api/portfolio/import-b3",
        files={"file": ("neg.xlsx", xlsx_bytes, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
        data={"preview": "false"},
    )
    assert imp.status_code == 200
    assert imp.json()["txCount"] == 1

    # Dashboard check
    dash = client.get("/api/portfolio/dashboard")
    assert dash.status_code == 200
    dj = dash.json()
    assert dj["kpis"]["assetsCount"] == 2
    assert dj["kpis"]["dividendsTotal"] == 250.0
    assert len(dj["allocationByClass"]) == 2
    assert "groupTwr" in dj
    assert "profitability" in dj
    assert "benchmarks" in dj["profitability"] and "all" in dj["profitability"]["byGroup"]
    assert all("twrPct" in h for h in dj["holdings"])

    # Targets & rebalance
    tgt = client.post("/api/portfolio/targets", json={"byClass": {"acao": 60, "fii": 40, "renda_fixa": 0, "etf": 0, "bdr": 0, "cripto": 0}})
    assert tgt.status_code == 200
    reb = client.post("/api/portfolio/rebalance", json={"contribution": 2000})
    assert reb.status_code == 200
    assert reb.json()["projectedTotal"] > dj["kpis"]["totalValue"]

    # CSV export
    csv_resp = client.get("/api/portfolio/export.csv")
    assert csv_resp.status_code == 200
    assert "PETR4" in csv_resp.text

    # Delete dividend & tx
    assert client.delete(f"/api/portfolio/dividends/{div_id}").status_code == 200
    assert client.delete(f"/api/portfolio/transactions/{tx_id}").status_code == 200

    # Password lock returns HTTP 423
    pw = client.post("/api/portfolio/vault/password", json={"currentPassword": "", "newPassword": "MinhaSenhaSegura!"})
    assert pw.status_code == 200
    assert client.post("/api/portfolio/vault/lock").status_code == 200

    locked = client.get("/api/portfolio/dashboard")
    assert locked.status_code == 423

    # Unlock works
    bad = client.post("/api/portfolio/vault/unlock", json={"password": "errada"})
    assert bad.status_code == 401
    good = client.post("/api/portfolio/vault/unlock", json={"password": "MinhaSenhaSegura!"})
    assert good.status_code == 200
    assert client.get("/api/portfolio/dashboard").status_code == 200


def _corrupt_xlsx_dimension_to_a1(xlsx_bytes: bytes) -> bytes:
    """Simulates B3 official exports where worksheet <dimension ref='A1:A1'/> is broken."""
    src = zipfile.ZipFile(io.BytesIO(xlsx_bytes), "r")
    dst_buf = io.BytesIO()
    with zipfile.ZipFile(dst_buf, "w", zipfile.ZIP_DEFLATED) as dst:
        for item in src.infolist():
            data = src.read(item.filename)
            if item.filename == "xl/worksheets/sheet1.xml":
                xml = data.decode("utf-8")
                xml = re.sub(r'<dimension\s+ref="[^"]*"\s*/>', '<dimension ref="A1:A1"/>', xml)
                data = xml.encode("utf-8")
            dst.writestr(item, data)
    src.close()
    return dst_buf.getvalue()


def test_b3_importer_corrupted_dimension_a1_negociacao_and_movimentacao() -> None:
    neg_raw = _make_xlsx_bytes(
        ["Data do Negócio", "Tipo de Movimentação", "Mercado", "Prazo/Vencimento", "Instituição", "Código de Negociação", "Quantidade", "Preço", "Valor"],
        [
            ["30/11/2026", "Compra", "Mercado à Vista", "-", "INTER DTVM", "ABTC11", 10, 103.54, 1035.40],
            ["23/11/2026", "Compra", "Renda Fixa", "-", "INTER DTVM", "GPOS11", 2, 25.29, 50.58],
            ["14/12/2026", "Compra", "Mercado Fracionário", "-", "INTER DTVM", "PSSA3F", 8, 41.27, 330.16],
        ],
    )
    neg_corrupt = _corrupt_xlsx_dimension_to_a1(neg_raw)
    res_neg = parse_b3_file(neg_corrupt, "negociacao.xlsx", stock_tickers={"PSSA3"})
    assert res_neg["formatDetected"] == "b3_negociacao"
    assert len(res_neg["transactions"]) == 3
    cls_map = {t["ticker"]: t["assetClass"] for t in res_neg["transactions"]}
    assert cls_map == {"ABTC11": "etf", "GPOS11": "etf", "PSSA3": "acao"}

    mov_raw = _make_xlsx_bytes(
        ["Entrada/Saída", "Data", "Movimentação", "Produto", "Instituição", "Quantidade", "Preço unitário", "Valor da Operação"],
        [
            ["Credito", "16/12/2026", "Transferência - Liquidação", "PSSA3 - PORTO SEGURO S/A", "INTER DTVM", 8, 41.27, 330.16],
            ["Credito", "21/12/2026", "Dividendo", "PETR4 - PETROBRAS", "INTER DTVM", 154, 0.472, 72.62],
            ["Credito", "21/12/2026", "Juros Sobre Capital Próprio", "PETR4 - PETROBRAS", "INTER DTVM", 154, 0.203, 25.73],
            ["Credito", "14/12/2026", "Rendimento", "MXRF11 - MAXI RENDA FII", "INTER DTVM", 305, 0.095, 28.97],
            ["Credito", "14/07/2026", "Restituição de Capital", "VIVT3 - TELEFONICA BRASIL", "INTER DTVM", 9, 1.252, 11.26],
            ["Credito", "04/11/2026", "Compra", "Tesouro IPCA+ 2032", "INTER DTVM", 0.26, 3062.14, 796.16],
            ["Credito", "02/09/2022", "Compra", "Tesouro Prefixado 2025", "ITAU CV", 6.5, 770.27, 5006.76],
            ["Debito", "02/01/2025", "Resgate", "Tesouro Prefixado 2025", "ITAU CV", 6.5, 1000.00, 6500.00],
            ["Credito", "29/12/2025", "Bonificação em Ativos", "ITUB4 - ITAU UNIBANCO", "INTER DTVM", 0.99, "-", "-"],
            ["Debito", "03/02/2026", "Fração em Ativos", "ITUB4 - ITAU UNIBANCO", "INTER DTVM", 0.99, "-", "-"],
            ["Credito", "16/12/2026", "Incorporação", "HGLG11 - PATRIA LOG FII", "INTER DTVM", 5.12, "-", "-"],
            ["Debito", "21/12/2026", "Fração em Ativos", "HGLG11 - PATRIA LOG FII", "INTER DTVM", 0.12, "-", "-"],
        ],
    )
    mov_corrupt = _corrupt_xlsx_dimension_to_a1(mov_raw)
    res_mov = parse_b3_file(mov_corrupt, "movimentacao.xlsx", fii_tickers={"MXRF11", "HGLG11"}, stock_tickers={"PSSA3", "PETR4", "VIVT3", "ITUB4"})
    assert res_mov["formatDetected"] == "b3_movimentacao"
    assert len(res_mov["dividends"]) == 4
    assert {d["type"] for d in res_mov["dividends"]} == {"dividendo", "jcp", "rendimento", "restituicao"}

    # Check Tesouro Direto fields inferred & Resgate mapped to venda
    rf_txs = [t for t in res_mov["transactions"] if t["assetClass"] == "renda_fixa"]
    assert len(rf_txs) == 3
    ipca_tx = next(t for t in rf_txs if "IPCA+" in t["ticker"])
    assert ipca_tx["indexer"] == "IPCA"
    assert ipca_tx["maturityDate"] == "2032-05-15"
    resgate_tx = next(t for t in rf_txs if t["operation"] == "venda")
    assert resgate_tx["ticker"] == "TESOURO PREFIXADO 2025"

    # Check corporate event balances via ledger (ITUB4=0, HGLG11=5, Prefixado 2025 closed)
    holdings = compute_holdings_from_ledger(
        res_mov["transactions"],
        res_mov["dividends"],
        {},
        {"selic": 13.75, "cdi": 13.65, "ipca12m": 4.5},
    )
    qty_by_tk = {h["ticker"]: h["quantity"] for h in holdings}
    assert qty_by_tk.get("HGLG11") == pytest.approx(5.0)
    assert "ITUB4" not in qty_by_tk
    assert "TESOURO PREFIXADO 2025" not in qty_by_tk
    assert "TESOURO IPCA+ 2032" in qty_by_tk


def test_b3_same_day_identical_fills_and_reupload_dedup() -> None:
    raw = _make_xlsx_bytes(
        ["Data do Negócio", "Tipo de Movimentação", "Instituição", "Código de Negociação", "Quantidade", "Preço", "Valor"],
        [
            ["10/10/2026", "Compra", "XP", "PETR4F", 10, 35.00, 350.00],
            ["10/10/2026", "Compra", "XP", "PETR4F", 10, 35.00, 350.00],
        ],
    )
    first = parse_b3_file(raw, "neg.xlsx", stock_tickers={"PETR4"})
    assert len(first["transactions"]) == 2
    assert first["duplicatesSkipped"] == 0

    hashes = {t["importHash"] for t in first["transactions"]}
    second = parse_b3_file(raw, "neg.xlsx", existing_tx_hashes=hashes, stock_tickers={"PETR4"})
    assert len(second["transactions"]) == 0
    assert second["duplicatesSkipped"] == 2


def test_b3_combined_negociacao_then_movimentacao_auto_skips_liquidacao(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(app_mod, "ROOT_DIR", tmp_path)
    monkeypatch.setattr(app_mod, "CACHE_PATH", tmp_path / "data" / "stocks_cache.json")
    monkeypatch.setattr(app_mod, "get_fii_catalog", AsyncMock(return_value={"MXRF11": {"ticker": "MXRF11", "name": "Maxi Renda", "price": 9.5}}))
    monkeypatch.setattr(app_mod, "get_brapi_multi_catalog", AsyncMock(return_value={"ABTC11": {"ticker": "ABTC11", "name": "BTG Bitcoin ETF", "assetClass": "etf"}}))

    client = TestClient(app_mod.app)
    r_reg = client.post(
        "/api/auth/register",
        json={"name": "Teste", "email": "b3@teste.com", "password": "Password123"},
    )
    assert r_reg.status_code == 200
    neg_bytes = _corrupt_xlsx_dimension_to_a1(
        _make_xlsx_bytes(
            ["Data do Negócio", "Tipo de Movimentação", "Instituição", "Código de Negociação", "Quantidade", "Preço", "Valor"],
            [
                ["02/12/2026", "Compra", "INTER", "PSSA3F", 10, 40.0, 400.0],
                ["30/11/2026", "Compra", "INTER", "ABTC11", 5, 100.0, 500.0],
            ],
        )
    )
    r1 = client.post(
        "/api/portfolio/import-b3",
        files={"file": ("neg.xlsx", neg_bytes, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
        data={"preview": "false"},
    )
    assert r1.status_code == 200
    assert r1.json()["formatDetected"] == "b3_negociacao"
    assert r1.json()["txCount"] == 2

    mov_bytes = _corrupt_xlsx_dimension_to_a1(
        _make_xlsx_bytes(
            ["Entrada/Saída", "Data", "Movimentação", "Produto", "Instituição", "Quantidade", "Preço unitário", "Valor da Operação"],
            [
                ["Credito", "04/12/2026", "Transferência - Liquidação", "PSSA3 - PORTO SEGURO", "INTER", 10, 40.0, 400.0],
                ["Credito", "14/12/2026", "Rendimento", "MXRF11 - MAXI RENDA FII", "INTER", 100, 0.10, 10.0],
                ["Credito", "04/11/2026", "Compra", "Tesouro IPCA+ 2032", "INTER", 0.5, 3000.0, 1500.0],
            ],
        )
    )
    r2 = client.post(
        "/api/portfolio/import-b3",
        files={"file": ("mov.xlsx", mov_bytes, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
        data={"preview": "false"},
    )
    assert r2.status_code == 200
    j2 = r2.json()
    assert j2["formatDetected"] == "b3_movimentacao"
    assert j2["liquidacaoSkipped"] == 1
    assert j2["txCount"] == 1  # Only Tesouro Direto kept!
    assert j2["divCount"] == 1
    assert any("Transferência - Liquidação" in w for w in j2["warnings"])


def test_tesouro_direto_market_pu_qty_avg_price_and_fifo_redemption() -> None:
    from backend.portfolio_engine import _lookup_tesouro_bond, _normalize_tesouro_key

    td_catalog = {
        _normalize_tesouro_key("Tesouro IPCA+ 2035"): {
            "name": "Tesouro IPCA+ 2035",
            "tipo": "Tesouro IPCA+",
            "maturityDate": "2035-05-15",
            "maturityLabel": "15/05/2035",
            "baseDate": "21/12/2026",
            "puCompra": 2610.00,
            "puVenda": 2606.07,
            "taxaVenda": 7.59,
        },
        _normalize_tesouro_key("Tesouro Renda+ Aposentadoria Extra 2030"): {
            "name": "Tesouro Renda+ Aposentadoria Extra 2049",
            "tipo": "Tesouro Renda+ Aposentadoria Extra",
            "maturityDate": "2049-12-15",
            "maturityLabel": "15/12/2049",
            "baseDate": "21/12/2026",
            "puCompra": 2070.00,
            "puVenda": 2069.81,
            "taxaVenda": 7.39,
        },
        _normalize_tesouro_key("Tesouro Educa+ 2026"): {
            "name": "Tesouro Educa+ 2030",
            "tipo": "Tesouro Educa+",
            "maturityDate": "2030-12-15",
            "maturityLabel": "15/12/2030",
            "baseDate": "21/12/2026",
            "puCompra": 3360.00,
            "puVenda": 3358.39,
            "taxaVenda": 7.03,
        },
    }

    assert _lookup_tesouro_bond(td_catalog, "TESOURO IPCA+ 2035") is not None
    assert _lookup_tesouro_bond(td_catalog, "Tesouro Renda+ Aposentadoria Extra 2030") is not None
    assert _lookup_tesouro_bond(td_catalog, "Tesouro Educa+ 2026") is not None

    txs = [
        {"id": "1", "date": "2022-09-01", "operation": "compra", "assetClass": "renda_fixa", "ticker": "TESOURO IPCA+ 2035", "name": "Tesouro IPCA+ 2035", "quantity": 2.62, "unitPrice": 1924.04},
        {"id": "2", "date": "2022-09-05", "operation": "compra", "assetClass": "renda_fixa", "ticker": "TESOURO IPCA+ 2035", "name": "Tesouro IPCA+ 2035", "quantity": 2.56, "unitPrice": 1951.88},
        {"id": "3", "date": "2022-09-06", "operation": "compra", "assetClass": "renda_fixa", "ticker": "TESOURO IPCA+ 2035", "name": "Tesouro IPCA+ 2035", "quantity": 2.56, "unitPrice": 1954.44},
        {"id": "4", "date": "2022-09-08", "operation": "compra", "assetClass": "renda_fixa", "ticker": "TESOURO IPCA+ 2035", "name": "Tesouro IPCA+ 2035", "quantity": 2.58, "unitPrice": 1938.18},
        {"id": "5", "date": "2022-09-09", "operation": "compra", "assetClass": "renda_fixa", "ticker": "TESOURO IPCA+ 2035", "name": "Tesouro IPCA+ 2035", "quantity": 2.57, "unitPrice": 1945.37},
        # Fully redeemed Tesouro Prefixado 2025
        {"id": "6", "date": "2022-09-02", "operation": "compra", "assetClass": "renda_fixa", "ticker": "TESOURO PREFIXADO 2025", "name": "Tesouro Prefixado 2025", "quantity": 6.5, "unitPrice": 770.27},
        {"id": "7", "date": "2025-01-02", "operation": "venda", "assetClass": "renda_fixa", "ticker": "TESOURO PREFIXADO 2025", "name": "Tesouro Prefixado 2025", "quantity": 6.5, "unitPrice": 1000.00},
    ]

    holdings = compute_holdings_from_ledger(
        txs,
        [],
        {},
        {"selic": 13.75, "cdi": 13.65, "ipca12m": 4.82},
        as_of=date(2026, 12, 22),
        tesouro_catalog=td_catalog,
    )
    assert len(holdings) == 1
    h = holdings[0]
    assert h["ticker"] == "TESOURO IPCA+ 2035"
    assert h["quantity"] == pytest.approx(12.89)
    assert h["invested"] == pytest.approx(25041.27, abs=0.05)
    assert h["avgPrice"] == pytest.approx(1942.69, abs=0.05)
    assert h["currentPrice"] == pytest.approx(2606.07)
    assert h["currentValue"] == pytest.approx(33592.24, abs=0.05)
    assert h["capitalGain"] == pytest.approx(8550.97, abs=0.10)
    assert h["estimatedIr"] == pytest.approx((33592.24 - 25041.27) * 0.15, abs=0.20)
    assert h["netValue"] == pytest.approx(32309.59, abs=0.20)
    assert h["marketSource"] == "tesouro_direto"
    assert h["maturityDate"] == "15/05/2035"
    assert h["marketBaseDate"] == "21/12/2026"

    # Partial FIFO redemption test by quantity (sell 2.89 of 12.89 -> 10.00 left)
    txs_partial = list(txs[:5]) + [
        {"id": "8", "date": "2026-12-01", "operation": "venda", "assetClass": "renda_fixa", "ticker": "TESOURO IPCA+ 2035", "name": "Tesouro IPCA+ 2035", "quantity": 2.89, "unitPrice": 2600.00}
    ]
    fi_part = compute_fixed_income_position(
        txs_partial,
        {"selic": 13.75, "cdi": 13.65, "ipca12m": 4.82},
        as_of=date(2026, 12, 22),
        market_pu=2606.07,
        market_rate=7.59,
        market_base_date="21/12/2026",
    )
    assert fi_part["quantity"] == pytest.approx(10.00)
    assert fi_part["currentValue"] == pytest.approx(26060.70, abs=0.05)
    assert fi_part["realizedGain"] > 1800.0


def test_twr_invariance_to_contributions_withdrawals_and_dividends() -> None:
    from backend.portfolio_engine import compute_asset_twr, compute_group_twr

    # 1) Massive contribution invariance: buy 10 @ 100 -> rises to 110 (+10%) -> add 900 @ 110 -> ends @ 110
    txs_contrib = [
        {"id": "1", "date": "2026-01-01", "operation": "compra", "quantity": 10, "unitPrice": 100.0},
        {"id": "2", "date": "2026-06-01", "operation": "compra", "quantity": 900, "unitPrice": 110.0},
    ]
    twr_contrib = compute_asset_twr(txs_contrib, [], {}, current_price=110.0, as_of=date(2026, 12, 22))
    assert twr_contrib == pytest.approx(10.0, abs=0.05)

    # 2) Dividend inclusion: buy 100 @ 10 -> receive R$ 100 div with price @ 10 -> ends @ 10
    txs_div = [
        {"id": "1", "date": "2026-01-01", "operation": "compra", "quantity": 100, "unitPrice": 10.0},
    ]
    divs = [{"id": "d1", "payDate": "2026-06-01", "netValue": 100.0}]
    twr_div = compute_asset_twr(txs_div, divs, {"2026-06-01": 10.0}, current_price=10.0, as_of=date(2026, 12, 22))
    assert twr_div == pytest.approx(10.0, abs=0.05)

    # 3) Partial withdrawal (sale) invariance: buy 100 @ 10 -> rises to 12 (+20%) -> sell 80 @ 12 -> rises to 15 (+25%) => 1.2 * 1.25 - 1 = 50%
    txs_sell = [
        {"id": "1", "date": "2026-01-01", "operation": "compra", "quantity": 100, "unitPrice": 10.0},
        {"id": "2", "date": "2026-06-01", "operation": "venda", "quantity": 80, "unitPrice": 12.0},
    ]
    twr_sell = compute_asset_twr(txs_sell, [], {"2026-06-01": 12.0}, current_price=15.0, as_of=date(2026, 12, 22))
    assert twr_sell == pytest.approx(50.0, abs=0.05)

    # 4) Group TWR for Tesouro Direto with redeemed bond (no double counting)
    td_txs = [
        {"id": "1", "date": "2022-09-01", "operation": "compra", "assetClass": "renda_fixa", "ticker": "TESOURO IPCA+ 2035", "quantity": 10.0, "unitPrice": 1942.69},
        {"id": "2", "date": "2022-09-02", "operation": "compra", "assetClass": "renda_fixa", "ticker": "TESOURO PREFIXADO 2025", "quantity": 6.5, "unitPrice": 770.27},
        {"id": "3", "date": "2025-01-02", "operation": "venda", "assetClass": "renda_fixa", "ticker": "TESOURO PREFIXADO 2025", "quantity": 6.5, "unitPrice": 1000.00},
    ]
    # Phase 1 (2022-09 -> 2025-01): blended ~+19.7% (Prefixado +29.8% boosted portfolio); Phase 2 (2025-01 -> 2026-12): IPCA+ ~+14.5% => 1.197 * 1.145 - 1 ≈ 37.09%
    grp_twr = compute_group_twr(td_txs, [], {}, {"TESOURO IPCA+ 2035": 2606.07}, as_of=date(2026, 12, 22))
    assert 35.0 <= grp_twr <= 39.0


def test_holdings_valuation_dcf_and_projective_target() -> None:
    txs = [
        {"id": "1", "date": "2026-01-10", "operation": "compra", "assetClass": "acao", "ticker": "PETR4", "quantity": 100, "unitPrice": 35.0},
    ]
    stocks_by_tk = {
        "PETR4": {
            "ticker": "PETR4",
            "companyName": "Petrobras",
            "segmentoLabel": "Petrolífera/Biocomb.",
            "price": 40.0,
            "dy": 11.5,
            "pl": 3.8,
            "lpa": 10.0,
            "vpa": 32.0,
            "dpa12m": 4.6,
            "fclPerShare": 8.0,
            "numeroPapeis": 10_000_000_000,
        }
    }
    quotes = {"PETR4": {"price": 40.0, "name": "Petrobras", "sector": "Petrolífera/Biocomb.", "dy": 11.5}}

    # Default projective: DY 9%, Payout 80%, Growth 0%, Profit = shares * lpa => DPA = 8.0 => target = 8.0 / 0.09 = 88.89
    h_def = compute_holdings_from_ledger(txs, [], quotes, {"selic": 13.75}, stocks_by_ticker=stocks_by_tk)
    val_def = h_def[0]["valuation"]
    assert val_def["dcfPrice"] is not None and val_def["dcfUpside"] is not None
    assert val_def["projectivePrice"] == pytest.approx(88.89, abs=0.05)
    assert val_def["projectiveMargin"] == pytest.approx(((88.89 - 40.0) / 40.0) * 100.0, abs=0.1)
    assert val_def["projectiveSaved"] is False

    # Saved custom projection: DY 10%, Payout 50%, Growth 10%, Lucro 100B => DPA = 5.5 => target = 55.00
    saved = {"PETR4": {"dyTarget": 10.0, "payout": 50.0, "growth": 10.0, "lucroProj": 100_000_000_000}}
    h_sav = compute_holdings_from_ledger(
        txs, [], quotes, {"selic": 13.75}, stocks_by_ticker=stocks_by_tk, saved_projections=saved
    )
    val_sav = h_sav[0]["valuation"]
    assert val_sav["projectivePrice"] == pytest.approx(55.00, abs=0.05)
    assert val_sav["projectiveMargin"] == pytest.approx(37.50, abs=0.1)
    assert val_sav["projectiveSaved"] is True

    # FII exposes pvp from quotes_map
    fii_txs = [{"id": "f1", "date": "2026-01-10", "operation": "compra", "assetClass": "fii", "ticker": "KNCR11", "quantity": 10, "unitPrice": 100.0}]
    fii_quotes = {"KNCR11": {"price": 102.3, "name": "Kinea Rendimentos", "sector": "FII - Multicategoria", "dy": 13.12, "pvp": 0.98}}
    h_fii = compute_holdings_from_ledger(fii_txs, [], fii_quotes, {"selic": 13.75})
    assert h_fii[0]["pvp"] == pytest.approx(0.98)
    assert h_fii[0]["dy"] == pytest.approx(13.12)


def test_parse_small_decimals_and_thousands() -> None:
    from backend.valuation import parse_pt_number

    assert parse_pt_number("0.001") == pytest.approx(0.001, rel=1e-9)
    assert parse_pt_number("0.00000001") == pytest.approx(1e-8, rel=1e-9)
    assert parse_pt_number("0,00000001") == pytest.approx(1e-8, rel=1e-9)
    assert parse_pt_number("0,0005") == pytest.approx(0.0005, rel=1e-9)
    assert parse_pt_number("1.000") == 1000.0
    assert parse_pt_number("1.941.400.000") == 1941400000.0
    assert parse_pt_number("1.234,56") == pytest.approx(1234.56)


def test_crypto_lookup_and_tiny_btc_quantities(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import asyncio
    import backend.portfolio_engine as pe_mod
    from backend.portfolio_engine import export_portfolio_csv, search_assets

    fake_quotes = {
        "BTC": {
            "ticker": "BTC",
            "name": "Bitcoin",
            "price": 270000.0,
            "sector": "Criptomoedas",
            "dy": None,
            "pvp": None,
            "logo": "",
            "source": "binance_brl",
        },
        "ETH": {
            "ticker": "ETH",
            "name": "Ethereum",
            "price": 9000.0,
            "sector": "Criptomoedas",
            "dy": None,
            "pvp": None,
            "logo": "",
            "source": "binance_brl",
        },
    }
    monkeypatch.setattr(pe_mod, "get_crypto_quotes_brl", AsyncMock(return_value=fake_quotes))
    monkeypatch.setattr(pe_mod, "get_fii_catalog", AsyncMock(return_value={}))
    monkeypatch.setattr(pe_mod, "get_brapi_multi_catalog", AsyncMock(return_value={}))
    monkeypatch.setattr(pe_mod, "get_tesouro_direto_catalog", AsyncMock(return_value={}))

    # 1) Lookup by query "BTC" and by empty query + asset_class="cripto"
    res_q = asyncio.run(search_assets(tmp_path, "BTC"))
    assert len(res_q) >= 1
    assert res_q[0]["ticker"] == "BTC"
    assert res_q[0]["name"] == "Bitcoin"
    assert res_q[0]["assetClass"] == "cripto"
    assert res_q[0]["price"] == 270000.0

    res_list = asyncio.run(search_assets(tmp_path, "", asset_class="cripto"))
    assert res_list[0]["ticker"] == "BTC"
    assert any(it["ticker"] == "ETH" for it in res_list)

    # 2) FastAPI POST without broker & tiny satoshi quantity + PUT preserving old broker
    monkeypatch.setattr(app_mod, "ROOT_DIR", tmp_path)
    monkeypatch.setattr(app_mod, "CACHE_PATH", tmp_path / "data" / "stocks_cache.json")
    client = TestClient(app_mod.app)
    r_reg = client.post(
        "/api/auth/register",
        json={"name": "Teste", "email": "crypto@teste.com", "password": "Password123"},
    )
    assert r_reg.status_code == 200

    r_add = client.post(
        "/api/portfolio/transactions",
        json={
            "assetClass": "cripto",
            "operation": "compra",
            "ticker": "BTC",
            "name": "Bitcoin",
            "date": "2026-01-15",
            "quantity": "0,00000050",
            "unitPrice": "250000,00",
            "fees": "0,00",
            "sector": "Criptomoedas",
        },
    )
    assert r_add.status_code == 200
    tx1 = r_add.json()["transaction"]
    assert tx1["quantity"] == pytest.approx(0.0000005, rel=1e-9)
    assert tx1["broker"] == ""

    r_add2 = client.post(
        "/api/portfolio/transactions",
        json={
            "assetClass": "cripto",
            "operation": "compra",
            "ticker": "BTC",
            "name": "Bitcoin",
            "date": "2026-02-15",
            "quantity": "0.00001234",
            "unitPrice": "260000,00",
            "fees": "0,00",
            "broker": "CorretoraX",
        },
    )
    assert r_add2.status_code == 200
    tx2_id = r_add2.json()["transaction"]["id"]

    # PUT without broker preserves existing broker & keeps precision
    r_upd = client.put(
        f"/api/portfolio/transactions/{tx2_id}",
        json={"quantity": "0.00001234", "unitPrice": "255000,00"},
    )
    assert r_upd.status_code == 200
    tx2_upd = r_upd.json()["transaction"]
    assert tx2_upd["quantity"] == pytest.approx(0.00001234, rel=1e-9)
    assert tx2_upd["broker"] == "CorretoraX"

    # Invalid quantity on PUT returns 400
    r_bad = client.put(f"/api/portfolio/transactions/{tx2_id}", json={"quantity": "0"})
    assert r_bad.status_code == 400

    # 3) Holdings & TWR MUST NOT drop tiny BTC quantities (<= 1e-6)
    tiny_txs = [
        {"id": "b1", "date": "2026-01-10", "operation": "compra", "assetClass": "cripto", "ticker": "BTC", "name": "Bitcoin", "quantity": 0.00000050, "unitPrice": 200000.0},
    ]
    h_tiny = compute_holdings_from_ledger(tiny_txs, [], {"BTC": fake_quotes["BTC"]}, {"selic": 13.75}, as_of=date(2026, 12, 22))
    assert len(h_tiny) == 1
    assert h_tiny[0]["quantity"] == pytest.approx(0.0000005, rel=1e-9)
    assert h_tiny[0]["currentValue"] == pytest.approx(0.135, abs=0.01)
    assert h_tiny[0]["twrPct"] == pytest.approx(35.0, abs=0.1)

    # 4) CSV export must NOT emit scientific notation like 5e-07
    csv_text = export_portfolio_csv(h_tiny).decode("utf-8-sig")
    assert "0,0000005" in csv_text
    assert "e-07" not in csv_text.lower()


def test_dashboard_twr_sparklines_evolution_and_allocations() -> None:
    from backend.portfolio_engine import (
        GROUP_COLORS,
        _build_evolution_by_group,
        _fallback_fii_classification,
        compute_portfolio_twr_series,
    )

    # Distinct colors between Stocks and Fixed Income / Tesouro Direto
    assert GROUP_COLORS["acao"] != GROUP_COLORS["tesouro_direto"]
    assert GROUP_COLORS["acao"] != GROUP_COLORS["renda_fixa"]
    assert GROUP_COLORS["tesouro_direto"] != GROUP_COLORS["renda_fixa"]

    # FII fallback classification
    assert _fallback_fii_classification("XPLG11", "FII - Logística") == {
        "fiiType": "Fundo de Tijolo",
        "fiiSegment": "Logístico / Indústria / Galpões",
    }
    assert _fallback_fii_classification("XPML11", "FII - Shoppings")["fiiSegment"] == "Shoppings / Varejo"
    assert _fallback_fii_classification("MXRF11", "FII - Títulos e Val. Mob.")["fiiType"] == "Fundo de Papel"

    # TWR series (total + 12m + sparklines)
    txs = [
        {"id": "1", "date": "2025-06-01", "operation": "compra", "assetClass": "acao", "ticker": "PETR4", "quantity": 10, "unitPrice": 30.0},
        {"id": "2", "date": "2026-01-10", "operation": "compra", "assetClass": "fii", "ticker": "XPLG11", "quantity": 10, "unitPrice": 100.0},
    ]
    divs = [{"id": "d1", "payDate": "2026-06-10", "ticker": "PETR4", "assetClass": "acao", "netValue": 30.0}]
    hist = {
        "PETR4": {"2025-11-30": 32.0, "2025-12-31": 33.0, "2026-06-10": 36.0, "2026-12-22": 40.0},
        "XPLG11": {"2026-06-10": 102.0, "2026-12-22": 105.0},
    }
    res_twr = compute_portfolio_twr_series(txs, divs, hist, {"PETR4": 40.0, "XPLG11": 105.0}, as_of=date(2026, 12, 22))
    assert res_twr["twrTotalPct"] > res_twr["twr12mPct"] > 0
    assert len(res_twr["sparkTotal"]) >= 2
    assert len(res_twr["spark12m"]) >= 2

    # Evolution by group pins last bar to exact live holdings
    holdings = [
        {"ticker": "PETR4", "assetClass": "acao", "invested": 300.0, "currentValue": 400.0, "currentPrice": 40.0},
        {"ticker": "XPLG11", "assetClass": "fii", "invested": 1000.0, "currentValue": 1050.0, "currentPrice": 105.0},
    ]
    evo = _build_evolution_by_group(txs, holdings, hist, as_of=date(2026, 12, 22))
    assert "all" in evo and "acao" in evo and "fii" in evo
    assert len(evo["all"]) >= 12
    assert evo["all"][-1]["invested"] == pytest.approx(1300.0)
    assert evo["all"][-1]["equity"] == pytest.approx(1450.0)
    assert evo["all"][-1]["capitalGain"] == pytest.approx(150.0)
    assert evo["acao"][-1]["equity"] == pytest.approx(400.0)
    assert evo["fii"][-1]["equity"] == pytest.approx(1050.0)

    # Monthly dividends full history supports multi-year period filtering
    from backend.portfolio_engine import _build_monthly_dividends_all
    multi_divs = [
        {"payDate": "2024-03-10", "assetClass": "acao", "netValue": 50.0},
        {"payDate": "2026-12-05", "assetClass": "fii", "netValue": 80.0},
        {"payDate": "2026-12-10", "assetClass": "acao", "netValue": 20.0},
    ]
    m_all = _build_monthly_dividends_all(multi_divs, as_of=date(2026, 12, 22))
    assert len(m_all) > 24
    assert m_all[0]["month"] == "2024-03" and m_all[0]["acao"] == 50.0
    assert m_all[-1]["month"] == "2026-12" and m_all[-1]["total"] == 100.0
    assert m_all[-1]["fii"] == 80.0 and m_all[-1]["acao"] == 20.0


def test_upcoming_dividends_eligibility_jcp_ir_and_summary() -> None:
    from backend.portfolio_engine import compute_upcoming_dividends

    today = date(2026, 12, 22)
    holdings = [
        {"ticker": "PETR4", "name": "Petrobras", "assetClass": "acao", "quantity": 100.0},
        {"ticker": "TAEE4", "name": "Taesa", "assetClass": "acao", "quantity": 50.0},
        {"ticker": "XPML11", "name": "XP Malls", "assetClass": "fii", "quantity": 10.0},
    ]
    txs = [
        # Held 60 PETR4 on 2026-12-07 (bought 40 more AFTER 2026-12-07)
        {"id": "1", "date": "2026-01-10", "operation": "compra", "assetClass": "acao", "ticker": "PETR4", "quantity": 60.0, "unitPrice": 35.0},
        {"id": "2", "date": "2026-12-10", "operation": "compra", "assetClass": "acao", "ticker": "PETR4", "quantity": 40.0, "unitPrice": 40.0},
        # Bought TAEE4 only AFTER 2026-11-16 data-com -> NOT eligible for that payout
        {"id": "3", "date": "2026-12-01", "operation": "compra", "assetClass": "acao", "ticker": "TAEE4", "quantity": 50.0, "unitPrice": 12.0},
        # Held XPML11 on 2026-12-16 data-com -> eligible
        {"id": "4", "date": "2026-10-01", "operation": "compra", "assetClass": "fii", "ticker": "XPML11", "quantity": 10.0, "unitPrice": 90.0},
    ]
    existing_divs = [
        # Already recorded payout for today should be filtered out
        {"payDate": "2026-12-22", "ticker": "PETR4", "assetClass": "acao", "netValue": 50.0},
    ]
    catalog = {
        "PETR4": [
            # Past-due / already recorded today -> ignored
            {"type": "dividendo", "dataCom": "2026-12-01", "payDate": "2026-12-22", "unitValue": 0.50, "source": "investidor10"},
            # Guaranteed post-Data-Com (eligible for 60 shares only, NOT 100!)
            {"type": "dividendo", "dataCom": "2026-12-07", "payDate": "2026-12-23", "unitValue": 1.00, "source": "investidor10"},
            # Future Data-Com JCP (uses current 100 shares, 17.5% IR discount)
            {"type": "jcp", "dataCom": "2026-12-28", "payDate": "2027-03-22", "unitValue": 1.00, "source": "investidor10"},
            # Duplicate entry should be deduped
            {"type": "jcp", "dataCom": "2026-12-28", "payDate": "2027-03-22", "unitValue": 1.00, "source": "statusinvest"},
            # Provisioned (payDate=None) should sort LAST
            {"type": "dividendo", "dataCom": "2026-12-30", "payDate": None, "unitValue": 0.20, "source": "investidor10"},
        ],
        "TAEE4": [
            # Bought after Data-Com -> excluded
            {"type": "dividendo", "dataCom": "2026-11-16", "payDate": "2027-01-27", "unitValue": 0.35, "source": "investidor10"},
        ],
        "XPML11": [
            # Guaranteed FII rendimento (tax-exempt, 10 cotas * 0.80 = 8.00)
            {"type": "rendimento", "dataCom": "2026-12-16", "payDate": "2026-12-23", "unitValue": 0.80, "source": "investidor10"},
        ],
    }

    res = compute_upcoming_dividends(holdings, txs, existing_divs, catalog, as_of=today)
    items = res["items"]
    s = res["summary"]

    # Expected 4 items (TAEE4 excluded, duplicate deduped, today's paid filtered out)
    assert len(items) == 4
    assert [it["ticker"] for it in items] == ["PETR4", "XPML11", "PETR4", "PETR4"]
    assert items[0]["quantity"] == 60.0 and items[0]["netTotal"] == pytest.approx(60.0) and items[0]["status"] == "garantido"
    assert items[1]["quantity"] == 10.0 and items[1]["netTotal"] == pytest.approx(8.0) and items[1]["status"] == "garantido"
    assert items[2]["type"] == "jcp" and items[2]["quantity"] == 100.0 and items[2]["grossTotal"] == pytest.approx(100.0) and items[2]["netTotal"] == pytest.approx(82.5) and items[2]["status"] == "a_vencer"
    assert items[3]["payDate"] is None and items[3]["netTotal"] == pytest.approx(20.0) and items[3]["status"] == "a_vencer"

    assert s["count"] == 4
    assert s["guaranteedNet"] == pytest.approx(68.0)
    assert s["next30dNet"] == pytest.approx(68.0)
    assert s["totalNet"] == pytest.approx(170.5)
    assert s["nextPayDate"] == "2026-12-23"
    assert s["nextPayTickers"] == ["PETR4", "XPML11"]


def test_dividend_sync_dedup_against_b3_and_removes_legacy_yahoo(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import asyncio
    import backend.portfolio_engine as pe_mod
    from backend.portfolio_engine import sync_portfolio_dividends_from_yahoo

    today = date(2026, 12, 23)
    vault = {
        "transactions": [
            {"id": "t1", "date": "2026-01-10", "operation": "compra", "assetClass": "acao", "ticker": "PETR4", "quantity": 100.0, "unitPrice": 35.0},
            {"id": "t2", "date": "2026-01-10", "operation": "compra", "assetClass": "fii", "ticker": "MXRF11", "quantity": 100.0, "unitPrice": 10.0},
        ],
        "dividends": [
            # Legacy broken Yahoo row -> must be purged
            {"id": "y1", "payDate": "2026-12-01", "ticker": "MXRF11", "assetClass": "fii", "type": "rendimento", "quantity": 100.0, "unitValue": 0.095, "netValue": 9.5, "source": "yahoo_sync"},
            # Official B3 rows (should NEVER be duplicated even with +/- 2 day offset or JCP rounding)
            {"id": "b1", "payDate": "2026-12-14", "ticker": "MXRF11", "assetClass": "fii", "type": "rendimento", "quantity": 100.0, "unitValue": 0.095, "netValue": 9.5, "source": "b3_import"},
            {"id": "b2", "payDate": "2026-12-21", "ticker": "PETR4", "assetClass": "acao", "type": "dividendo", "quantity": 100.0, "unitValue": 0.472, "netValue": 47.2, "source": "b3_import"},
            {"id": "b3", "payDate": "2026-11-23", "ticker": "PETR4", "assetClass": "acao", "type": "jcp", "quantity": 100.0, "unitValue": 0.674, "netValue": 55.61, "source": "b3_import"},
        ],
    }

    fake_paid = {
        "MXRF11": [
            # Matches b1 (1 day off, same value) -> MUST SKIP
            {"type": "rendimento", "dataCom": "2026-11-30", "payDate": "2026-12-15", "unitValue": 0.095},
        ],
        "PETR4": [
            # Matches b3 (same day, JCP 17.5% IR) -> MUST SKIP
            {"type": "jcp", "dataCom": "2026-08-21", "payDate": "2026-11-23", "unitValue": 0.674},
            # DISTINCT new payout paid today (different net value vs b2 47.20) -> MUST ADD
            {"type": "dividendo", "dataCom": "2026-12-07", "payDate": "2026-12-23", "unitValue": 1.2104},
            # Future payout -> MUST IGNORE (payDate > today)
            {"type": "dividendo", "dataCom": "2026-12-21", "payDate": "2027-02-22", "unitValue": 0.5937},
        ],
    }
    monkeypatch.setattr(pe_mod, "_fetch_paid_dividends_history_for_tickers", AsyncMock(return_value=fake_paid))

    res1 = asyncio.run(sync_portfolio_dividends_from_yahoo(tmp_path, vault, as_of=today))
    assert res1["removedLegacy"] == 1
    assert res1["addedCount"] == 1
    assert res1["skippedDuplicates"] == 2
    assert all(d["source"] != "yahoo_sync" for d in vault["dividends"])
    added_rows = [d for d in vault["dividends"] if d["source"] == "div_sync"]
    assert len(added_rows) == 1
    assert added_rows[0]["payDate"] == "2026-12-23"
    assert added_rows[0]["ticker"] == "PETR4"
    assert added_rows[0]["netValue"] == pytest.approx(121.04)

    # Idempotency: running a second time adds 0
    res2 = asyncio.run(sync_portfolio_dividends_from_yahoo(tmp_path, vault, as_of=today))
    assert res2["removedLegacy"] == 0
    assert res2["addedCount"] == 0
    assert res2["skippedDuplicates"] == 3


def test_tesouro_direto_history_exact_matching_cache_and_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import asyncio
    import httpx
    import backend.portfolio_engine as pe_mod
    from backend.portfolio_engine import get_tesouro_direto_history

    lines = [
        "Tipo Titulo;Data Vencimento;Data Base;Taxa Compra Manha;Taxa Venda Manha;PU Compra Manha;PU Venda Manha;PU Base Manha",
        # Recent rows (newest first)
        "Tesouro IPCA+ com Juros Semestrais;15/05/2035;23/12/2026;7,50;7,62;4427,10;4420,55;4420,55",
        "Tesouro IPCA+;15/05/2035;23/12/2026;7,45;7,57;2632,10;2629,19;2629,19",
        "Tesouro Renda+ Aposentadoria Extra;15/12/2049;23/12/2026;7,30;7,42;2070,00;2069,81;2069,81",
        "Tesouro Educa+;15/12/2030;23/12/2026;6,95;7,07;3360,00;3358,39;3358,39",
        "Tesouro IPCA+ com Juros Semestrais;15/05/2035;22/12/2025;7,60;7,72;4100,00;4090,98;4090,98",
        "Tesouro IPCA+;15/05/2035;22/12/2025;7,55;7,67;2155,00;2150,00;2150,00",
        "Tesouro Prefixado;01/01/2025;30/12/2024;12,00;12,12;999,50;999,07;999,07",
        "Tesouro IPCA+;15/05/2035;01/09/2022;5,80;5,92;1945,00;1942,69;1942,69",
        "Tesouro Prefixado;01/01/2025;02/09/2022;11,90;12,02;771,00;770,27;770,27",
    ]
    # 310 old lines well before 2022-09-01 cutoff to verify early stop (older_streak >= 300)
    for idx in range(310):
        day = 1 + (idx % 28)
        month = 1 + ((idx // 28) % 12)
        lines.append(
            f"Tesouro IPCA+;15/05/2035;{day:02d}/{month:02d}/2021;5,00;5,12;1800,00;1799,00;1799,00"
        )
    # Sentinel row after 310 old lines: must NOT be read when early stop triggers
    lines.append("Tesouro IPCA+;15/05/2035;01/01/2019;4,00;4,12;1500,00;1499,00;1499,00")

    calls = {"count": 0, "fail": False}

    class _FakeResp:
        def raise_for_status(self) -> None:
            return None

        async def aiter_lines(self):
            for ln in lines:
                yield ln

    class _FakeStreamCtx:
        async def __aenter__(self):
            if calls["fail"]:
                raise httpx.ReadTimeout("simulated timeout")
            return _FakeResp()

        async def __aexit__(self, *args):
            return False

    class _FakeClient:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        def stream(self, method: str, url: str):
            calls["count"] += 1
            return _FakeStreamCtx()

    monkeypatch.setattr(pe_mod, "create_async_client", lambda timeout=60.0: _FakeClient())

    requested = {
        "TESOURO IPCA+ 2035": {"Tesouro IPCA+ 2035"},
        "TESOURO PREFIXADO 2025": {"Tesouro Prefixado 2025"},
        "TESOURO RENDA+ APOSENTADORIA EXTRA 2030": {"Tesouro Renda+ Aposentadoria Extra 2030"},
        "TESOURO EDUCA+ 2026": {"Tesouro Educa+ 2026"},
    }

    # 1) Cold fetch: exact key matching (no IPCA+ com Juros Semestrais collision) + early stop
    res1 = asyncio.run(get_tesouro_direto_history(tmp_path, requested, earliest_date=date(2022, 9, 1)))
    assert calls["count"] == 1
    assert (tmp_path / "data" / "tesouro_history_cache.json").exists()
    assert res1["TESOURO IPCA+ 2035"]["2026-12-23"] == pytest.approx(2629.19)
    assert res1["TESOURO IPCA+ 2035"]["2025-12-22"] == pytest.approx(2150.00)
    assert res1["TESOURO IPCA+ 2035"]["2022-09-01"] == pytest.approx(1942.69)
    assert all(v < 3500.0 for v in res1["TESOURO IPCA+ 2035"].values())
    assert "2019-01-01" not in res1["TESOURO IPCA+ 2035"]  # early stop respected
    assert res1["TESOURO PREFIXADO 2025"]["2024-12-30"] == pytest.approx(999.07)
    assert res1["TESOURO RENDA+ APOSENTADORIA EXTRA 2030"]["2026-12-23"] == pytest.approx(2069.81)
    assert res1["TESOURO EDUCA+ 2026"]["2026-12-23"] == pytest.approx(3358.39)

    # 2) Warm cache with same earliest_date -> 0 HTTP calls
    res2 = asyncio.run(get_tesouro_direto_history(tmp_path, requested, earliest_date=date(2022, 9, 1)))
    assert calls["count"] == 1
    assert res2 == res1

    # 3) Earlier earliest_date triggers refetch
    asyncio.run(get_tesouro_direto_history(tmp_path, requested, earliest_date=date(2021, 1, 1)))
    assert calls["count"] == 2

    # 4) Network timeout with force_refresh=True gracefully falls back to stale cache
    calls["fail"] = True
    res_fb = asyncio.run(get_tesouro_direto_history(tmp_path, requested, earliest_date=date(2022, 9, 1), force_refresh=True))
    assert calls["count"] == 3
    assert res_fb["TESOURO IPCA+ 2035"]["2026-12-23"] == pytest.approx(2629.19)

    # 5) Network timeout with NO cache returns {} without raising
    empty_dir = tmp_path / "empty_no_cache"
    empty_dir.mkdir()
    res_empty = asyncio.run(get_tesouro_direto_history(empty_dir, ["TESOURO IPCA+ 2035"], earliest_date=date(2022, 9, 1)))
    assert res_empty == {"TESOURO IPCA+ 2035": {}}


def test_tesouro_direto_real_history_impacts_twr_and_evolution() -> None:
    from backend.portfolio_engine import (
        _build_evolution_by_group,
        compute_group_twr,
        compute_portfolio_twr_series,
    )

    as_of = date(2026, 12, 22)
    txs = [
        {
            "id": "1",
            "date": "2022-09-01",
            "operation": "compra",
            "assetClass": "renda_fixa",
            "ticker": "TESOURO IPCA+ 2035",
            "name": "Tesouro IPCA+ 2035",
            "quantity": 10.0,
            "unitPrice": 1942.69,
        },
        {
            "id": "2",
            "date": "2022-09-02",
            "operation": "compra",
            "assetClass": "renda_fixa",
            "ticker": "TESOURO PREFIXADO 2025",
            "name": "Tesouro Prefixado 2025",
            "quantity": 6.5,
            "unitPrice": 770.27,
        },
        {
            "id": "3",
            "date": "2025-01-02",
            "operation": "venda",
            "assetClass": "renda_fixa",
            "ticker": "TESOURO PREFIXADO 2025",
            "name": "Tesouro Prefixado 2025",
            "quantity": 6.5,
            "unitPrice": 1000.00,
        },
    ]
    real_hist = {
        "TESOURO IPCA+ 2035": {
            "2022-09-01": 1942.69,
            "2025-01-02": 2050.00,
            "2025-11-30": 2150.00,
            "2025-12-22": 2150.00,
            "2025-12-31": 2150.00,
            "2026-12-22": 2629.19,
        },
        "TESOURO PREFIXADO 2025": {
            "2022-09-02": 770.27,
            "2025-01-02": 1000.00,
        },
    }
    td_catalog = {
        "TESOURO IPCA+ 2035": {
            "name": "Tesouro IPCA+ 2035",
            "tipo": "Tesouro IPCA+",
            "maturityDate": "2035-05-15",
            "maturityLabel": "15/05/2035",
            "baseDate": "22/12/2026",
            "puCompra": 2632.00,
            "puVenda": 2629.19,
            "taxaVenda": 7.57,
        }
    }
    macro = {"selic": 13.75, "cdi": 13.65, "ipca12m": 4.82}
    cur_prices = {"TESOURO IPCA+ 2035": 2629.19}

    twr_interp = compute_portfolio_twr_series(txs, [], {}, cur_prices, as_of=as_of)
    twr_real = compute_portfolio_twr_series(txs, [], real_hist, cur_prices, as_of=as_of)
    # Real 12M rally from 2150 -> 2629.19 is ~+22.29% vs smooth log-linear interpolation (~+7.3%)
    assert twr_real["twr12mPct"] == pytest.approx(((2629.19 / 2150.0) - 1.0) * 100.0, abs=0.25)
    assert twr_real["twr12mPct"] > twr_interp["twr12mPct"] + 10.0

    # Group TWR differs materially from smooth interpolation when real mark-to-market dip occurred
    grp_interp = compute_group_twr(txs, [], {}, cur_prices, as_of=as_of)
    grp_real = compute_group_twr(txs, [], real_hist, cur_prices, as_of=as_of)
    assert grp_real > grp_interp

    # Holdings passes real history into renda_fixa asset TWR
    holdings_real = compute_holdings_from_ledger(
        txs, [], {}, macro, as_of=as_of, tesouro_catalog=td_catalog, price_history=real_hist
    )
    assert len(holdings_real) == 1
    assert holdings_real[0]["twrPct"] == pytest.approx(((2629.19 / 1942.69) - 1.0) * 100.0, abs=0.1)

    # Monthly evolution reflects exact real mark-to-market value in 2025-12
    evo_real = _build_evolution_by_group(txs, holdings_real, real_hist, as_of=as_of)
    evo_interp = _build_evolution_by_group(txs, holdings_real, {}, as_of=as_of)
    dec25_real = next(r for r in evo_real["tesouro_direto"] if r["month"] == "2025-12")
    dec25_interp = next(r for r in evo_interp["tesouro_direto"] if r["month"] == "2025-12")
    assert dec25_real["equity"] == pytest.approx(21500.0, abs=0.05)
    assert dec25_interp["equity"] > dec25_real["equity"] + 2000.0


def test_benchmarks_history_parsing_cache_and_ifix_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import asyncio
    import backend.portfolio_engine as pe_mod
    from backend.portfolio_engine import get_benchmarks_history

    calls = {"count": 0, "ifix_fail": False}

    class _FakeResp:
        def __init__(self, status_code: int, payload: object) -> None:
            self.status_code = status_code
            self._payload = payload

        def raise_for_status(self) -> None:
            if self.status_code >= 400:
                raise RuntimeError(f"HTTP {self.status_code}")

        def json(self):
            return self._payload

    class _FakeClient:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def get(self, url: str, timeout: float = 15.0):
            calls["count"] += 1
            if "bcdata.sgs.4391" in url:
                return _FakeResp(200, [{"data": "01/08/2026", "valor": "1.05"}, {"data": "01/09/2026", "valor": "1.00"}])
            if "bcdata.sgs.433" in url:
                return _FakeResp(200, [{"data": "01/08/2026", "valor": "0.20"}, {"data": "01/09/2026", "valor": "0.50"}])
            if "investidor10.com.br/api/indices/cotacoes/22" in url:
                if calls["ifix_fail"]:
                    return _FakeResp(500, {})
                return _FakeResp(
                    200,
                    [
                        {"points": "3000.00", "last_update": "31/07/2026"},
                        {"points": "3060.00", "last_update": "31/08/2026"},
                        {"points": "3090.60", "last_update": "30/09/2026"},
                    ],
                )
            if "XFIX11.SA" in url:
                return _FakeResp(
                    200,
                    {
                        "chart": {
                            "result": [
                                {
                                    "timestamp": [1785456000, 1788134400],  # 2026-07-31, 2026-08-31
                                    "indicators": {"quote": [{"close": [10.0, 10.5]}]},
                                }
                            ]
                        }
                    },
                )
            if "%5EBVSP" in url or "^BVSP" in url:
                return _FakeResp(
                    200,
                    {
                        "chart": {
                            "result": [
                                {
                                    "timestamp": [1785456000, 1788134400, 1790726400],
                                    "indicators": {"quote": [{"close": [120000.0, 126000.0, 123480.0]}]},
                                }
                            ]
                        }
                    },
                )
            if "IVVB11.SA" in url:
                return _FakeResp(
                    200,
                    {
                        "chart": {
                            "result": [
                                {
                                    "timestamp": [1785456000, 1788134400, 1790726400],
                                    "indicators": {"quote": [{"close": [300.0, 315.0, 321.3]}]},
                                }
                            ]
                        }
                    },
                )
            return _FakeResp(404, {})

    monkeypatch.setattr(pe_mod, "create_async_client", lambda timeout=15.0: _FakeClient())

    # 1) Cold fetch uses Investidor10 IFIX & writes cache
    b1 = asyncio.run(get_benchmarks_history(tmp_path, earliest_date=date(2025, 1, 1)))
    assert (tmp_path / "data" / "benchmarks_cache.json").exists()
    assert b1["cdi"]["monthlyReturns"]["2026-08"] == pytest.approx(1.05)
    assert b1["ipca"]["monthlyReturns"]["2026-09"] == pytest.approx(0.50)
    assert b1["ifix"]["source"] == "Investidor10 / B3"
    assert b1["ifix"]["monthlyReturns"]["2026-08"] == pytest.approx(2.0, abs=0.01)
    assert b1["ifix"]["monthlyReturns"]["2026-09"] == pytest.approx(1.0, abs=0.01)
    assert b1["ibov"]["monthlyReturns"]["2026-08"] == pytest.approx(5.0, abs=0.01)
    assert b1["ibov"]["monthlyReturns"]["2026-09"] == pytest.approx(-2.0, abs=0.01)
    assert b1["ivvb11"]["monthlyReturns"]["2026-08"] == pytest.approx(5.0, abs=0.01)
    assert b1["ivvb11"]["monthlyReturns"]["2026-09"] == pytest.approx(2.0, abs=0.01)
    cold_calls = calls["count"]

    # 2) Warm cache makes zero HTTP calls
    b2 = asyncio.run(get_benchmarks_history(tmp_path, earliest_date=date(2025, 1, 1)))
    assert calls["count"] == cold_calls
    assert b2["cdi"]["monthlyReturns"] == b1["cdi"]["monthlyReturns"]

    # 3) Force refresh with IFIX primary failure falls back to XFIX11.SA
    calls["ifix_fail"] = True
    b3 = asyncio.run(get_benchmarks_history(tmp_path, earliest_date=date(2025, 1, 1), force_refresh=True))
    assert "XFIX11" in b3["ifix"]["source"]
    assert b3["ifix"]["monthlyReturns"]["2026-08"] == pytest.approx(5.0, abs=0.01)


def test_twr_monthly_breakdown_annual_and_accumulated_consistency() -> None:
    from backend.portfolio_engine import compute_portfolio_twr_series, compute_twr_monthly_breakdown

    as_of = date(2026, 6, 15)
    txs = [
        {"id": "1", "date": "2025-10-01", "operation": "compra", "assetClass": "acao", "ticker": "PETR4", "quantity": 100.0, "unitPrice": 30.0},
        {"id": "2", "date": "2026-03-01", "operation": "compra", "assetClass": "acao", "ticker": "PETR4", "quantity": 50.0, "unitPrice": 33.0},
    ]
    divs = [{"id": "d1", "payDate": "2026-04-15", "ticker": "PETR4", "assetClass": "acao", "netValue": 150.0}]
    hist = {
        "PETR4": {
            "2025-10-31": 31.5,
            "2025-11-30": 32.0,
            "2025-12-31": 33.0,
            "2026-01-31": 34.0,
            "2026-02-28": 33.0,
            "2026-03-31": 35.0,
            "2026-04-15": 35.0,
            "2026-04-30": 36.0,
            "2026-05-31": 37.0,
            "2026-06-15": 38.0,
        }
    }
    cur_p = {"PETR4": 38.0}
    bd = compute_twr_monthly_breakdown(txs, divs, hist, cur_p, as_of=as_of)
    twr = compute_portfolio_twr_series(txs, divs, hist, cur_p, as_of=as_of)

    assert bd["baseMonth"] == "2025-09"
    assert bd["baseLabel"] == "09/25"
    assert len(bd["monthly"]) == 9  # 2025-10 .. 2026-06
    assert [r["year"] for r in bd["annual"]] == [2026, 2025]
    assert bd["annual"][1]["months"]["09"] is None
    assert bd["annual"][1]["months"]["10"] == pytest.approx(5.0, abs=0.05)
    assert bd["annual"][1]["annualPct"] == pytest.approx(10.0, abs=0.05)
    assert bd["annual"][1]["accumulatedPct"] == pytest.approx(10.0, abs=0.05)
    # Zero rounding drift: annual row accumulated == summary.totalPct == compute_portfolio_twr_series
    assert bd["annual"][0]["accumulatedPct"] == pytest.approx(bd["summary"]["totalPct"], abs=0.01)
    assert bd["summary"]["totalPct"] == pytest.approx(twr["twrTotalPct"], abs=0.01)
    assert bd["summary"]["twr12mPct"] == pytest.approx(twr["twr12mPct"], abs=0.01)
    assert bd["summary"]["lastMonthLabel"] == "06/26"
    # Compounding 2025 annual * 2026 annual matches total accumulated
    comp = ((1 + bd["annual"][1]["annualPct"] / 100) * (1 + bd["annual"][0]["annualPct"] / 100) - 1) * 100
    assert comp == pytest.approx(bd["summary"]["totalPct"], abs=0.05)


def test_active_portfolio_tickers_endpoint_and_lock(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from backend.portfolio_engine import get_active_portfolio_tickers

    txs = [
        {"id": "1", "date": "2026-01-10", "operation": "compra", "assetClass": "acao", "ticker": "PETR4", "quantity": 100, "unitPrice": 35.0},
        {"id": "2", "date": "2026-01-12", "operation": "compra", "assetClass": "acao", "ticker": "VALE3", "quantity": 50, "unitPrice": 60.0},
        {"id": "3", "date": "2026-02-01", "operation": "venda", "assetClass": "acao", "ticker": "VALE3", "quantity": 50, "unitPrice": 65.0},
        {"id": "4", "date": "2026-02-05", "operation": "compra", "assetClass": "fii", "ticker": "MXRF11", "quantity": 200, "unitPrice": 10.0},
        {"id": "5", "date": "2026-03-01", "operation": "compra", "assetClass": "renda_fixa", "ticker": "TESOURO IPCA+ 2035", "quantity": 1.0, "unitPrice": 2500.0},
        {"id": "6", "date": "2026-03-10", "operation": "compra", "assetClass": "renda_fixa", "ticker": "TESOURO PREFIXADO 2025", "quantity": 2.0, "unitPrice": 900.0},
        {"id": "7", "date": "2026-03-15", "operation": "resgate", "assetClass": "renda_fixa", "ticker": "TESOURO PREFIXADO 2025", "quantity": 2.0, "unitPrice": 1000.0},
    ]
    res = get_active_portfolio_tickers(txs)
    assert res["stockTickers"] == ["PETR4"]
    assert res["tickers"] == ["MXRF11", "PETR4", "TESOURO IPCA+ 2035"]

    monkeypatch.setattr(app_mod, "ROOT_DIR", tmp_path)
    monkeypatch.setattr(app_mod, "CACHE_PATH", tmp_path / "data" / "stocks_cache.json")
    client = TestClient(app_mod.app)
    r_reg = client.post(
        "/api/auth/register",
        json={"name": "Teste", "email": "tickers@teste.com", "password": "Password123"},
    )
    assert r_reg.status_code == 200
    from backend.auth import lock_user_vault, set_user_vault_password, write_user_portfolio
    uid = r_reg.json()["user"]["id"]
    vault = default_vault_data()
    vault["transactions"] = txs
    write_user_portfolio(tmp_path, uid, vault)

    r_open = client.get("/api/portfolio/tickers")
    assert r_open.status_code == 200
    assert r_open.json()["locked"] is False
    assert r_open.json()["stockTickers"] == ["PETR4"]
    assert "VALE3" not in r_open.json()["tickers"]

    set_user_vault_password(tmp_path, uid, "", "SenhaTeste123")
    lock_user_vault(tmp_path, uid)
    r_locked = client.get("/api/portfolio/tickers")
    assert r_locked.status_code == 200
    assert r_locked.json() == {"authenticated": True, "locked": True, "tickers": [], "stockTickers": []}


def test_stock_holding_logo_fallback() -> None:
    txs = [
        {"id": "1", "date": "2026-01-10", "operation": "compra", "assetClass": "acao", "ticker": "PETR4", "quantity": 10, "unitPrice": 35.0},
        {"id": "2", "date": "2026-01-10", "operation": "compra", "assetClass": "acao", "ticker": "ITUB4", "quantity": 10, "unitPrice": 32.0},
        {"id": "3", "date": "2026-01-10", "operation": "compra", "assetClass": "fii", "ticker": "MXRF11", "quantity": 10, "unitPrice": 10.0},
    ]
    quotes = {
        "PETR4": {"price": 40.0, "logo": "https://example.com/petr4.svg", "sector": "Petróleo"},
        "ITUB4": {"price": 35.0, "logo": "", "sector": "Bancos"},
        "MXRF11": {"price": 10.2, "logo": "", "sector": "Papel"},
    }
    holdings = compute_holdings_from_ledger(txs, [], quotes, {"selic": 13.75}, as_of=date(2026, 12, 22))
    by_tk = {h["ticker"]: h for h in holdings}
    assert by_tk["PETR4"]["logo"] == "https://example.com/petr4.svg"
    assert by_tk["ITUB4"]["logo"] == "https://icons.brapi.dev/icons/ITUB4.svg"
    assert by_tk["MXRF11"]["logo"] == ""





