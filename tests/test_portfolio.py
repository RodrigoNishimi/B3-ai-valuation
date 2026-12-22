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

    client = TestClient(app_mod.app)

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

